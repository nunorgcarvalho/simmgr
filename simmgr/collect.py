"""Collect: learn what happened to active attempts and move the frontier (design section 6.4).

This is the controller's side of a scheduled run and the seam S5 extends (failure
classification from Slurm stderr, per-attempt memory, resource assessment, retries). The
evidence, in order of precedence:

1. The group log (``logs/groups/<plan>_<group>.jsonl``, written by the array task): a
   ``group_node_finished`` line for the attempt gives its outcome directly
   (:func:`outcome_status`): built or skipped is ``succeeded``; failed carries its status;
   blocked is ``blocked_by_parent``; claimed is ``claimed_elsewhere``.
2. The node's completion marker: a complete artifact means ``succeeded`` even without a log line.
3. Slurm (``probe``, by default ``sacct``): once the job has ended, an attempt that started but
   has no outcome takes the Slurm failure class (OOM, timeout, node) or ``failed_unknown``; one
   that never started in a group that ran is ``not_started_due_to_group_failure``. While the
   job is pending or running the attempt stays ``submitted``, or becomes ``running`` once its
   ``group_node_started`` line exists.

Afterwards every complete marker the registry does not know yet is recorded
(:func:`simmgr.registry.record_artifact`), whatever process made it, and statuses are refreshed
so that children of new successes become ready and descendants of failures become blocked.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping

from . import status as st
from .artifacts import is_complete, read_marker
from .config import configured_path, registry_path
from .logging_utils import read_jsonl
from .nodestore import artifact_dir
from .noderun import BLOCKED, BUILT, CLAIMED, FAILED, SKIPPED
from .registry import connect, record_artifact, refresh_statuses, rows, transaction, update_metadata
from .slurm import classify_slurm_state, sacct_attempt_info
from .time_utils import utc_now

TERMINAL_SLURM = ("COMPLETED", "FAILED", "CANCELLED", "TIMEOUT", "OUT_OF_MEMORY", "OOM", "NODE_FAIL", "PREEMPTED", "BOOT_FAIL", "DEADLINE")

Probe = Callable[[Mapping[str, Any]], dict[str, Any]]


def outcome_status(outcome: Mapping[str, Any]) -> str:
    """The attempt status for one node outcome of the runner (``NodeOutcome.as_dict()``)."""
    kind = outcome.get("outcome")
    if kind in (BUILT, SKIPPED):
        return st.SUCCEEDED
    if kind == FAILED:
        return outcome.get("status") or st.FAILED_SIMULATOR_ERROR
    if kind == BLOCKED:
        return st.BLOCKED_BY_PARENT
    if kind == CLAIMED:
        return st.CLAIMED_ELSEWHERE
    raise ValueError(f"unknown node outcome {kind!r}")


def sacct_probe(attempt: Mapping[str, Any]) -> dict[str, Any]:
    return sacct_attempt_info(attempt.get("slurm_job_id"), attempt.get("slurm_array_task_id"))


def _group_log(path: str | None, cache: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """``{"exists": bool, "started": {attempt: line}, "finished": {attempt: line}}`` for one log."""
    key = path or ""
    if key not in cache:
        info: dict[str, Any] = {"exists": bool(path) and Path(path).exists(), "started": {}, "finished": {}}
        for line in read_jsonl(path) if info["exists"] else []:
            aid = line.get("attempt_id")
            if aid and line.get("event") == "group_node_started":
                info["started"][aid] = line
            elif aid and line.get("event") == "group_node_finished":
                info["finished"][aid] = line
        cache[key] = info
    return cache[key]


def classify_attempt(
    attempt: Mapping[str, Any], nodes_dir: Path, log_cache: dict[str, dict[str, Any]], probe: Probe
) -> tuple[str, dict[str, Any]]:
    """The new status of one active attempt and the fields to record."""
    log = _group_log(attempt.get("attempt_log_path"), log_cache)
    aid = attempt["attempt_id"]
    finished = log["finished"].get(aid)
    started = log["started"].get(aid)
    fields: dict[str, Any] = {}
    if started:
        fields["started_at"] = started.get("timestamp")
    if finished:
        fields.update(ended_at=finished.get("timestamp"), elapsed_seconds=finished.get("elapsed_seconds"),
                      exit_reason=finished.get("reason") or finished.get("outcome"))
        return outcome_status(finished), fields
    if is_complete(nodes_dir, attempt["node_id"], "marker"):
        return st.SUCCEEDED, {**fields, "exit_reason": "complete artifact; no outcome in the group log"}
    if not attempt.get("slurm_job_id"):
        return attempt["status"], fields  # a local attempt is finalized by the local runner
    slurm = probe(attempt) or {}
    state = (slurm.get("slurm_state") or "").upper()
    if not state or not any(token in state for token in TERMINAL_SLURM):
        return (st.RUNNING if started else attempt["status"]), fields
    failure = classify_slurm_state(state)
    for key in ("elapsed_seconds", "exit_code"):
        if slurm.get(key) is not None and key not in fields:
            fields[key] = slurm[key]
    if started:
        return failure or st.FAILED_UNKNOWN, {**fields, "exit_reason": slurm.get("slurm_state")}
    if log["exists"]:
        return st.NOT_STARTED, {**fields, "exit_reason": f"group ended ({slurm.get('slurm_state')}) before this node started"}
    return failure or st.FAILED_UNKNOWN, {**fields, "exit_reason": f"no group log; Slurm state {slurm.get('slurm_state')}"}


def collect(config: dict[str, Any], plan: str | None = None, probe: Probe | None = None) -> dict[str, int]:
    """Update active attempts (of one plan, or all), record complete artifacts; return status counts."""
    probe = probe or sacct_probe
    nodes_dir = configured_path(config, "nodes_dir")
    clauses = [f"status IN ({','.join('?' for _ in st.ACTIVE)})"]
    params: list[Any] = sorted(st.ACTIVE)
    if plan:
        clauses.append("plan_id = ?")
        params.append(plan)
    with connect(registry_path(config)) as conn:
        active = rows(conn, "SELECT * FROM attempts WHERE " + " AND ".join(clauses) + " ORDER BY attempt_id", params)
        unknown = [r["id"] for r in rows(conn, "SELECT id FROM nodes WHERE artifact_path IS NULL ORDER BY id")]
    log_cache: dict[str, dict[str, Any]] = {}
    updates = [(a, *classify_attempt(a, nodes_dir, log_cache, probe)) for a in active]
    # unknown artifacts, plus the ones just rebuilt (a forced rebuild replaces the recorded summary)
    rebuilt = [a["node_id"] for a, status, _ in updates if status == st.SUCCEEDED]
    complete = [n for n in dict.fromkeys(unknown + rebuilt) if is_complete(nodes_dir, n, "marker")]
    counts: dict[str, int] = {}
    with connect(registry_path(config)) as conn, transaction(conn):
        now = utc_now()
        for attempt, status, fields in updates:
            counts[status] = counts.get(status, 0) + 1
            conn.execute(
                """
                UPDATE attempts SET status = ?, started_at = COALESCE(?, started_at), ended_at = COALESCE(?, ended_at),
                  elapsed_seconds = COALESCE(?, elapsed_seconds), exit_code = COALESCE(?, exit_code),
                  exit_reason = COALESCE(?, exit_reason), updated_at = ?
                WHERE attempt_id = ?
                """,
                (status, fields.get("started_at"), fields.get("ended_at"), fields.get("elapsed_seconds"),
                 fields.get("exit_code"), fields.get("exit_reason"), now, attempt["attempt_id"]),
            )
        for node_id in complete:
            record_artifact(conn, node_id, str(artifact_dir(nodes_dir, node_id)), read_marker(nodes_dir, node_id).get("summary"))
        refresh_statuses(conn, list(dict.fromkeys([a["node_id"] for a, _, _ in updates] + complete)))
        update_metadata(conn)
    if complete:
        counts["artifacts_recorded"] = len(complete)  # includes artifacts of attempts that just succeeded
    return counts
