"""The fact tables of one project, in memory, and the view of them with the live overlay (design 7.2).

:class:`Facts` is read once per registry fingerprint from a read-only connection: per node its row,
per study its sheet, collection path, axes, replicates and labels, the (study, node) pairs, the
attempts, the plans (with the wave of each array from ``plan.json``) and the verdicts of the
plans' ``resource_assessment.tsv``. Grouping is done in Python over these.

:class:`View` lays the live overlay (:mod:`simmgr.dash.overlay`) over the facts: the status a
node or attempt would have after ``collect``, marked ``live``. Everything the dashboard shows
reads through a view, so the registry and the overlay can never be mixed up.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from .. import status as st
from ..tsv import read_tsv

STATES = ("done", "running", "queued", "pending", "blocked", "failed")
STATE_ORDER = {s: i for i, s in enumerate(STATES)}

_STATE_OF = {
    st.SUCCEEDED: "done",
    st.RUNNING: "running",
    st.SUBMITTED: "queued",
    st.SUBMITTING: "queued",
    st.READY: "pending",
    st.WAITING: "pending",
    st.BLOCKED: "blocked",
    st.BLOCKED_BY_PARENT: "blocked",  # an attempt that did not run because a parent had no artifact
    st.CLAIMED_ELSEWHERE: "pending",  # an attempt that did not run because another process held the node
}


def state_of(status: str | None) -> str:
    """The status group (design 2.2) of a simmgr node or attempt status."""
    if status in st.FAILED:
        return "failed"
    return _STATE_OF.get(status or "", "pending")


def empty_counts() -> dict[str, int]:
    return {**{s: 0 for s in STATES}, "total": 0}


def counts_of(states: Iterable[str]) -> dict[str, int]:
    out = empty_counts()
    for s in states:
        out[s] += 1
        out["total"] += 1
    return out


@dataclass
class Facts:
    """The registry of one project, as plain Python tables (read-only; never written back)."""

    nodes: dict[str, dict[str, Any]] = field(default_factory=dict)
    parents: dict[str, list[tuple[str, str]]] = field(default_factory=dict)  # child -> [(input, parent)]
    children: dict[str, list[tuple[str, str]]] = field(default_factory=dict)  # parent -> [(input, child)]
    sheets: dict[str, dict[str, Any]] = field(default_factory=dict)
    studies: dict[str, dict[str, Any]] = field(default_factory=dict)
    pairs: list[tuple[str | None, str, str | None]] = field(default_factory=list)  # (study, node, role)
    study_nodes: dict[str, list[tuple[str, str]]] = field(default_factory=dict)  # study -> [(role, node)]
    node_studies: dict[str, list[str]] = field(default_factory=dict)
    attempts: dict[str, dict[str, Any]] = field(default_factory=dict)
    node_attempts: dict[str, list[str]] = field(default_factory=dict)  # node -> attempt ids, oldest first
    plans: dict[str, dict[str, Any]] = field(default_factory=dict)
    assessment: dict[str, dict[str, str]] = field(default_factory=dict)  # attempt id -> assessment row
    metadata: dict[str, str] = field(default_factory=dict)
    label_names: list[str] = field(default_factory=list)
    nodes_dir: Path | None = None
    tool_versions: dict[str, str | None] = field(default_factory=dict)  # read lazily from markers

    @classmethod
    def load(cls, conn: sqlite3.Connection, plans_dir: Path | None = None,
             labels: Mapping[str, Mapping[str, list[Any]]] | None = None) -> "Facts":
        """Read every table once. ``labels`` is ``{study_id: {name: [values]}}`` (sidecars.resolve_labels)."""
        f = cls()
        f.metadata = {r[0]: r[1] for r in conn.execute("SELECT key, value FROM registry_metadata")}
        cols = ("id, digest, kind, tool, schema, behavior, status, attempt_count, best_attempt_id, artifact_path, "
                "summary_json, first_seen_at, updated_at")
        for r in conn.execute(f"SELECT {cols} FROM nodes"):
            f.nodes[r[0]] = dict(zip(("id", "digest", "kind", "tool", "schema", "behavior", "status", "attempt_count",
                                      "best_attempt_id", "artifact_path", "summary_json", "first_seen_at",
                                      "updated_at"), tuple(r)))
        for child, input_name, parent in conn.execute("SELECT child, input_name, parent FROM edges ORDER BY child, input_name"):
            f.parents.setdefault(child, []).append((input_name, parent))
            f.children.setdefault(parent, []).append((input_name, child))
        for r in conn.execute("SELECT sheet_id, tool, name, source_path, created_at FROM sheets"):
            f.sheets[r[0]] = {"sheet_id": r[0], "tool": r[1], "name": r[2], "source_path": r[3], "created_at": r[4]}
        labels = labels or {}
        names: set[str] = set()
        for r in conn.execute("SELECT study_id, sheet_id, collection_path, axis_values_json, replicates_json, spec_digest, "
                              "created_at FROM studies"):
            sheet = f.sheets.get(r[1], {})
            study_labels = dict(labels.get(r[0], {}))
            names.update(study_labels)
            f.studies[r[0]] = {
                "study_id": r[0], "sheet_id": r[1], "sheet_name": sheet.get("name"), "set": r[2],
                "axes": _json(r[3], {}), "replicates": _json(r[4], {}), "spec_digest": r[5], "created_at": r[6],
                "labels": study_labels,
            }
        f.label_names = sorted(names)
        used: set[str] = set()
        for study, role, node in conn.execute("SELECT study_id, local_name, node_id FROM study_nodes ORDER BY study_id, local_name"):
            f.study_nodes.setdefault(study, []).append((role, node))
            used.add(node)
        # the unit is the pair (study, node): one pair per distinct node of a study (selection.py)
        for study, rolenodes in f.study_nodes.items():
            seen: dict[str, str] = {}
            for role, node in rolenodes:
                seen.setdefault(node, role)
            for node, role in sorted(seen.items()):
                f.pairs.append((study, node, role))
                f.node_studies.setdefault(node, []).append(study)
        f.pairs += [(None, n, None) for n in sorted(set(f.nodes) - used)]
        acols = ("attempt_id, node_id, attempt, status, plan_id, group_id, array_id, slurm_job_id, slurm_array_task_id, "
                 "allocated_time_minutes, allocated_ram_gb, allocated_cpus, attempt_log_path, created_at, submitted_at, "
                 "started_at, ended_at, elapsed_seconds, max_rss_gb, max_rss_source, exit_code, exit_reason, updated_at")
        names_a = [c.strip() for c in acols.split(",")]
        for r in conn.execute(f"SELECT {acols} FROM attempts ORDER BY node_id, attempt"):
            row = dict(zip(names_a, tuple(r)))
            f.attempts[row["attempt_id"]] = row
            f.node_attempts.setdefault(row["node_id"], []).append(row["attempt_id"])
        for r in conn.execute("SELECT plan_id, plan_path, created_at, submitted_at, status, selection_summary, "
                              "resource_model_id, notes FROM plans ORDER BY plan_id"):
            f.plans[r[0]] = {"plan_id": r[0], "plan_path": r[1], "created_at": r[2], "submitted_at": r[3], "status": r[4],
                             "selection": r[5], "resource_model_id": r[6], "flags": _json(r[7], {}) or {}}
        for plan_id, plan in f.plans.items():
            directory = Path(plan["plan_path"]) if plan.get("plan_path") else (plans_dir / plan_id if plans_dir else None)
            plan["dir"] = str(directory) if directory else None
            plan["json"] = _read_json(directory / "plan.json") if directory else None
            plan["wave_of_array"] = {a.get("array_id"): a.get("wave") for a in (plan["json"] or {}).get("arrays", [])}
            plan["config"] = _plan_config(directory) if directory else None
            for row in _read_tsv(directory / "resource_assessment.tsv") if directory else []:
                if row.get("attempt_id") and row.get("row_type") != "group":
                    f.assessment[row["attempt_id"]] = row
        return f

    def wave(self, attempt: Mapping[str, Any]) -> int | None:
        plan = self.plans.get(attempt.get("plan_id") or "")
        if not plan:
            return None
        wave = plan["wave_of_array"].get(attempt.get("array_id"))
        return int(wave) if isinstance(wave, (int, float)) else None

    def verdict(self, attempt_id: str | None) -> str | None:
        row = self.assessment.get(attempt_id or "")
        return (row.get("verdict") or None) if row else None


_CONFIG_ARG = re.compile(r"--project-config(?:\s+|=)(\S+)")


def _plan_config(directory: Path) -> str | None:
    """The config a plan was made with, as its ``sbatch_commands.sh`` names it (one path), else None.
    Until ``simmgr plan`` records it in ``plan.json`` (design E7), this is where it is written."""
    try:
        text = (directory / "sbatch_commands.sh").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    found = set()
    for raw in _CONFIG_ARG.findall(text):
        try:
            found.add(shlex.split(raw)[0])
        except ValueError:
            found.add(raw.strip("'\""))
    return found.pop() if len(found) == 1 else None


def memory_interval() -> float:
    """Slurm's memory sampling interval: the one collect read (``scontrol``), else the default. The
    dashboard does not ask Slurm for it itself (its queries are a fixed list)."""
    from .. import slurm

    return slurm._interval_cache[0] if slurm._interval_cache else slurm.DEFAULT_ACCOUNTING_INTERVAL


def rss_trusted(attempt: Mapping[str, Any]) -> bool:
    """Whether an attempt's memory figure is a measurement. A figure from Slurm's accounting
    (``slurm``, or a ``group_peak`` taken from it) of a task shorter than twice the sampling
    interval is not: the sampler misses short tasks and reports about a megabyte (design 4.5)."""
    from ..slurm import sacct_memory_trusted

    if attempt.get("max_rss_gb") is None:
        return False
    if attempt.get("max_rss_source") in ("slurm", "group_peak"):
        return sacct_memory_trusted(attempt.get("elapsed_seconds"), memory_interval())
    return True


def elapsed_so_far(attempt: Mapping[str, Any], now: datetime | None = None) -> float:
    """An attempt's elapsed seconds; for one running (started, not ended), the time since it started."""
    if attempt.get("elapsed_seconds") is not None:
        return float(attempt["elapsed_seconds"])
    if attempt.get("started_at") and not attempt.get("ended_at") and state_of(attempt.get("status")) == "running":
        try:
            then = datetime.fromisoformat(str(attempt["started_at"]).replace("Z", "+00:00"))
        except ValueError:
            return 0.0
        if then.tzinfo is None:
            then = then.replace(tzinfo=timezone.utc)
        return max(0.0, ((now or datetime.now(timezone.utc)) - then).total_seconds())
    return 0.0


def _json(text: str | None, default: Any) -> Any:
    if text is None:
        return default
    try:
        return json.loads(text)
    except ValueError:
        return default


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _read_tsv(path: Path) -> list[dict[str, str]]:
    try:
        return read_tsv(path) if path.is_file() else []
    except (OSError, ValueError):
        return []


# --- the view: facts with the live overlay ------------------------------------------------------------


@dataclass
class Overlay:
    """What collect would change now (from :func:`simmgr.collect.dry_run_collect`), as plain maps."""

    attempts: dict[str, dict[str, Any]] = field(default_factory=dict)  # attempt id -> {column: new value}
    nodes: dict[str, dict[str, Any]] = field(default_factory=dict)  # node id -> {column: new value}
    notes: dict[str, str] = field(default_factory=dict)  # node id -> why it is live
    as_of: str | None = None
    available: bool = False
    error: str | None = None


class View:
    """Facts with the overlay applied: what every response reads."""

    def __init__(self, facts: Facts, overlay: Overlay | None = None):
        self.facts = facts
        self.overlay = overlay or Overlay()
        self._attempt_cache: dict[str, dict[str, Any]] = {}
        self._node_stats: dict[str, dict[str, Any]] | None = None
        self._node_table: dict[str, tuple] | None = None

    # nodes
    def status(self, node: str) -> str:
        change = self.overlay.nodes.get(node)
        if change and "status" in change:
            return change["status"]
        return self.facts.nodes[node]["status"]

    def state(self, node: str) -> str:
        return state_of(self.status(node))

    def live(self, node: str) -> bool:
        return node in self.overlay.nodes

    def live_note(self, node: str) -> str | None:
        return self.overlay.notes.get(node) if self.live(node) else None

    # attempts
    def attempt(self, attempt_id: str) -> dict[str, Any]:
        cached = self._attempt_cache.get(attempt_id)
        if cached is None:
            row = dict(self.facts.attempts[attempt_id])
            change = self.overlay.attempts.get(attempt_id)
            if change:
                row.update(change)
            row["_live"] = bool(change)
            cached = self._attempt_cache[attempt_id] = row
        return cached

    def attempts_of(self, node: str) -> list[dict[str, Any]]:
        return [self.attempt(a) for a in self.facts.node_attempts.get(node, ())]

    def latest_attempt(self, node: str) -> dict[str, Any] | None:
        """The node's latest attempt that ran (non-runs say nothing about the node), else its latest."""
        ids = self.facts.node_attempts.get(node, ())
        if not ids:
            return None
        for aid in reversed(ids):
            row = self.attempt(aid)
            if row["status"] not in st.NOT_RUN:
                return row
        return self.attempt(ids[-1])

    def last_attempt(self, node: str) -> dict[str, Any] | None:
        """The node's attempt with the highest attempt number, whatever it was: what ``plan``, ``wave``
        and ``verdict`` refer to in ``simmgr select`` and in the packing dimensions."""
        ids = self.facts.node_attempts.get(node, ())
        return self.attempt(ids[-1]) if ids else None

    def attempt_row(self, attempt_id: str) -> dict[str, Any]:
        """An attempt as the ``attempt_row`` of common.schema.json."""
        a = self.attempt(attempt_id)
        node = self.facts.nodes.get(a["node_id"], {})
        live = a["_live"]
        return {
            "attempt_id": a["attempt_id"], "node": a["node_id"], "kind": node.get("kind", ""), "attempt": a["attempt"],
            "status": a["status"], "state": state_of(a["status"]), "live": live,
            "live_note": self.overlay.notes.get(a["node_id"]) if live else None,
            "plan": a["plan_id"], "wave": self.facts.wave(a), "array": a["array_id"], "group_id": a["group_id"],
            "slurm_job_id": _str(a["slurm_job_id"]), "slurm_array_task_id": _str(a["slurm_array_task_id"]),
            "allocated": {"time_minutes": a["allocated_time_minutes"], "ram_gb": a["allocated_ram_gb"],
                          "cpus": a["allocated_cpus"]},
            "used": {"elapsed_seconds": a["elapsed_seconds"], "max_rss_gb": a["max_rss_gb"],
                     "max_rss_source": a["max_rss_source"], "max_rss_trusted": rss_trusted(a)},
            "submitted_at": a["submitted_at"], "started_at": a["started_at"], "ended_at": a["ended_at"],
            "exit_code": a["exit_code"], "exit_reason": a["exit_reason"] or None,
            "verdict": self.facts.verdict(a["attempt_id"]),
        }

    # per-node roll-ups, computed once per view
    def node_stats(self) -> dict[str, dict[str, Any]]:
        """Per node: time used, CPU hours allocated and used, peak memory and its source, last change, problem."""
        if self._node_stats is None:
            now = datetime.now(timezone.utc)
            out: dict[str, dict[str, Any]] = {}
            for node, info in self.facts.nodes.items():
                elapsed = alloc = used = 0.0
                peak = None
                source = None
                last = info.get("updated_at")
                for a in self.attempts_of(node):
                    cpus = a["allocated_cpus"] or 1
                    seconds = elapsed_so_far(a, now)
                    elapsed += seconds
                    used += seconds * cpus / 3600.0
                    alloc += (a["allocated_time_minutes"] or 0) * cpus / 60.0
                    if rss_trusted(a) and (peak is None or a["max_rss_gb"] > peak):
                        peak, source = a["max_rss_gb"], a["max_rss_source"]
                    for stamp in (a["ended_at"], a["started_at"], a["submitted_at"]):
                        if stamp and (last is None or stamp > last):
                            last = stamp
                out[node] = {"elapsed_seconds": elapsed, "allocated_cpu_hours": alloc, "used_cpu_hours": used,
                             "peak_rss_gb": peak, "peak_rss_source": source, "last_change": last,
                             "problem": self._problem(node)}
            self._node_stats = out
        return self._node_stats

    def tool_version(self, node: str) -> str | None:
        """The tool version recorded in the node's completion marker (read once, only when asked)."""
        cache = self.facts.tool_versions
        if node not in cache:
            value = None
            if self.facts.nodes_dir is not None and self.facts.nodes[node].get("artifact_path"):
                from ..nodestore import marker_path

                marker = _read_json(marker_path(self.facts.nodes_dir, node))
                value = marker.get("tool_version") if isinstance(marker, dict) else None
            cache[node] = None if value is None else str(value)
        return cache[node]

    def node_table(self) -> dict[str, tuple]:
        """Per node, the tuple the tree's roll-ups sum: (state, elapsed s, CPU h allocated, CPU h used,
        peak GB, last change, has a problem, live)."""
        if self._node_table is None:
            stats = self.node_stats()
            self._node_table = {
                n: (self.state(n), s["elapsed_seconds"], s["allocated_cpu_hours"], s["used_cpu_hours"],
                    s["peak_rss_gb"], s["last_change"], s["problem"] is not None, self.live(n))
                for n, s in stats.items()}
        return self._node_table

    def _problem(self, node: str) -> str | None:
        """The problem code (problems.CODES) a node carries by itself, or None."""
        from .problems import node_problem

        return node_problem(self, node)


def _str(value: Any) -> str | None:
    return None if value is None or value == "" else str(value)


def registry_key(path: Path) -> tuple[int, int, int, int]:
    """Size and modification time of the registry file and of its write-ahead log, if any."""
    try:
        s = os.stat(path)
        main = (s.st_size, s.st_mtime_ns)
    except OSError:
        main = (-1, -1)
    try:
        w = os.stat(str(path) + "-wal")
        wal = (w.st_size, w.st_mtime_ns)
    except OSError:
        wal = (0, 0)
    return main + wal
