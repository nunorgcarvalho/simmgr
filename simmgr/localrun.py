"""``simmgr run --local``: the same graph, artifacts and registry, in a local process pool.

The local runner plans like ``plan --chain`` (every wave at once, see :mod:`simmgr.frontier`)
but does not wait for Slurm: a node whose parent is in flight on Slurm is left ``waiting``. It
then dispatches work as soon as it is ready instead of wave by wave:

* the unit of dispatch is a *batch*, run by the group runner in one worker process with a
  cache of loaded parents. A ``one_per_job`` kind is a batch of one; ready siblings of other
  kinds (same tool, same main parent) are split into ``min(jobs, n)`` batches of nearly equal
  size (at most ``batch_size`` each), so a shared parent is loaded once per batch while all
  workers stay busy;
* when a node ends without an artifact (failed, blocked or claimed), its descendants in the run
  are not dispatched; everything else continues.

The controller (this process) is the only registry writer: it records one attempt per
dispatched node (status ``running``, no Slurm job, ``plan_id`` of the run) and finalizes it from
the node's outcome. Attempts still running when the run stops are recorded ``failed_unknown``.
With ``jobs == 1`` batches run in this process, without a pool.
"""

from __future__ import annotations

import concurrent.futures as cf
import math
import multiprocessing as mp
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from . import status as st
from .collect import outcome_status
from .config import configured_path, registry_path, state_path
from .frontier import UNAVAILABLE, Selection, compute_frontier, load_graph, select
from .grouprun import run_group
from .ids import attempt_id as make_attempt_id
from .registry import connect, record_artifact, refresh_statuses, row, transaction, update_metadata
from .artifacts import is_complete, read_marker
from .nodestore import artifact_dir
from .retry import RetryRules, decider
from .scheduler import SELECTED_COLUMNS, SKIPPED_COLUMNS, group_log_path, tool_handles
from .state import next_number
from .time_utils import utc_now
from .tool import resolve_tool
from .tsv import write_tsv
from .atomic_io import atomic_write_json

BATCH_COLUMNS = ["batch_id", "node_id", "kind", "attempt_id", "outcome", "status", "reason"]


@dataclass
class LocalResult:
    plan_id: str | None
    outcomes: dict[str, dict[str, Any]] = field(default_factory=dict)  # node id -> outcome dict
    not_run: dict[str, str] = field(default_factory=dict)  # node id -> why it was not dispatched
    batches: int = 0
    skipped: dict[str, str] = field(default_factory=dict)  # closure nodes the frontier could not plan

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for item in self.outcomes.values():
            out[item["outcome"]] = out.get(item["outcome"], 0) + 1
        if self.not_run:
            out["not_run"] = len(self.not_run)
        return out

    @property
    def ok(self) -> bool:
        return not self.not_run and all(o["outcome"] in ("built", "skipped") for o in self.outcomes.values())


def _run_batch(nodes_dir: str, tool_ref: str, node_ids: list[str], forced: list[str], cache_size: int,
               group_log: str, context: dict[str, dict[str, Any]], group_fields: dict[str, Any], stale_after: float) -> list[dict[str, Any]]:
    result = run_group(nodes_dir, node_ids, resolve_tool(tool_ref), cache_size=cache_size, force=set(forced),
                       group_log=group_log, context=context, group_fields=group_fields, stale_after=stale_after)
    return [o.as_dict() for o in result.outcomes]


def make_batches(ready: Sequence[str], info: dict[str, tuple[str, str, bool]], jobs: int, batch_size: int | None = None) -> list[tuple[str, list[str]]]:
    """``[(tool, node_ids)]`` for nodes ready now; ``info[n] = (tool, main_parent, one_per_job)``."""
    batches: list[tuple[str, list[str]]] = []
    families: dict[tuple[str, str], list[str]] = {}
    for node in sorted(ready):
        tool, parent, single = info[node]
        if single:
            batches.append((tool, [node]))
        else:
            families.setdefault((tool, parent), []).append(node)
    for (tool, _parent), members in sorted(families.items()):
        count = min(max(jobs, 1), len(members))
        if batch_size:
            count = max(count, math.ceil(len(members) / batch_size))
        size = math.ceil(len(members) / count)
        for start in range(0, len(members), size):
            batches.append((tool, members[start : start + size]))
    return batches


def run_local(
    config: dict[str, Any],
    selection: Selection = Selection(),
    *,
    jobs: int = 1,
    force: Sequence[str] = (),
    force_descendants: bool = False,
    retry_failed: bool = False,
    batch_size: int | None = None,
) -> LocalResult:
    nodes_dir = configured_path(config, "nodes_dir")
    sched = config.get("scheduler", {})
    cache_size, stale_after = int(sched.get("cache_size", 2)), float(sched.get("stale_after", 900))
    with connect(registry_path(config)) as conn:
        graph = load_graph(conn)
        targets = select(conn, graph, selection)
        retry = decider(conn, graph, RetryRules.from_config(config, retry_failed))
    frontier = compute_frontier(graph, targets, nodes_dir, chain=True, depend_on_in_flight=False, force=force,
                                force_descendants=force_descendants, retry_failed=retry_failed, retry=retry, stale_after=stale_after)
    planned = frontier.planned
    skipped = {n: frontier.reason.get(n, "") for n in frontier.ids(UNAVAILABLE)}
    if not planned:
        return LocalResult(None, skipped=skipped)

    handles = tool_handles(graph.nodes[n].tool for n in planned)
    info = {n: (graph.nodes[n].tool, graph.nodes[n].main_parent, handles[graph.nodes[n].tool].kind(graph.nodes[n].kind).packing == "one_per_job")
            for n in planned}
    in_run = set(planned)
    parents = {n: [p for p in graph.nodes[n].parents if p in in_run] for n in planned}
    children: dict[str, list[str]] = {}
    for n, ps in parents.items():
        for p in ps:
            children.setdefault(p, []).append(n)

    plan_id = f"plan_{next_number(state_path(config), 'last_plan_number'):03d}"
    plan_dir = configured_path(config, "plans_dir") / plan_id
    plan_dir.mkdir(parents=True, exist_ok=False)
    write_tsv(plan_dir / "selected_nodes.tsv", [
        {"node_id": n, "kind": graph.nodes[n].kind, "tool": graph.nodes[n].tool, "wave": frontier.wave_of[n],
         "main_parent": graph.nodes[n].main_parent, "parents": ",".join(graph.nodes[n].parents), "force": int(n in frontier.forced)}
        for n in planned
    ], SELECTED_COLUMNS)
    write_tsv(plan_dir / "skipped_nodes.tsv", [{"node_id": n, "kind": graph.nodes[n].kind, "reason": r} for n, r in skipped.items()],
              SKIPPED_COLUMNS)
    with connect(registry_path(config)) as conn, transaction(conn):
        conn.execute(
            "INSERT INTO plans(plan_id, plan_path, created_at, submitted_at, status, selection_summary, notes) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (plan_id, str(plan_dir), utc_now(), utc_now(), st.PLAN_RUN_LOCALLY, selection.describe(), f"local, jobs={jobs}"),
        )

    result = LocalResult(plan_id, skipped=skipped)
    batch_rows: list[dict[str, Any]] = []
    pending = set(planned)
    done_ok: set[str] = set()
    running_attempts: dict[str, str] = {}
    executor = cf.ProcessPoolExecutor(max_workers=jobs, mp_context=mp.get_context("spawn")) if jobs > 1 else None
    futures: dict[cf.Future, tuple[str, list[str]]] = {}

    def doom(node: str, why: str) -> None:
        for child in children.get(node, ()):
            if child in pending:
                pending.discard(child)
                result.not_run[child] = f"parent {node} {why}"
                doom(child, "was not run")

    def finish(batch_id: str, outcomes: list[dict[str, Any]]) -> None:
        aids = {o["node_id"]: running_attempts.pop(o["node_id"]) for o in outcomes}
        with connect(registry_path(config)) as conn, transaction(conn):
            for outcome in outcomes:
                node = outcome["node_id"]
                status = outcome_status(outcome)
                conn.execute(
                    "UPDATE attempts SET status = ?, ended_at = ?, elapsed_seconds = ?, exit_reason = ?, updated_at = ? WHERE attempt_id = ?",
                    (status, utc_now(), outcome.get("elapsed_seconds"), outcome.get("reason") or outcome["outcome"], utc_now(),
                     aids[node]),
                )
                if status == st.SUCCEEDED:
                    record_artifact(conn, node, str(artifact_dir(nodes_dir, node)), read_marker(nodes_dir, node).get("summary"))
            refresh_statuses(conn, [o["node_id"] for o in outcomes])
            update_metadata(conn)
        for outcome in outcomes:
            node = outcome["node_id"]
            result.outcomes[node] = outcome
            batch_rows.append({"batch_id": batch_id, "node_id": node, "kind": outcome.get("kind"), "attempt_id": aids[node],
                               "outcome": outcome["outcome"], "status": outcome.get("status"), "reason": outcome.get("reason")})
            if outcome["outcome"] in ("built", "skipped"):
                done_ok.add(node)
            else:
                doom(node, f"ended {outcome['outcome']}")

    def dispatch(tool: str, members: list[str]) -> None:
        result.batches += 1
        batch_id = f"batch_{result.batches:05d}"
        context = {}
        with connect(registry_path(config)) as conn, transaction(conn):
            for node in members:
                latest = row(conn, "SELECT MAX(attempt) AS latest FROM attempts WHERE node_id = ?", (node,))
                number = int(latest["latest"] or 0) + 1
                aid = make_attempt_id(node, number)
                now = utc_now()
                conn.execute(
                    """INSERT INTO attempts(attempt_id, node_id, attempt, status, plan_id, group_id, attempt_log_path,
                       created_at, submitted_at, started_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (aid, node, number, st.RUNNING, plan_id, batch_id, str(group_log_path(config, plan_id, batch_id)), now, now, now, now),
                )
                running_attempts[node] = aid
                context[node] = {"attempt_id": aid, "plan_id": plan_id, "group_id": batch_id}
            refresh_statuses(conn, members)
        args = (str(nodes_dir), tool, members, [n for n in members if n in frontier.forced], cache_size,
                str(group_log_path(config, plan_id, batch_id)), context, {"plan_id": plan_id, "group_id": batch_id, "local": True},
                stale_after)
        if executor is None:
            finish(batch_id, _run_batch(*args))
        else:
            futures[executor.submit(_run_batch, *args)] = (batch_id, members)

    try:
        while pending or futures:
            ready = [n for n in pending if all(p in done_ok for p in parents[n])]
            for n in ready:
                pending.discard(n)
            for tool, members in make_batches(ready, info, jobs, batch_size):
                dispatch(tool, members)
            if executor is None:
                if not ready and pending:  # nothing can progress (cannot happen with a consistent frontier)
                    for n in sorted(pending):
                        result.not_run[n] = "unreachable"
                    pending.clear()
                continue
            if not futures:
                continue
            finished, _ = cf.wait(futures, return_when=cf.FIRST_COMPLETED)
            for future in finished:
                batch_id, members = futures.pop(future)
                try:
                    outcomes = future.result()
                except Exception as exc:  # the worker process itself died
                    outcomes = [{"node_id": n, "outcome": "failed", "status": st.FAILED_UNKNOWN, "reason": f"worker died: {exc!r}"}
                                for n in members]
                finish(batch_id, outcomes)
    finally:
        if executor is not None:
            executor.shutdown(cancel_futures=True)
        if running_attempts:
            with connect(registry_path(config)) as conn, transaction(conn):
                for node, aid in running_attempts.items():
                    status = st.SUCCEEDED if is_complete(nodes_dir, node, "marker") else st.FAILED_UNKNOWN
                    conn.execute("UPDATE attempts SET status = ?, exit_reason = ?, updated_at = ? WHERE attempt_id = ?",
                                 (status, "local run interrupted", utc_now(), aid))
                refresh_statuses(conn, list(running_attempts))
        write_tsv(plan_dir / "local_batches.tsv", batch_rows, BATCH_COLUMNS)
        atomic_write_json(plan_dir / "plan.json", {
            "plan_id": plan_id, "local": True, "jobs": jobs, "selection": selection.describe(),
            "waves": [len(w) for w in frontier.waves], "batches": result.batches, "counts": result.counts(),
            "not_run": result.not_run,
        })
    return result
