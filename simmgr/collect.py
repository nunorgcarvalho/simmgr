"""Collect: learn what happened to active attempts and move the frontier (design section 6.4).

This is the controller's side of a scheduled run: it classifies failures (including from the
task's stderr), records per-attempt memory and writes the resource assessment of each plan.
Retry rules are in :mod:`simmgr.retry`. The evidence, in order of precedence:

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
4. The array task's stderr file (:func:`simmgr.slurm.stderr_class`), consulted only for the
   *culprit* of a dead task (the one node that had started and not finished) and only when
   sacct has no specific class (nothing, or a generic FAILED/CANCELLED). A node that finished
   with a generic failure is reclassified from stderr only when it was killed by a signal
   (exit code -9/137) or was the last node to start in its group: stderr is shared by the
   whole group, so a node that failed on its own earlier must not inherit a later node's OOM.

Memory: ``max_rss_gb`` comes first from the worker's own measurement of the node, the
``peak_rss_gb`` of its ``group_node_finished`` line (``max_rss_source = 'worker'``; see
:mod:`simmgr.memory`). Failing that, from sacct, which reports one peak per Slurm task: it is the
attempt's figure when it is alone in its task (``'slurm'``) and an upper bound for each member of a
group (``'group_peak'``), and it is trusted only when the task ran at least twice the accounting
interval (:func:`simmgr.slurm.sacct_memory_trusted`), since its sampler misses short tasks.
Attempts that ended before sacct had the figure are completed by a later collect
(:func:`backfill_memory`).

A task that Slurm ended (any terminal state, including TIMEOUT and OUT_OF_MEMORY) cannot run its
cleanup, so it leaves the ``claim/`` of the node it was building. Once the attempt is classified,
collect removes that claim when its owner is this attempt's Slurm job and array task
(:func:`simmgr.claims.release_if_owned_by`); a claim held by anything else is left alone.

Afterwards every complete marker the registry does not know yet is recorded
(:func:`simmgr.registry.record_artifact`), whatever process made it, and statuses are refreshed
so that children of new successes become ready and descendants of failures become blocked.
"""

from __future__ import annotations

import contextlib
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from . import status as st
from .artifacts import check_artifact, is_complete, read_marker
from .config import configured_path, registry_path
from .logging_utils import read_jsonl
from .claims import is_owned_by, release_if_owned_by
from .nodestore import artifact_dir, claim_path
from .noderun import BLOCKED, BUILT, CLAIMED, FAILED, SKIPPED
from .registry import connect, connect_readonly, record_artifact, refresh_statuses, rows, transaction, update_metadata
from .slurm import (SacctCache, accounting_interval, classify_slurm_state, find_job_by_name, sacct_attempt_info,
                    sacct_memory_trusted, stderr_class)
from .time_utils import utc_now
from .tsv import read_tsv, write_tsv

TERMINAL_SLURM = ("COMPLETED", "FAILED", "CANCELLED", "TIMEOUT", "OUT_OF_MEMORY", "OOM", "NODE_FAIL", "PREEMPTED", "BOOT_FAIL", "DEADLINE")

Probe = Callable[[Mapping[str, Any]], dict[str, Any]]

KILL_EXIT_CODES = (-9, 9, 137, -15, 15, 143)  # SIGKILL or SIGTERM as a Python subprocess, a shell, and Slurm report them
SUBMIT_GRACE_MINUTES = 10  # a 'submitting' attempt this young may still have its sbatch running
RECORD_TIMEOUT_MINUTES = 30  # a submitted attempt Slurm has no record of for this long is lost
GENERIC_FAILURES = (st.FAILED_SIMULATOR_ERROR, st.FAILED_UNKNOWN)
MEMORY_BACKFILL_HOURS = 48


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
    attempt: Mapping[str, Any],
    nodes_dir: Path,
    log_cache: dict[str, dict[str, Any]],
    probe: Probe,
    *,
    config: Mapping[str, Any] | None = None,
    group_sizes: Mapping[tuple[Any, Any], int] | None = None,
    interval: float | None = None,
) -> tuple[str, dict[str, Any]]:
    """The new status of one active attempt and the fields to record.

    ``config`` enables the stderr evidence (it locates the logs); ``group_sizes`` maps
    ``(plan_id, group_id)`` to the number of attempts in that Slurm task, which decides whether
    the sacct peak memory belongs to this attempt alone; ``interval`` is Slurm's memory sampling
    interval in seconds (default: ask Slurm).
    """
    log = _group_log(attempt.get("attempt_log_path"), log_cache)
    aid = attempt["attempt_id"]
    finished = log["finished"].get(aid)
    started = log["started"].get(aid)
    alone = (group_sizes or {}).get((attempt.get("plan_id"), attempt.get("group_id"))) == 1
    fields: dict[str, Any] = {}
    if started:
        fields["started_at"] = started.get("timestamp")
    if finished:
        fields.update(ended_at=finished.get("timestamp"), elapsed_seconds=finished.get("elapsed_seconds"),
                      exit_reason=finished.get("reason") or finished.get("outcome"))
        status = outcome_status(finished)
        if finished.get("exit_code") is not None:
            fields["exit_code"] = finished["exit_code"]
        if status in GENERIC_FAILURES:
            killed = finished.get("exit_code") in KILL_EXIT_CODES
            last = bool(log["started"]) and next(reversed(log["started"])) == aid
            found = stderr_class(config, attempt) if (killed or last) else None
            if found:
                return found, {**fields, "exit_reason": f"slurm stderr: {found}"}
        if status in GENERIC_FAILURES and finished.get("exit_code") in (-15, 15, 143):
            # the task caught SIGTERM (Slurm's time limit, preemption or scancel): sacct names which
            slurm = probe(attempt) if attempt.get("slurm_job_id") else {}
            named = classify_slurm_state((slurm or {}).get("slurm_state"))
            if named and named != st.FAILED_UNKNOWN:
                return named, {**fields, "exit_reason": f"terminated by SIGTERM; Slurm state {slurm['slurm_state']}"}
        if finished.get("peak_rss_gb") is not None:
            fields.update(max_rss_gb=finished["peak_rss_gb"], max_rss_source="worker")
        elif attempt.get("slurm_job_id") and not attempt.get("max_rss_gb") and finished.get("outcome") in (BUILT, FAILED):
            fields.update(_memory_fields(probe(attempt) or {}, alone, interval))
        return status, fields
    if is_complete(nodes_dir, attempt["node_id"], "marker"):
        return st.SUCCEEDED, {**fields, "exit_reason": "complete artifact; no outcome in the group log"}
    if not attempt.get("slurm_job_id"):
        return attempt["status"], fields  # a local attempt is finalized by the local runner
    slurm = probe(attempt) or {}
    state = (slurm.get("slurm_state") or "").upper()
    if not state and not started and not slurm.get("unavailable"):
        # Slurm has no record of the job (a job cancelled while pending and then purged, or a
        # submission that never reached the queue): after a while it is lost, not waiting
        age = _age_minutes(attempt.get("submitted_at") or attempt.get("created_at"))
        limit = float(((config or {}).get("slurm") or {}).get("record_timeout_minutes", RECORD_TIMEOUT_MINUTES))
        if age is not None and age >= limit:
            return st.FAILED_UNKNOWN, {**fields, "exit_reason": f"submitted with no Slurm record for {age:.0f} minutes"}
    if not state or not any(token in state for token in TERMINAL_SLURM):
        return (st.RUNNING if started else attempt["status"]), fields
    failure = classify_slurm_state(state)
    fields["slurm_ended"] = True  # the task is over, so a claim it still holds is orphaned (see collect)
    for key in ("elapsed_seconds", "exit_code"):
        if slurm.get(key) is not None and key not in fields:
            fields[key] = slurm[key]
    if alone or started:
        fields.update(_memory_fields(slurm, alone, interval))
    if started or not log["exists"]:
        reason = slurm.get("slurm_state")
        if failure in (None, st.FAILED_UNKNOWN):
            found = stderr_class(config, attempt)
            if found:
                failure, reason = found, f"slurm stderr: {found} (sacct: {slurm.get('slurm_state')})"
        if not started:
            reason = f"no group log; Slurm state {reason}"
        return failure or st.FAILED_UNKNOWN, {**fields, "exit_reason": reason}
    return st.NOT_STARTED, {**fields, "exit_reason": f"group ended ({slurm.get('slurm_state')}) before this node started"}


def _age_minutes(stamp: str | None) -> float | None:
    if not stamp:
        return None
    try:
        then = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - then).total_seconds() / 60.0


def _memory_fields(slurm: Mapping[str, Any], alone: bool = True, interval: float | None = None) -> dict[str, Any]:
    """``max_rss_gb`` from a terminal sacct record of a task that ran long enough to be sampled,
    else nothing (sacct may lag the log). For a member of a group the figure is the group's peak,
    an upper bound for the member (source ``group_peak``)."""
    state = (slurm.get("slurm_state") or "").upper()
    if slurm.get("max_rss_gb") is None or not any(token in state for token in TERMINAL_SLURM):
        return {}
    if not sacct_memory_trusted(slurm.get("elapsed_seconds"), interval if interval is not None else accounting_interval()):
        return {}
    return {"max_rss_gb": slurm["max_rss_gb"], "max_rss_source": "slurm" if alone else "group_peak"}


def group_sizes(conn) -> dict[tuple[Any, Any], int]:
    """Attempts per ``(plan_id, group_id)``: one Slurm task runs one group."""
    found = rows(conn, "SELECT plan_id, group_id, COUNT(*) AS n FROM attempts WHERE group_id IS NOT NULL GROUP BY plan_id, group_id")
    return {(r["plan_id"], r["group_id"]): r["n"] for r in found}


def plan_backfill(conn, probe: Probe, hours: float = MEMORY_BACKFILL_HOURS, interval: float | None = None) -> list[tuple[Any, str, str]]:
    """``(max_rss_gb, source, attempt_id)`` for recently ended attempts sacct can now report.

    Reads the registry and asks Slurm, writes nothing: the Slurm calls must stay outside write
    transactions (a slow ``sacct`` would hold the registry lock). Apply with :func:`apply_backfill`.
    Once sacct says the job is over, an attempt with no figure is marked ``max_rss_source =
    'unavailable'`` so it is never probed again.
    """
    sizes = group_sizes(conn)
    horizon = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S")
    candidates = rows(
        conn,
        """SELECT * FROM attempts WHERE slurm_job_id IS NOT NULL AND max_rss_gb IS NULL AND max_rss_source IS NULL
           AND (status = 'succeeded' OR status LIKE 'failed_%') AND updated_at >= ? ORDER BY attempt_id""",
        (horizon,),
    )
    out = []
    for attempt in candidates:
        alone = sizes.get((attempt["plan_id"], attempt["group_id"])) == 1
        slurm = probe(attempt) or {}
        state = (slurm.get("slurm_state") or "").upper()
        if not any(token in state for token in TERMINAL_SLURM):
            continue
        found = _memory_fields(slurm, alone, interval)
        out.append((found.get("max_rss_gb"), found.get("max_rss_source", "unavailable"), attempt["attempt_id"]))
    return out


def apply_backfill(conn, planned: list[tuple[Any, str, str]]) -> int:
    for rss, source, attempt_id in planned:
        conn.execute("UPDATE attempts SET max_rss_gb = ?, max_rss_source = ? WHERE attempt_id = ?", (rss, source, attempt_id))
    return sum(1 for rss, _, _ in planned if rss is not None)


def backfill_memory(conn, probe: Probe, hours: float = MEMORY_BACKFILL_HOURS, interval: float | None = None) -> int:
    """Plan and apply in one go (for callers that are not inside a write transaction)."""
    return apply_backfill(conn, plan_backfill(conn, probe, hours, interval))


def reconcile_submitting(config: dict[str, Any], attempts: list[dict[str, Any]], find_job: Callable[[str], tuple[str | None, bool]]) -> list[tuple[dict[str, Any], str, dict[str, Any]]]:
    """Settle attempts left in ``submitting`` (the controller died around ``sbatch``).

    A young attempt may still be inside its ``sbatch`` call and is left alone. An older one is
    looked up by its job name (``simmgr_<plan>_<array>``): found means the job exists and the
    attempt becomes ``submitted`` with that job id; a reliable "not found" means ``sbatch`` never
    queued it, so it becomes ``submission_failed`` (retried automatically, see :mod:`simmgr.retry`).
    When Slurm cannot be asked the attempt stays as it is.
    """
    grace = float(((config.get("slurm") or {}).get("submit_grace_minutes", SUBMIT_GRACE_MINUTES)))
    out, cache = [], {}
    for attempt in attempts:
        age = _age_minutes(attempt.get("created_at"))
        if age is None or age < grace:
            continue
        name = f"simmgr_{attempt['plan_id']}_{attempt['array_id']}"
        if name not in cache:
            cache[name] = find_job(name)
        job, reliable = cache[name]
        if job:
            out.append((attempt, st.SUBMITTED, {"slurm_job_id": job, "exit_reason": f"submission reconciled: found Slurm job {job} by name"}))
        elif reliable:
            out.append((attempt, st.SUBMISSION_FAILED, {"exit_reason": "recorded as submitting but no Slurm job exists (the controller stopped around sbatch)"}))
    return out


def recheck_recorded_parents(nodes_dir: Path, conn) -> list[tuple[str, str]]:
    """Recorded artifacts of parents that no longer verify: ``(node_id, reason)``.

    Only parents with a child that is not succeeded matter (a finished subtree needs nothing).
    The check is the one a task makes when it starts (marker plus file sizes), so a parent the
    registry believes in but a child would find broken is caught here, not by an endless loop of
    ``blocked_by_parent`` attempts.
    """
    parents = [r["id"] for r in rows(
        conn,
        """SELECT DISTINCT p.id AS id FROM nodes p JOIN edges e ON e.parent = p.id JOIN nodes c ON c.id = e.child
           WHERE p.artifact_path IS NOT NULL AND c.status != 'succeeded' ORDER BY p.id""",
    )]
    bad = []
    for node_id in parents:
        check = check_artifact(nodes_dir, node_id, "size")
        if not check:
            bad.append((node_id, check.reason))
    return bad


@dataclass
class _Gathered:
    """What one look at the evidence concluded; nothing in it has been written."""

    updates: list[tuple[dict[str, Any], str, dict[str, Any]]]
    bad_parents: list[tuple[str, str]]
    complete: list[str]


def _gather(config: dict[str, Any], plan: str | None, probe: Probe, find_job: Callable[[str], tuple[str | None, bool]],
            interval: float, opener: Callable[[Any], Any]) -> _Gathered:
    """Read the registry (through ``opener``), the logs and Slurm, and decide every update.

    Shared by :func:`collect` and :func:`dry_run_collect`, so both reach the same conclusions
    from the same evidence. Every Slurm call happens here, before any write transaction.
    """
    nodes_dir = configured_path(config, "nodes_dir")
    clauses = [f"status IN ({','.join('?' for _ in st.ACTIVE)})"]
    params: list[Any] = sorted(st.ACTIVE)
    if plan:
        clauses.append("plan_id = ?")
        params.append(plan)
    with opener(registry_path(config)) as conn:
        active = rows(conn, "SELECT * FROM attempts WHERE " + " AND ".join(clauses) + " ORDER BY attempt_id", params)
        bad_parents = recheck_recorded_parents(nodes_dir, conn)
        unknown = [r["id"] for r in rows(conn, "SELECT id FROM nodes WHERE artifact_path IS NULL ORDER BY id")]
        sizes = group_sizes(conn)
    log_cache: dict[str, dict[str, Any]] = {}
    submitting = [a for a in active if a["status"] == st.SUBMITTING and not a.get("slurm_job_id")]
    updates = reconcile_submitting(config, submitting, find_job)
    updates += [(a, *classify_attempt(a, nodes_dir, log_cache, probe, config=config, group_sizes=sizes, interval=interval))
                for a in active if a["status"] != st.SUBMITTING or a.get("slurm_job_id")]
    # unknown artifacts, plus the ones just rebuilt (a forced rebuild replaces the recorded summary)
    rebuilt = [a["node_id"] for a, status, _ in updates if status == st.SUCCEEDED]
    complete = [n for n in dict.fromkeys(unknown + rebuilt) if is_complete(nodes_dir, n, "size")]
    return _Gathered(updates, bad_parents, complete)


def _apply_updates(conn, gathered: _Gathered, nodes_dir: Path) -> dict[str, int]:
    """Write the updates of :func:`_gather` (inside the caller's transaction); status counts of the attempts."""
    counts: dict[str, int] = {}
    now = utc_now()
    for attempt, status, fields in gathered.updates:
        counts[status] = counts.get(status, 0) + 1
        conn.execute(
            """
            UPDATE attempts SET status = ?, started_at = COALESCE(?, started_at), ended_at = COALESCE(?, ended_at),
              elapsed_seconds = COALESCE(?, elapsed_seconds), exit_code = COALESCE(?, exit_code),
              exit_reason = COALESCE(?, exit_reason), max_rss_gb = COALESCE(?, max_rss_gb),
              max_rss_source = COALESCE(?, max_rss_source), slurm_job_id = COALESCE(?, slurm_job_id), updated_at = ?
            WHERE attempt_id = ?
            """,
            (status, fields.get("started_at"), fields.get("ended_at"), fields.get("elapsed_seconds"),
             fields.get("exit_code"), fields.get("exit_reason"), fields.get("max_rss_gb"),
             fields.get("max_rss_source"), fields.get("slurm_job_id"), now, attempt["attempt_id"]),
        )
    for node_id, reason in gathered.bad_parents:
        record_artifact(conn, node_id, None, None)
        conn.execute(
            "UPDATE attempts SET status = ?, exit_reason = ?, updated_at = ? WHERE node_id = ? AND status = ?",
            (st.FAILED_VALIDATION, f"recorded artifact failed re-check: {reason}", now, node_id, st.SUCCEEDED),
        )
    for node_id in gathered.complete:
        record_artifact(conn, node_id, str(artifact_dir(nodes_dir, node_id)), read_marker(nodes_dir, node_id).get("summary"))
    touched = [a["node_id"] for a, _, _ in gathered.updates] + gathered.complete + [n for n, _ in gathered.bad_parents]
    refresh_statuses(conn, list(dict.fromkeys(touched)))
    update_metadata(conn)
    return counts


def collect(
    config: dict[str, Any],
    plan: str | None = None,
    probe: Probe | None = None,
    find_job: Callable[[str], tuple[str | None, bool]] | None = None,
    interval: float | None = None,
) -> dict[str, int]:
    """Update active attempts (of one plan, or all), record complete artifacts; return status counts.

    Also completes memory figures that sacct lagged on, and rewrites ``resource_assessment.tsv``
    of every plan whose attempts changed (and of ``plan``). Every Slurm call happens before the
    write transaction. Attempts stuck in ``submitting`` are reconciled (:func:`reconcile_submitting`),
    and recorded parents whose artifacts no longer verify are un-recorded and their successful
    attempts marked ``failed_validation`` (:func:`recheck_recorded_parents`), so children stop
    being planned against them.

    :func:`dry_run_collect` reaches the same conclusions without writing anything.
    """
    probe = probe or SacctCache()
    find_job = find_job or find_job_by_name
    interval = accounting_interval() if interval is None else interval
    nodes_dir = configured_path(config, "nodes_dir")
    gathered = _gather(config, plan, probe, find_job, interval, connect)
    with connect(registry_path(config)) as conn, transaction(conn):
        counts = _apply_updates(conn, gathered, nodes_dir)
    with connect(registry_path(config)) as conn:
        planned_backfill = plan_backfill(conn, probe, interval=interval)  # the sacct calls happen here, outside any write transaction
    with connect(registry_path(config)) as conn, transaction(conn):
        filled = apply_backfill(conn, planned_backfill)
    released = sum(
        release_if_owned_by(claim_path(nodes_dir, a["node_id"]), a.get("slurm_job_id"), a.get("slurm_array_task_id"))
        for a, _, fields in gathered.updates if fields.get("slurm_ended")
    )
    _add_extra_counts(counts, released, gathered, filled)
    for plan_id in sorted({plan} - {None} | {a["plan_id"] for a, _, _ in gathered.updates if a.get("plan_id")}):
        write_resource_assessment(config, plan_id)
    return counts


@dataclass(frozen=True)
class CollectDryRun:
    """What :func:`collect` would change in the registry, from the same evidence, with nothing written.

    ``attempts`` maps an attempt id to ``{column: (before, after)}`` for each column that would
    change, and ``nodes`` does the same for node rows (``status``, ``attempt_count``,
    ``best_attempt_id``, ``artifact_path``, ``summary_json``). ``updated_at`` columns are left
    out: they only record when. Node statuses include the effect on descendants (a failed parent
    blocks its children), exactly as a real collect refreshes them.

    ``claims_to_release`` lists the nodes whose ``claim/`` directory collect would remove,
    ``plans_to_assess`` the plans whose ``resource_assessment.tsv`` it would rewrite, and
    ``counts`` is what :func:`collect` would return.
    """

    attempts: dict[str, dict[str, tuple[Any, Any]]] = field(default_factory=dict)
    nodes: dict[str, dict[str, tuple[Any, Any]]] = field(default_factory=dict)
    claims_to_release: list[str] = field(default_factory=list)
    plans_to_assess: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)

    def attempt_status(self, attempt_id: str) -> str | None:
        """The status ``attempt_id`` would have afterwards, or ``None`` when it would not change."""
        change = self.attempts.get(attempt_id, {}).get("status")
        return change[1] if change else None

    def node_status(self, node_id: str) -> str | None:
        """The status ``node_id`` would have afterwards, or ``None`` when it would not change."""
        change = self.nodes.get(node_id, {}).get("status")
        return change[1] if change else None


_COMPARED_ATTEMPT_COLUMNS_EXCLUDED = ("updated_at",)
_COMPARED_NODE_COLUMNS_EXCLUDED = ("updated_at",)


def dry_run_collect(
    config: dict[str, Any],
    plan: str | None = None,
    probe: Probe | None = None,
    find_job: Callable[[str], tuple[str | None, bool]] | None = None,
    interval: float | None = None,
) -> CollectDryRun:
    """What :func:`collect` would do now, without doing it (the arguments are those of ``collect``).

    The registry is opened read-only. The conclusions come from the code ``collect`` runs: the
    evidence is gathered by the same function, and the updates are applied by the same function to
    an in-memory copy of the registry, which is then compared with the original. The dashboard
    uses this to show states that are true but not yet collected, so it cannot disagree with the
    registry about what the evidence means. Slurm is asked through ``probe`` and ``find_job``
    (read-only queries; pass the dashboard's cached ones); no file is written, no claim removed,
    no directory created.
    """
    probe = probe or SacctCache()
    find_job = find_job or find_job_by_name
    interval = accounting_interval() if interval is None else interval
    nodes_dir = configured_path(config, "nodes_dir")
    gathered = _gather(config, plan, probe, find_job, interval, connect_readonly)
    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    try:
        with contextlib.closing(connect_readonly(registry_path(config))) as source:
            source.backup(mem)
        mem.execute("PRAGMA foreign_keys = ON")
        mem.execute("CREATE TEMP TABLE attempts_before AS SELECT * FROM attempts")
        mem.execute("CREATE TEMP TABLE nodes_before AS SELECT * FROM nodes")
        mem.execute("BEGIN")
        counts = _apply_updates(mem, gathered, nodes_dir)
        planned_backfill = plan_backfill(mem, probe, interval=interval)
        filled = apply_backfill(mem, planned_backfill)
        mem.commit()
        released = [a["node_id"] for a, _, fields in gathered.updates
                    if fields.get("slurm_ended") and is_owned_by(claim_path(nodes_dir, a["node_id"]), a.get("slurm_job_id"), a.get("slurm_array_task_id"))]
        _add_extra_counts(counts, len(released), gathered, filled)
        attempts = _changed(mem, "attempts", "attempt_id", _COMPARED_ATTEMPT_COLUMNS_EXCLUDED)
        nodes = _changed(mem, "nodes", "id", _COMPARED_NODE_COLUMNS_EXCLUDED)
    finally:
        mem.close()
    plans = sorted({plan} - {None} | {a["plan_id"] for a, _, _ in gathered.updates if a.get("plan_id")})
    return CollectDryRun(attempts, nodes, released, plans, counts)


def _changed(conn, table: str, key: str, excluded: tuple[str, ...]) -> dict[str, dict[str, tuple[Any, Any]]]:
    """Rows of ``table`` that differ from their ``<table>_before`` copy: ``{key: {column: (before, after)}}``."""
    columns = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})") if r["name"] not in excluded and r["name"] != key]
    differs = " OR ".join(f"a.{c} IS NOT b.{c}" for c in columns)
    select = ", ".join([f"a.{key} AS k"] + [f"a.{c} AS a_{c}, b.{c} AS b_{c}" for c in columns])
    out: dict[str, dict[str, tuple[Any, Any]]] = {}
    for r in conn.execute(f"SELECT {select} FROM {table} a JOIN {table}_before b ON a.{key} = b.{key} WHERE {differs}"):
        out[r["k"]] = {c: (r[f"b_{c}"], r[f"a_{c}"]) for c in columns if r[f"a_{c}"] != r[f"b_{c}"]}
    return out


def _add_extra_counts(counts: dict[str, int], released: int, gathered: _Gathered, filled: int) -> None:
    if released:
        counts["claims_released"] = released  # claims left behind by tasks Slurm ended (timeout, OOM, node failure, ...)
    if gathered.bad_parents:
        counts["artifacts_unrecorded"] = len(gathered.bad_parents)  # recorded artifacts that no longer verify; the nodes are failed_validation
    if gathered.complete:
        counts["artifacts_recorded"] = len(gathered.complete)  # includes artifacts of attempts that just succeeded
    if filled:
        counts["memory_backfilled"] = filled


ASSESSMENT_COLUMNS = [
    "node_id", "kind", "attempt_id", "status", "resource_model_id", "predicted_time_minutes",
    "observed_time_minutes", "time_prediction_ratio", "allocated_time_minutes", "time_vs_allocation",
    "predicted_ram_gb", "observed_max_rss_gb", "max_rss_source", "ram_prediction_ratio", "allocated_ram_gb",
    "ram_vs_allocation", "resource_limit_status", "verdict", "row_type", "group_id", "group_size",
]
TIGHT, LOOSE = 0.9, 0.25  # use above TIGHT of the allocation: tight; below LOOSE on every known axis: over-allocated


def write_resource_assessment(config: dict[str, Any], plan_id: str) -> Path | None:
    """Compare predictions with what happened: ``resource_assessment.tsv`` of a plan.

    A Slurm task runs one *group* of nodes and the allocation (time, memory) is the group's, so
    allocations are judged only where they apply. A node alone in its task has one ``node`` row,
    judged against its allocation. A group of several nodes has one ``group`` row (``node_id`` is
    the group id, ``kind`` is ``group``): the group's allocation against the sum of its members'
    elapsed times and the largest member peak, and a ``node`` row per member that carries the
    member's own figures and predictions but no allocation; its verdict is ``oom``/``timeout``
    for those failures and ``in_group`` otherwise (the group row is the verdict that counts).

    ``verdict`` is ``oom``/``timeout`` for those failures, else ``ram_tight``/``time_tight``
    when an observed figure is above 90% of its allocation, ``over_allocated`` when every known
    figure is below 25%, ``unknown`` when nothing was observed, and ``ok``. Memory comes from the
    worker's own measurement of the node, else from sacct when the task was long enough to be
    sampled (a lone node's figure, or a group's peak, which is an upper bound for each member).
    """
    plan_dir = configured_path(config, "plans_dir") / plan_id
    predictions_path = plan_dir / "resource_predictions.tsv"
    if not predictions_path.exists():
        return None
    predictions = {r["node_id"]: r for r in read_tsv(predictions_path)}
    with connect(registry_path(config)) as conn:
        attempts = rows(
            conn,
            "SELECT a.*, n.kind AS kind FROM attempts a JOIN nodes n ON n.id = a.node_id WHERE a.plan_id = ? ORDER BY a.node_id, a.attempt",
            (plan_id,),
        )
    members: dict[str, list[dict[str, Any]]] = {}
    for attempt in attempts:
        if attempt["group_id"]:
            members.setdefault(attempt["group_id"], []).append(attempt)
    out = []
    for attempt in attempts:
        group = members.get(attempt["group_id"] or "", [])
        out.append(_assessment_row(attempt, predictions.get(attempt["node_id"], {}), grouped=len(group) > 1,
                                   group_id=attempt["group_id"] or "", group_size=len(group)))
    for group_id, group in sorted(members.items()):
        if len(group) > 1:
            out.append(_group_row(group_id, group, predictions))
    write_tsv(plan_dir / "resource_assessment.tsv", out, ASSESSMENT_COLUMNS)
    return plan_dir / "resource_assessment.tsv"


def _assessment_row(attempt: Mapping[str, Any], prediction: Mapping[str, Any], *, grouped: bool, group_id: str, group_size: int) -> dict[str, Any]:
    minutes = attempt["elapsed_seconds"] / 60.0 if attempt["elapsed_seconds"] is not None else None
    rss = attempt["max_rss_gb"]
    time_use = None if grouped else _ratio(minutes, attempt["allocated_time_minutes"])
    ram_use = None if grouped else _ratio(rss, attempt["allocated_ram_gb"])
    verdict = _verdict(attempt["status"], time_use, ram_use)
    if grouped and verdict == "unknown":
        verdict = "in_group"
    return {
        "node_id": attempt["node_id"], "kind": attempt["kind"], "attempt_id": attempt["attempt_id"], "status": attempt["status"],
        "resource_model_id": prediction.get("resource_model_id", ""),
        "predicted_time_minutes": prediction.get("predicted_time_minutes", ""),
        "observed_time_minutes": _fmt(minutes),
        "time_prediction_ratio": _fmt(_ratio(minutes, _float(prediction.get("predicted_time_minutes")))),
        "allocated_time_minutes": "" if grouped else attempt["allocated_time_minutes"], "time_vs_allocation": _fmt(time_use),
        "predicted_ram_gb": prediction.get("predicted_ram_gb", ""),
        "observed_max_rss_gb": _fmt(rss), "max_rss_source": attempt["max_rss_source"] or "",
        "ram_prediction_ratio": _fmt(_ratio(rss, _float(prediction.get("predicted_ram_gb")))),
        "allocated_ram_gb": "" if grouped else attempt["allocated_ram_gb"], "ram_vs_allocation": _fmt(ram_use),
        "resource_limit_status": prediction.get("resource_limit_status", ""),
        "verdict": verdict, "row_type": "node", "group_id": group_id, "group_size": group_size,
    }


def _group_status(statuses: list[str]) -> str:
    for wanted in (st.FAILED_OOM, st.FAILED_TIMEOUT):
        if wanted in statuses:
            return wanted
    for status in statuses:
        if status in st.ACTIVE:
            return status
    for status in statuses:
        if status not in (st.SUCCEEDED, st.NOT_STARTED):
            return status
    return st.NOT_STARTED if st.NOT_STARTED in statuses else st.SUCCEEDED


def _group_row(group_id: str, group: list[dict[str, Any]], predictions: Mapping[str, Mapping[str, str]]) -> dict[str, Any]:
    """The assessment of one multi-node group against the group's allocation."""
    preds = [predictions.get(a["node_id"], {}) for a in group]
    elapsed = [a["elapsed_seconds"] for a in group if a["elapsed_seconds"] is not None]
    minutes = sum(elapsed) / 60.0 if elapsed else None
    held = [a for a in group if a["max_rss_gb"] is not None]
    peak = max(held, key=lambda a: a["max_rss_gb"]) if held else None
    rss = peak["max_rss_gb"] if peak else None
    alloc_time = max((a["allocated_time_minutes"] for a in group if a["allocated_time_minutes"] is not None), default=None)
    alloc_ram = max((a["allocated_ram_gb"] for a in group if a["allocated_ram_gb"] is not None), default=None)
    status = _group_status([a["status"] for a in group])
    time_use, ram_use = _ratio(minutes, alloc_time), _ratio(rss, alloc_ram)
    predicted_time = [_float(p.get("predicted_time_minutes")) for p in preds]
    predicted_ram = [_float(p.get("predicted_ram_gb")) for p in preds]
    pred_t = sum(predicted_time) if all(v is not None for v in predicted_time) else None
    pred_r = max((v for v in predicted_ram if v is not None), default=None)
    return {
        "node_id": group_id, "kind": "group", "attempt_id": "", "status": status,
        "resource_model_id": next((p.get("resource_model_id", "") for p in preds if p.get("resource_model_id")), ""),
        "predicted_time_minutes": _fmt(pred_t), "observed_time_minutes": _fmt(minutes),
        "time_prediction_ratio": _fmt(_ratio(minutes, pred_t)), "allocated_time_minutes": "" if alloc_time is None else alloc_time,
        "time_vs_allocation": _fmt(time_use), "predicted_ram_gb": _fmt(pred_r), "observed_max_rss_gb": _fmt(rss),
        "max_rss_source": (peak["max_rss_source"] or "") if peak else "", "ram_prediction_ratio": _fmt(_ratio(rss, pred_r)),
        "allocated_ram_gb": "" if alloc_ram is None else alloc_ram, "ram_vs_allocation": _fmt(ram_use),
        "resource_limit_status": next((p.get("resource_limit_status", "") for p in preds if p.get("resource_limit_status")), ""),
        "verdict": _verdict(status, time_use, ram_use), "row_type": "group", "group_id": group_id, "group_size": len(group),
    }


def _verdict(status: str, time_use: float | None, ram_use: float | None) -> str:
    if status == st.FAILED_OOM:
        return "oom"
    if status == st.FAILED_TIMEOUT:
        return "timeout"
    if ram_use is not None and ram_use > TIGHT:
        return "ram_tight"
    if time_use is not None and time_use > TIGHT:
        return "time_tight"
    known = [u for u in (time_use, ram_use) if u is not None]
    if not known:
        return "unknown"
    return "over_allocated" if all(u < LOOSE for u in known) else "ok"


def _float(value: Any) -> float | None:
    return None if value in (None, "") else float(value)


def _ratio(observed: float | None, base: Any) -> float | None:
    if observed is None or base in (None, "", 0):
        return None
    return observed / float(base)


def _fmt(value: float | None) -> str:
    return "" if value is None else f"{value:.4f}"
