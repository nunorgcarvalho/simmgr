"""The resources page (design 4.5), from the attempts and the plans' assessment and predictions.

Per node kind: predicted against observed time and memory, with the allocation; the verdict
counts of the plans' ``resource_assessment.tsv`` (node rows, all of them); CPU hours allocated against
used; and what the next run should ask for. The 95th percentile of what was observed is what goes into the
project config as ``resources.kinds.<kind>``, because that block is the *prediction*: ``simmgr plan`` then
multiplies it by the safety multipliers and rounds it up (:func:`simmgr.resources.round_time_minutes`,
:func:`~simmgr.resources.round_ram_gb`), at most the ceiling. Each suggestion also says what the plan would
ask for. Memory figures keep their source: a ``group_peak`` is an upper bound, not a measurement of one node.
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
from .facts import elapsed_so_far, rss_trusted

CEILING_TIME_MINUTES = 540  # the user's ceiling for one job: 9 hours
CEILING_RAM_GB = 128
SMALL_SAMPLE = 20  # fewer observations of a kind than this: the maximum stands in for the 95th percentile

if TYPE_CHECKING:
    from .facts import Facts, View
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


def predictions_of(facts: "Facts") -> dict[tuple[str, str], dict[str, str]]:
    """The plans' ``resource_predictions.tsv`` rows by (plan id, node id), read once per facts."""
    cached = getattr(facts, "_predictions", None)
    if cached is None:
        cached = {}
        for plan in facts.plans.values():
            if plan.get("dir"):
                for row in _tsv(Path(plan["dir"]) / "resource_predictions.tsv"):
                    cached[(plan["plan_id"], row.get("node_id") or "")] = row
        facts._predictions = cached  # type: ignore[attr-defined]
    return cached


def ceiling(config: dict[str, Any]) -> dict[str, Any]:
    """The user's ceiling for one job: ``dashboard.limits`` of the project config (``time_minutes`` or
    ``time_hours``, and ``ram_gb``), by default 9 hours and 128 GB."""
    limits = (config.get("dashboard") or {}).get("limits") or {}
    out = {"time_minutes": CEILING_TIME_MINUTES, "ram_gb": CEILING_RAM_GB, "source": "default"}
    hours = _float(limits.get("time_hours"))
    for key, value in (("time_minutes", hours * 60 if hours else _float(limits.get("time_minutes"))),
                       ("ram_gb", _float(limits.get("ram_gb")))):
        if value:
            out[key] = value
            out["source"] = "project config (dashboard.limits)"
    return out


def _ceil(value: float, step: float) -> float:
    """``value`` rounded up to a multiple of ``step`` (a float with no binary noise)."""
    return round(math.ceil(round(value / step, 9)) * step, 6)


def resources(project: "Project", view: "View") -> dict[str, Any]:
    facts = view.facts
    config = project.config.get("resources", {})
    t_mult = float(config.get("safety_time_multiplier", 1.25))
    r_mult = float(config.get("safety_ram_multiplier", 1.25))
    min_time = int(config.get("min_time_minutes", 5))
    min_ram = float(config.get("min_ram_gb", 1))
    limit = ceiling(project.config)
    predictions = predictions_of(facts)
    kinds: dict[str, dict[str, Any]] = {}

    def kind_entry(kind: str) -> dict[str, Any]:
        return kinds.setdefault(kind, {"kind": kind, "attempts": 0, "points": [], "verdicts": Counter(),
                                       "earlier_verdicts": Counter(), "verdict_nodes": Counter(), "cpu_hours_allocated": 0.0, "cpu_hours_used": 0.0,
                                       "_time": [], "_ram": [], "_ram_bound": [], "_failed_time": [],
                                       "_failed_ram": []})

    # each node is counted once, by the verdict of its latest real attempt (design 4.5); the verdicts
    # of earlier attempts, since retried, are counted apart
    latest_ids = set()
    for node, info in facts.nodes.items():
        latest = view.latest_attempt(node)
        if latest is None:
            continue
        latest_ids.add(latest["attempt_id"])
        if latest["attempt_id"] in facts.assessment:
            kind_entry(info["kind"])["verdicts"][facts.verdict(latest["attempt_id"]) or "unknown"] += 1
    for aid, row in facts.assessment.items():
        if aid in latest_ids:
            continue
        kind = row.get("kind") or (facts.nodes.get(row.get("node_id") or "") or {}).get("kind")
        if kind:
            kind_entry(kind)["earlier_verdicts"][row.get("verdict") or "unknown"] += 1
    for node, info in facts.nodes.items():
        last = view.last_attempt(node)
        verdict = facts.verdict(last["attempt_id"]) if last else None
        if verdict:
            kind_entry(info["kind"])["verdict_nodes"][verdict] += 1
    for aid, raw in facts.attempts.items():
        a = view.attempt(aid)
        kind = facts.nodes[a["node_id"]]["kind"]
        k = kind_entry(kind)
        cpus = a["allocated_cpus"] or 1
        k["cpu_hours_allocated"] += (a["allocated_time_minutes"] or 0) * cpus / 60.0
        k["cpu_hours_used"] += elapsed_so_far(a) * cpus / 3600.0
        if a["status"] not in st.FAILED and a["status"] != st.SUCCEEDED:
            continue
        k["attempts"] += 1
        pred = predictions.get((a["plan_id"] or "", a["node_id"]), {})
        observed_time = a["elapsed_seconds"] / 60.0 if a["elapsed_seconds"] is not None else None
        k["points"].append({
            "node": a["node_id"], "attempt_id": aid, "plan": a["plan_id"],
            "predicted_time_minutes": _float(pred.get("predicted_time_minutes")),
            "observed_time_minutes": round(observed_time, 4) if observed_time is not None else None,
            "allocated_time_minutes": a["allocated_time_minutes"],
            "predicted_ram_gb": _float(pred.get("predicted_ram_gb")), "observed_ram_gb": a["max_rss_gb"],
            "allocated_ram_gb": a["allocated_ram_gb"], "max_rss_source": a["max_rss_source"],
            "max_rss_trusted": rss_trusted(a), "verdict": facts.verdict(aid)})
        if a["status"] == st.SUCCEEDED:
            if observed_time is not None:
                k["_time"].append(observed_time)
            if rss_trusted(a):  # a figure Slurm's sampler could not have measured is left out
                (k["_ram_bound"] if a["max_rss_source"] == "group_peak" else k["_ram"]).append(a["max_rss_gb"])
        elif a["status"] == st.FAILED_TIMEOUT:
            # the node's own allocation when the plan recorded it, else the attempt's (a group's)
            own = _float(pred.get("allocated_time_minutes"))
            alloc = min(own, a["allocated_time_minutes"]) if own and a["allocated_time_minutes"] else (own or a["allocated_time_minutes"])
            k["_failed_time"].append(alloc or 0)
        elif a["status"] == st.FAILED_OOM:
            k["_failed_ram"].append(a["allocated_ram_gb"] or 0)
    ceil_time, ceil_ram = limit["time_minutes"], limit["ram_gb"]
    formula = (f"Per kind, from the succeeded attempts: p95 = the 95th percentile (linear interpolation), or the maximum "
               f"when there are fewer than {SMALL_SAMPLE} observations; at least the allocation of any attempt that ran "
               f"out of that resource. The block holds that as the prediction (time rounded up to 0.1 min, memory to "
               f"0.01 GB). simmgr plan then asks for it times the safety multiplier (time {t_mult:g}, memory {r_mult:g}), "
               f"rounded up (at least {min_time} min and {min_ram:g} GB), at most the ceiling "
               f"({ceil_time / 60:g} h, {ceil_ram:g} GB)")
    out = []
    block: dict[str, dict[str, float]] = {}
    for kind in sorted(kinds):
        k = kinds[kind]
        times, rams, bound = k.pop("_time"), k.pop("_ram"), k.pop("_ram_bound")
        failed_time, failed_ram = k.pop("_failed_time"), k.pop("_failed_ram")
        ram_bound = not rams and bool(bound)  # group peaks are used only when nothing better exists
        rams = rams or bound
        suggestion = None
        if times or rams or failed_time or failed_ram:
            def estimate(values: list[float], floor_values: list[float]) -> tuple[float | None, str | None, bool]:
                """The figure, its statistic ("p95" or "max") and whether it is "at least" (censored)."""
                stat = value = None
                if values:
                    stat = "p95" if len(values) >= SMALL_SAMPLE else "max"
                    value = percentile(values, 0.95) if stat == "p95" else max(values)
                if floor_values:
                    floor = max(floor_values)
                    if value is None or floor > value:
                        value, stat = floor, "failed allocation"
                    return value, stat, True
                return value, stat, False

            p_time, stat_time, at_least_time = estimate(times, failed_time)
            p_ram, stat_ram, at_least_ram = estimate(rams, failed_ram)
            warnings = []
            if at_least_time or at_least_ram:
                what = " and ".join(w for w, f in (("time", at_least_time), ("memory", at_least_ram)) if f)
                warnings.append(f"an attempt of this kind ran out of {what}: what it needed is not observed, so the "
                                f"{what} figure is at least the allocation that failed")
            if ram_bound:
                warnings.append(f"every memory figure here is a group peak, an upper bound for one node ({len(bound)})")
            suggestion = {"time_minutes": _ceil(p_time, 0.1) if p_time is not None else None,
                          "ram_gb": _ceil(p_ram, 0.01) if p_ram is not None else None,
                          "p95_time_minutes": round(p_time, 4) if p_time is not None else None,
                          "p95_ram_gb": round(p_ram, 4) if p_ram is not None else None,
                          "statistic_time": stat_time, "statistic_ram": stat_ram,
                          "at_least_time": at_least_time, "at_least_ram": at_least_ram, "ram_upper_bound": ram_bound,
                          "next_time_minutes": None, "next_ram_gb": None, "capped_time": False, "capped_ram": False,
                          "n": len(times), "n_ram": len(rams), "warnings": warnings, "formula": formula}
            if p_time is not None:
                want = round_time_minutes(p_time * t_mult, min_time)
                suggestion["capped_time"] = want > ceil_time
                suggestion["next_time_minutes"] = int(min(want, ceil_time))
            if p_ram is not None:
                want = round_ram_gb(p_ram * r_mult, min_ram)
                suggestion["capped_ram"] = want > ceil_ram
                suggestion["next_ram_gb"] = min(want, ceil_ram)
            block[kind] = {key: value for key, value in (("time_minutes", suggestion["time_minutes"]),
                                                          ("ram_gb", suggestion["ram_gb"])) if value is not None}
        k["verdicts"] = dict(sorted(k["verdicts"].items()))
        k["verdict_nodes"] = dict(sorted(k["verdict_nodes"].items()))
        k["earlier_verdicts"] = dict(sorted(k["earlier_verdicts"].items()))
        k["cpu_hours_allocated"] = round(k["cpu_hours_allocated"], 4)
        k["cpu_hours_used"] = round(k["cpu_hours_used"], 6)
        k["suggestion"] = suggestion
        out.append(k)
    totals: Counter = Counter()
    earlier: Counter = Counter()
    for k in out:
        totals.update(k["verdicts"])
        earlier.update(k["earlier_verdicts"])
    notice, notice_yaml = ceiling_notice(project.config, limit)
    return {"kinds": out, "verdicts": dict(sorted(totals.items())), "earlier_verdicts": dict(sorted(earlier.items())),
            "untrusted_memory": sum(1 for k in out for pt in k["points"]
                                    if pt["observed_ram_gb"] is not None and not pt["max_rss_trusted"]),
            "ceiling": limit,
            "factors": {"time": t_mult, "ram": r_mult, "min_time_minutes": min_time, "min_ram_gb": min_ram},
            "suggested_yaml": suggested_yaml(block), "ceiling_notice": notice, "ceiling_yaml": notice_yaml,
            "models": models(project)}


def suggested_yaml(block: dict[str, dict[str, float]]) -> str:
    """The text to merge into the next run's project config; valid YAML (comments aside)."""
    if not block:
        return ""
    header = ("# Suggested by the simmgr dashboard for the next run. Merge into the resources section of the project\n"
              "# config; kinds you already set there keep their other keys (cpus, model).\n"
              "# time_minutes and ram_gb are predictions: simmgr plan applies the safety multipliers itself.\n")
    return header + yaml.safe_dump({"resources": {"kinds": block}}, sort_keys=False)


def ceiling_notice(config: dict[str, Any], limit: dict[str, Any]) -> tuple[str | None, str]:
    """A sentence and the YAML lines to change when the project's limits exceed the ceiling, else ``(None, "")``."""
    resources_config = config.get("resources", {})
    over, lines = [], {}
    for key, name, ceil, unit in (("max_job_time_minutes", "time limit", limit["time_minutes"], "min"),
                                  ("max_ram_gb", "memory limit", limit["ram_gb"], "GB")):
        value = _float(resources_config.get(key))
        if value is not None and value > ceil:
            over.append(f"{name} ({key}: {value:g} {unit}) is above the ceiling of {ceil:g} {unit}")
            lines[key] = int(ceil) if float(ceil).is_integer() else ceil
    if not over:
        return None, ""
    text = ("The project's " + " and its ".join(over) + ". Lowering max_job_time_minutes also changes how full the planner "
            "packs a group, so it is your choice, not part of the suggestion.")
    return text, yaml.safe_dump({"resources": lines}, sort_keys=False)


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
