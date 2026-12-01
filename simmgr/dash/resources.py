"""The resources page (design 4.5), from the attempts and the plans' assessment and predictions.

Per node kind: predicted against observed time and memory, with the allocation; the verdict
counts of the plans' ``resource_assessment.tsv`` (node rows); CPU hours allocated against used;
and what the next run should ask for: the 95th percentile of what was observed, times the
project's safety multipliers, rounded up (:func:`simmgr.resources.round_time_minutes` and
:func:`~simmgr.resources.round_ram_gb`). Memory figures keep their source: a ``group_peak`` is an
upper bound, not a measurement of one node.
"""

from __future__ import annotations

import math
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from .. import status as st
from ..resources import round_ram_gb, round_time_minutes
from .detail import _tsv

if TYPE_CHECKING:
    from .facts import View
    from .projects import Project


def percentile(values: list[float], q: float) -> float | None:
    """The ``q`` quantile (0..1) by linear interpolation between order statistics; None if empty."""
    if not values:
        return None
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def _float(text: Any) -> float | None:
    try:
        return float(text) if text not in (None, "") else None
    except (TypeError, ValueError):
        return None


def resources(project: "Project", view: "View") -> dict[str, Any]:
    facts = view.facts
    config = project.config.get("resources", {})
    t_mult = float(config.get("safety_time_multiplier", 1.25))
    r_mult = float(config.get("safety_ram_multiplier", 1.25))
    min_time = int(config.get("min_time_minutes", 5))
    min_ram = float(config.get("min_ram_gb", 1))
    predictions: dict[str, dict[str, str]] = {}
    for plan in facts.plans.values():
        if plan.get("dir"):
            for row in _tsv(Path(plan["dir"]) / "resource_predictions.tsv"):
                predictions[f"{plan['plan_id']}|{row.get('node_id')}"] = row
    kinds: dict[str, dict[str, Any]] = {}
    for aid, raw in facts.attempts.items():
        a = view.attempt(aid)
        kind = facts.nodes[a["node_id"]]["kind"]
        k = kinds.setdefault(kind, {"kind": kind, "attempts": 0, "points": [], "verdicts": Counter(),
                                    "cpu_hours_allocated": 0.0, "cpu_hours_used": 0.0, "_time": [], "_ram": []})
        cpus = a["allocated_cpus"] or 1
        k["cpu_hours_allocated"] += (a["allocated_time_minutes"] or 0) * cpus / 60.0
        k["cpu_hours_used"] += (a["elapsed_seconds"] or 0) * cpus / 3600.0
        if a["status"] not in st.FAILED and a["status"] != st.SUCCEEDED:
            continue
        k["attempts"] += 1
        pred = predictions.get(f"{a['plan_id']}|{a['node_id']}", {})
        verdict = facts.verdict(aid)
        if verdict:
            k["verdicts"][verdict] += 1
        observed_time = a["elapsed_seconds"] / 60.0 if a["elapsed_seconds"] is not None else None
        k["points"].append({
            "node": a["node_id"], "attempt_id": aid, "plan": a["plan_id"],
            "predicted_time_minutes": _float(pred.get("predicted_time_minutes")),
            "observed_time_minutes": round(observed_time, 4) if observed_time is not None else None,
            "allocated_time_minutes": a["allocated_time_minutes"],
            "predicted_ram_gb": _float(pred.get("predicted_ram_gb")), "observed_ram_gb": a["max_rss_gb"],
            "allocated_ram_gb": a["allocated_ram_gb"], "max_rss_source": a["max_rss_source"], "verdict": verdict})
        if a["status"] == st.SUCCEEDED:
            if observed_time is not None:
                k["_time"].append(observed_time)
            if a["max_rss_gb"] is not None:
                k["_ram"].append(a["max_rss_gb"])
    formula = (f"95th percentile of the observed values of succeeded attempts, times the safety multiplier "
               f"(time {t_mult:g}, memory {r_mult:g}), rounded up as simmgr plan rounds requests "
               f"(at least {min_time} min and {min_ram:g} GB)")
    out = []
    block: dict[str, dict[str, int]] = {}
    for kind in sorted(kinds):
        k = kinds[kind]
        p_time, p_ram = percentile(k.pop("_time"), 0.95), percentile(k.pop("_ram"), 0.95)
        suggestion = None
        if p_time is not None or p_ram is not None:
            suggestion = {"time_minutes": round_time_minutes(p_time * t_mult, min_time) if p_time is not None else None,
                          "ram_gb": round_ram_gb(p_ram * r_mult, min_ram) if p_ram is not None else None,
                          "n": k["attempts"], "formula": formula}
            block[kind] = {key: value for key, value in (("time_minutes", suggestion["time_minutes"]),
                                                          ("ram_gb", suggestion["ram_gb"])) if value is not None}
        k["verdicts"] = dict(sorted(k["verdicts"].items()))
        k["cpu_hours_allocated"] = round(k["cpu_hours_allocated"], 4)
        k["cpu_hours_used"] = round(k["cpu_hours_used"], 6)
        k["suggestion"] = suggestion
        out.append(k)
    suggested = yaml.safe_dump({"resources": {"kinds": block}}, sort_keys=True) if block else ""
    return {"kinds": out, "suggested_yaml": suggested, "models": models(project)}


def models(project: "Project") -> list[dict[str, Any]]:
    """The learned resource models (files in the resource models directory)."""
    from ..config import configured_path

    try:
        directory = configured_path(project.config, "resource_models_dir")
        paths = sorted(directory.glob("*.json")) if directory.is_dir() else []
    except (KeyError, OSError):
        paths = []
    out = []
    for path in paths:
        from .files import read_json

        data = read_json(path) or {}
        fitted = data.get("created_at") or data.get("fitted_at")
        if not fitted:
            fitted = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).replace(microsecond=0).isoformat()
        n = data.get("n_attempts") or data.get("n_observations") or data.get("n_rows")
        out.append({"kind": data.get("kind"), "model_id": path.stem, "fitted_at": fitted,
                    "n_attempts": n if isinstance(n, int) else None})
    return out
