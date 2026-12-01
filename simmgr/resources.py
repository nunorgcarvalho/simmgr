"""Resource prediction for nodes: per-kind defaults, an optional learned model, retry multipliers.

This is the seam the scheduler calls (:func:`predict_nodes`) and that S5 (one resource model
per kind, retry policies) extends. A node's numeric features come from the tool's
``features(kind, spec)`` when the tool has it, else from the numeric leaves of its spec
(dotted paths, see :func:`spec_features`).

Configuration (``resources`` in the project config)::

    resources:
      default_time_minutes: 10      # fallbacks for any kind
      default_ram_gb: 2
      kinds:                        # optional per-kind fallbacks
        population: {time_minutes: 120, ram_gb: 16, cpus: 4}
      model: {numeric_parameters: [...], include_log_terms: true, ...}   # learn-resources features

A learned model file records the ``kind`` it was trained on and is used only for that kind.
"""

from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Mapping

import numpy as np
from scipy.optimize import minimize
from scipy.special import log_ndtr

from . import status as st
from .config import configured_path, load_project_config, registry_path, state_path
from .nodestore import read_spec
from .registry import connect, rows
from .state import next_number
from .time_utils import utc_now
from .tool import ToolError, resolve_tool


def round_ram_gb(value: float, min_ram_gb: float = 1.0) -> int:
    gb = max(value, min_ram_gb)
    if gb <= 1:
        rounded = 1
    elif gb <= 16:
        rounded = 2 ** math.ceil(math.log2(gb))
    else:
        rounded = int(math.ceil(gb / 16.0) * 16)
    return int(rounded)


def round_time_minutes(value: float, min_time_minutes: int = 5) -> int:
    value = max(value, min_time_minutes)
    for candidate in [5, 10, 15, 30, 45, 60]:
        if value <= candidate:
            return candidate
    return int(math.ceil(value / 60.0) * 60)


def latest_resource_model(config: dict[str, Any], kind: str | None = None) -> Path | None:
    """The newest model file trained on ``kind`` (any model when ``kind`` is None)."""
    models = sorted(configured_path(config, "resource_models_dir").glob("resource_model_*.json"))
    if kind is not None:
        models = [m for m in models if json.loads(m.read_text(encoding="utf-8")).get("kind") == kind]
    return models[-1] if models else None


def spec_features(spec: Mapping[str, Any], prefix: str = "") -> dict[str, float]:
    """Numeric leaves of a spec as ``{dotted.path: value}`` (booleans excluded, lists indexed)."""
    out: dict[str, float] = {}
    items = spec.items() if isinstance(spec, Mapping) else enumerate(spec)
    for key, value in items:
        name = f"{prefix}{key}" if not isinstance(key, int) else f"{prefix.rstrip('.')}[{key}]"
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            out[name] = float(value)
        elif isinstance(value, (Mapping, list)):
            out.update(spec_features(value, name + "."))
    return out


def node_features(config: dict[str, Any], conn: sqlite3.Connection, node_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    """``{node_id: {"kind": ..., "features": {...}}}``, features from the tool or the spec."""
    nodes_dir = configured_path(config, "nodes_dir")
    tools: dict[str, Any] = {}
    out: dict[str, dict[str, Any]] = {}
    for node_id in dict.fromkeys(node_ids):
        record = conn.execute("SELECT kind, tool FROM nodes WHERE id = ?", (node_id,)).fetchone()
        if record is None:
            raise KeyError(f"node {node_id} is not registered")
        kind, reference = record["kind"], record["tool"]
        if reference not in tools:
            try:
                tools[reference] = resolve_tool(reference)
            except (ImportError, ToolError):
                tools[reference] = None
        spec = read_spec(nodes_dir, node_id)
        handle = tools[reference]
        features = handle.features(kind, spec) if handle is not None and handle.has_features else spec_features(spec)
        out[node_id] = {"kind": kind, "features": features}
    return out


def _feature_config(config: dict[str, Any], kind: str | None = None) -> dict[str, Any]:
    """Feature options of the model of ``kind``: ``resources.model``, overridden key by key by
    ``resources.kinds.<kind>.model`` (empty: every numeric feature the tool or spec offers)."""
    resources = config.get("resources", {})
    options = dict(resources.get("model") or {})
    if kind:
        options.update((resources.get("kinds") or {}).get(kind, {}).get("model") or {})
    return options


def learn_resources_by_kind(
    project_config: str | Path | None = None, global_config: str | Path | None = None
) -> dict[str, str]:
    """One model per node kind that has at least two successful timed attempts.

    Returns ``{kind: path}`` for the kinds learned and ``{kind: "skipped: ..."}`` for the rest.
    Each model uses the features of its own kind (the tool's ``features(kind, spec)``, narrowed
    by ``resources.kinds.<kind>.model``), so kinds with different specs never share coefficients.
    """
    config = load_project_config(project_config, global_config)
    with connect(registry_path(config)) as conn:
        counts = {
            r["kind"]: r["n"]
            for r in rows(
                conn,
                """SELECT n.kind AS kind, COUNT(*) AS n FROM attempts a JOIN nodes n ON n.id = a.node_id
                   WHERE a.status = 'succeeded' AND a.elapsed_seconds IS NOT NULL GROUP BY n.kind""",
            )
        }
        kinds = [r["kind"] for r in rows(conn, "SELECT DISTINCT kind FROM nodes ORDER BY kind")]
    out: dict[str, str] = {}
    for kind in kinds:
        if counts.get(kind, 0) < 2:
            out[kind] = f"skipped: {counts.get(kind, 0)} successful timed attempts (need 2)"
        else:
            out[kind] = str(learn_resources(project_config, global_config, kind=kind))
    return out


def learn_resources(
    project_config: str | Path | None = None, global_config: str | Path | None = None, kind: str | None = None
) -> Path:
    """Fit the runtime and memory models on finished attempts of one kind (all kinds if None)."""
    config = load_project_config(project_config, global_config)
    feature_cfg = _feature_config(config, kind)
    kind_clause = "AND n.kind = ?" if kind else ""
    params = (kind,) if kind else ()
    with connect(registry_path(config)) as conn:
        runtime_data = rows(
            conn,
            f"""
            SELECT a.node_id, a.elapsed_seconds FROM attempts a JOIN nodes n ON n.id = a.node_id
            WHERE a.status = 'succeeded' AND a.elapsed_seconds IS NOT NULL {kind_clause}
            """,
            params,
        )
        memory_data = rows(
            conn,
            f"""
            SELECT a.node_id, a.status, a.allocated_ram_gb, a.max_rss_gb, a.max_rss_source
            FROM attempts a JOIN nodes n ON n.id = a.node_id
            WHERE a.allocated_ram_gb IS NOT NULL AND a.status IN ('succeeded', 'failed_oom') {kind_clause}
            """,
            params,
        )
        features = node_features(config, conn, [r["node_id"] for r in runtime_data + memory_data])
    for item in runtime_data + memory_data:
        item["params"] = features[item["node_id"]]["features"]
    if len(runtime_data) < 2:
        raise SystemExit("Need at least two successful attempts with elapsed_seconds to learn resources")
    feature_names, matrix = _feature_matrix([r["params"] for r in runtime_data], feature_cfg)
    x_scaled, scaling = _standardize_matrix(matrix, feature_names)
    x = np.column_stack([np.ones(len(x_scaled)), x_scaled])
    runtime_y = np.log(np.maximum([float(r["elapsed_seconds"]) for r in runtime_data], 1e-6))
    ridge_lambda = float(feature_cfg.get("ridge_lambda", 1.0))
    runtime_coef = _fit_ridge(x, runtime_y, ridge_lambda)
    runtime_resid = runtime_y - x @ runtime_coef
    number = next_number(state_path(config), "last_resource_model_number")
    model_id = f"resource_model_{number:03d}"
    coef_names = ["intercept"] + feature_names
    model = {
        "resource_model_id": model_id,
        "kind": kind,
        "created_at": utc_now(),
        "model_type": "log_linear_regression",
        "training_attempt_count": len(runtime_data),
        "runtime_training_attempt_count": len(runtime_data),
        "memory_training_attempt_count": 0,
        "features": feature_cfg,
        "feature_names": feature_names,
        "feature_scaling": scaling,
        "ridge_lambda": ridge_lambda,
        "runtime_model": {
            "response": "log_runtime_seconds",
            "coefficients": dict(zip(coef_names, map(float, runtime_coef))),
            "residual_sd": float(np.std(runtime_resid, ddof=1)) if len(runtime_data) > 1 else 0.0,
        },
        "memory_model": None,
    }
    memory_observations = _memory_observations(memory_data)
    if len(memory_observations) >= 2:
        memory_feature_names, memory_matrix = _feature_matrix([obs["params"] for obs in memory_observations], feature_cfg)
        memory_x_scaled, memory_scaling = _standardize_matrix(memory_matrix, memory_feature_names)
        memory_x = np.column_stack([np.ones(len(memory_x_scaled)), memory_x_scaled])
        memory_fit = _fit_censored_log_linear(memory_x, memory_observations, ridge_lambda)
        memory_coef_names = ["intercept"] + memory_feature_names
        model["memory_feature_names"] = memory_feature_names
        model["memory_feature_scaling"] = memory_scaling
        model["memory_training_attempt_count"] = len(memory_observations)
        model["memory_model"] = {
            "response": "log_max_rss_gb",
            "fit_method": "censored_log_linear_regression",
            "coefficients": dict(zip(memory_coef_names, map(float, memory_fit["coefficients"]))),
            "residual_sd": memory_fit["sigma"],
            "observation_counts": memory_fit["observation_counts"],
        }
    out = configured_path(config, "resource_models_dir") / f"{model_id}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(model, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return out


def predict_nodes(
    config: dict[str, Any],
    items: Iterable[Mapping[str, Any]],
    resource_model: str | Path | None = None,
    retry_policy: str | None = None,
    latest_attempts: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """One prediction row per item (``node_id``, ``kind``, ``features``).

    ``resource_model``: ``None`` or ``"latest"`` uses the newest model trained on the node's
    kind, if any; ``"none"`` uses only the per-kind fallbacks; a path uses that model for every
    kind. ``retry_policy`` ``oom``/``timeout``/``auto`` multiplies the previous allocation of the matching
    resource when the node's latest attempt failed that way (see :mod:`simmgr.retry`).
    """
    resources = config["resources"]
    per_kind = resources.get("kinds") or {}
    latest_attempts = latest_attempts or {}
    models: dict[str | None, Any] = {}

    def model_for(kind: str) -> Any:
        key = kind if resource_model in (None, "latest") else None
        if key not in models:
            path = None
            if resource_model in (None, "latest"):
                path = latest_resource_model(config, kind)
            elif resource_model != "none":
                path = Path(resource_model)
            models[key] = json.loads(path.read_text(encoding="utf-8")) if path and path.exists() else None
        return models[key]

    predictions = []
    for item in items:
        kind = item["kind"]
        defaults = per_kind.get(kind) or {}
        cpus = int(defaults.get("cpus", config.get("slurm", {}).get("cpus_per_task", 1)))
        model = model_for(kind)
        if model:
            predicted_seconds, predicted_ram = _predict_from_model(model, dict(item.get("features") or {}))
            predicted_time = predicted_seconds / 60.0
            reason = "learned model"
            model_id = model["resource_model_id"]
            if predicted_ram is None:
                predicted_ram = float(defaults.get("ram_gb", resources["default_ram_gb"]))
                reason = "learned runtime, fallback memory"
        else:
            predicted_time = float(defaults.get("time_minutes", resources["default_time_minutes"]))
            predicted_ram = float(defaults.get("ram_gb", resources["default_ram_gb"]))
            reason = "kind fallback" if defaults else "fallback"
            model_id = "fallback"
        latest = latest_attempts.get(item["node_id"])
        scaled_time = None
        failed_with = (latest or {}).get("status")  # a latest row without a status scales blindly (older callers)
        if retry_policy in ("oom", "auto") and latest and latest.get("allocated_ram_gb") and failed_with in (None, st.FAILED_OOM):
            predicted_ram = max(predicted_ram, float(latest["allocated_ram_gb"]) * float(resources["oom_retry_multiplier"]))
            reason = "retry after OOM"
        if retry_policy in ("timeout", "auto") and latest and latest.get("allocated_time_minutes") and failed_with in (None, st.FAILED_TIMEOUT):
            previous = float(latest.get("own_time_minutes") or latest["allocated_time_minutes"])  # the node's own, not its group's
            factor = float(resources["timeout_retry_multiplier"])
            scaled_time = previous * factor
            predicted_time = max(predicted_time, scaled_time)
            reason = f"retry after timeout: previous {previous:g} min x {factor:g} = {scaled_time:g} min"
        need_time = predicted_time * float(resources["safety_time_multiplier"])
        if scaled_time is not None:
            # the scaled time is what the retry asked for: the safety margin is not stacked on top of it
            if predicted_time > scaled_time:
                reason += f"; the model's prediction ({predicted_time:g} min) is larger"
            else:
                need_time = scaled_time
        allocated_time_raw = round_time_minutes(need_time, int(resources["min_time_minutes"]))
        allocated_ram_raw = round_ram_gb(predicted_ram * float(resources["safety_ram_multiplier"]), float(resources["min_ram_gb"]))
        max_time = int(resources["max_job_time_minutes"])
        max_ram = int(resources.get("max_ram_gb", allocated_ram_raw))
        limit_notes = []
        if allocated_time_raw > max_time:
            limit_notes.append("time_capped")
            if scaled_time is not None:
                reason += f"; capped at max_job_time_minutes ({max_time} min)"
        if allocated_ram_raw > max_ram:
            limit_notes.append("ram_capped")
        resource_limit_status = "ok" if not limit_notes else ",".join(limit_notes)
        if limit_notes:
            reason = f"{reason}; {resource_limit_status}"
        predictions.append(
            {
                "node_id": item["node_id"],
                "kind": kind,
                "features_json": json.dumps(dict(item.get("features") or {}), sort_keys=True),
                "predicted_time_minutes": f"{predicted_time:.3f}",
                "need_time_minutes": f"{min(need_time, max_time):.3f}",
                "predicted_ram_gb": f"{predicted_ram:.3f}",
                "allocated_time_minutes": min(allocated_time_raw, max_time),
                "allocated_ram_gb": min(allocated_ram_raw, max_ram),
                "allocated_cpus": cpus,
                "resource_model_id": model_id,
                "prediction_reason": reason,
                "resource_limit_status": resource_limit_status,
            }
        )
    return predictions


def _feature_matrix(params_list: list[dict[str, Any]], feature_cfg: dict[str, Any]) -> tuple[list[str], np.ndarray]:
    numeric = feature_cfg.get("numeric_parameters") or sorted({k for p in params_list for k, v in p.items() if isinstance(v, (int, float))})
    categorical = feature_cfg.get("categorical_parameters") or []
    names: list[str] = []
    cols: list[list[float]] = []
    for key in numeric:
        values = [float(p.get(key, 0.0)) for p in params_list]
        names.append(key)
        cols.append(values)
        if feature_cfg.get("include_log_terms", False):
            names.append(f"log_{key}")
            cols.append([math.log(max(v, 1e-9)) for v in values])
        if feature_cfg.get("include_square_terms", False):
            names.append(f"{key}_squared")
            cols.append([v * v for v in values])
    if feature_cfg.get("include_pairwise_products", False):
        for i, left in enumerate(numeric):
            for right in numeric[i + 1 :]:
                names.append(f"{left}_x_{right}")
                cols.append([float(p.get(left, 0.0)) * float(p.get(right, 0.0)) for p in params_list])
    for key in categorical:
        levels = sorted({str(p.get(key, "")) for p in params_list})
        for level in levels[1:]:
            names.append(f"{key}={level}")
            cols.append([1.0 if str(p.get(key, "")) == level else 0.0 for p in params_list])
    matrix = np.array(cols, dtype=float).T if cols else np.zeros((len(params_list), 0))
    return names, matrix


def _predict_from_model(model: dict[str, Any], params: dict[str, Any]) -> tuple[float, float | None]:
    names, matrix = _feature_matrix([params], model.get("features", {}))
    feature_values = dict(zip(names, matrix[0].tolist()))
    scaling = model.get("feature_scaling")
    if scaling:
        feature_values = {
            name: (feature_values.get(name, 0.0) - float(scaling.get(name, {}).get("mean", 0.0)))
            / float(scaling.get(name, {}).get("scale", 1.0) or 1.0)
            for name in model.get("feature_names", names)
        }
    values = {"intercept": 1.0, **feature_values}
    runtime_log = sum(float(coef) * values.get(name, 0.0) for name, coef in model["runtime_model"]["coefficients"].items())
    if not model.get("memory_model"):
        return math.exp(runtime_log), None
    memory_values = values
    if model.get("memory_feature_scaling"):
        memory_names, memory_matrix = _feature_matrix([params], model.get("features", {}))
        raw_memory_values = dict(zip(memory_names, memory_matrix[0].tolist()))
        memory_values = {
            name: (raw_memory_values.get(name, 0.0) - float(model["memory_feature_scaling"].get(name, {}).get("mean", 0.0)))
            / float(model["memory_feature_scaling"].get(name, {}).get("scale", 1.0) or 1.0)
            for name in model.get("memory_feature_names", memory_names)
        }
        memory_values = {"intercept": 1.0, **memory_values}
    memory_log = sum(float(coef) * memory_values.get(name, 0.0) for name, coef in model["memory_model"]["coefficients"].items())
    memory = math.exp(memory_log)
    if model.get("memory_model", {}).get("response") == "log_max_rss_mb":
        memory /= 1024.0
    return math.exp(runtime_log), memory


def _standardize_matrix(matrix: np.ndarray, feature_names: list[str]) -> tuple[np.ndarray, dict[str, dict[str, float]]]:
    if matrix.shape[1] == 0:
        return matrix, {}
    means = matrix.mean(axis=0)
    scales = matrix.std(axis=0)
    scales = np.where(scales < 1e-12, 1.0, scales)
    scaled = (matrix - means) / scales
    return scaled, {
        name: {"mean": float(mean), "scale": float(scale)}
        for name, mean, scale in zip(feature_names, means.tolist(), scales.tolist())
    }


def _fit_ridge(x: np.ndarray, y: np.ndarray, ridge_lambda: float) -> np.ndarray:
    penalty = np.eye(x.shape[1]) * ridge_lambda
    penalty[0, 0] = 0.0
    return np.linalg.solve(x.T @ x + penalty, x.T @ y)


def _memory_observations(rows_: list[dict[str, Any]]) -> list[dict[str, Any]]:
    observations = []
    for item in rows_:
        params = item["params"]
        if item.get("max_rss_gb") is not None and item.get("max_rss_source") in ("worker", "slurm"):
            observations.append({"kind": "exact", "value": float(item["max_rss_gb"]), "params": params})
        elif item.get("max_rss_gb") is not None and item.get("max_rss_source") == "group_peak" and item.get("status") == st.SUCCEEDED:
            observations.append({"kind": "upper", "value": float(item["max_rss_gb"]), "params": params})  # the group's peak bounds the node
        elif item.get("status") == st.SUCCEEDED and item.get("allocated_ram_gb") is not None:
            observations.append({"kind": "upper", "value": float(item["allocated_ram_gb"]), "params": params})
        elif item.get("status") == st.FAILED_OOM and item.get("allocated_ram_gb") is not None:
            observations.append({"kind": "lower", "value": float(item["allocated_ram_gb"]), "params": params})
    return observations


def _fit_censored_log_linear(x: np.ndarray, observations: list[dict[str, Any]], ridge_lambda: float) -> dict[str, Any]:
    y = np.log(np.maximum([obs["value"] for obs in observations], 1e-9))
    kinds = [obs["kind"] for obs in observations]
    pseudo_y = y.copy()
    for i, kind in enumerate(kinds):
        if kind == "upper":
            pseudo_y[i] -= 0.25
        elif kind == "lower":
            pseudo_y[i] += 0.25
    beta0 = _fit_ridge(x, pseudo_y, ridge_lambda)
    sigma0 = float(max(np.std(pseudo_y - x @ beta0), 0.25))
    start = np.concatenate([beta0, [math.log(sigma0)]])

    def objective(theta: np.ndarray) -> float:
        beta = theta[:-1]
        sigma = math.exp(theta[-1]) + 1e-9
        mu = x @ beta
        z = (y - mu) / sigma
        log_pdf = -0.5 * z * z - math.log(sigma) - 0.5 * math.log(2 * math.pi)
        log_likelihood = 0.0
        for idx, kind in enumerate(kinds):
            if kind == "exact":
                log_likelihood += log_pdf[idx]
            elif kind == "upper":
                log_likelihood += log_ndtr(z[idx])
            elif kind == "lower":
                log_likelihood += log_ndtr(-z[idx])
        penalty = 0.5 * ridge_lambda * float(np.sum(beta[1:] ** 2))
        return float(-log_likelihood + penalty)

    result = minimize(objective, start, method="L-BFGS-B")
    theta = result.x if result.success else start
    counts = {kind: kinds.count(kind) for kind in ["exact", "upper", "lower"]}
    return {
        "coefficients": theta[:-1],
        "sigma": float(math.exp(theta[-1])),
        "observation_counts": counts,
    }


def latest_attempts(conn: sqlite3.Connection, node_ids: Iterable[str], plans_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """The newest attempt that was a run (not a non-run) of each node, for retry multipliers.

    With ``plans_dir`` each row also carries ``own_time_minutes``: the node's own allocation from
    its prediction row (a group's allocation is shared by all its members; see :mod:`simmgr.retry`).
    """
    from .retry import with_own_time

    cache: dict = {}
    out: dict[str, dict[str, Any]] = {}
    for node_id in dict.fromkeys(node_ids):
        found = conn.execute(
            f"SELECT * FROM attempts WHERE node_id = ? AND status NOT IN ({','.join('?' for _ in st.NOT_RUN)}) ORDER BY attempt DESC LIMIT 1",
            (node_id, *sorted(st.NOT_RUN)),
        ).fetchone()
        if found is not None:
            out[node_id] = with_own_time(conn, dict(found), plans_dir, cache)
    return out
