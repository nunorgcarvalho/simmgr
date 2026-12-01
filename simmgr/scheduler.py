"""Plan, submit, and run one array task (integration design, section 6.4).

``make_plan``  selects nodes, computes the frontier and its waves (:mod:`simmgr.frontier`),
               predicts resources per node (:mod:`simmgr.resources`), packs groups and arrays
               (:mod:`simmgr.packing`) and writes an inspectable plan directory. Read-only on
               the registry except for the ``plans`` row.
``submit_plan`` submits a plan's arrays in dependency order (``afterany``), creating attempt
               rows only after ``sbatch`` succeeded for their array.
``run_plan_task`` is what an array task runs on a compute node: it reads its group from the plan
               directory (never the registry) and runs it with the group runner.

The plan directory, ``plans/plan_NNN/``::

    plan.json                 summary: selection, flags, counts, waves, arrays
    selected_nodes.tsv        every planned node: kind, tool, wave, main parent, parents, force
    skipped_nodes.tsv         nodes of the closure that are not planned and not done, with why
    resource_predictions.tsv  one row per planned node
    groups.tsv                group membership and order; attempt_id is filled by submit
    arrays.tsv                array membership, task index, dependencies; job id after submit
    sbatch_commands.sh        the exact sbatch commands submit runs (sbatch.render_script)
    submission.tsv            written by submit: one row per array with its job id or error

``groups.tsv`` and ``arrays.tsv`` are the authoritative plan: submit and the array tasks read them.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

from . import status as st
from .artifacts import is_complete
from .atomic_io import atomic_write_json
from .config import configured_path, registry_path, state_path
from .frontier import PLANNED, UNAVAILABLE, Frontier, Graph, Selection, compute_frontier, ended_jobs, load_graph, select
from .grouprun import run_group
from .ids import attempt_id as make_attempt_id
from .node_commands import exit_code
from .packing import Array, Group, Item, link_arrays, pack_arrays, pack_groups, submission_order
from .registry import connect, refresh_statuses, row, transaction, update_metadata
from .retry import RetryRules, decider, non_run_holds
from .resources import latest_attempts, node_features, predict_nodes
from .sbatch import SbatchRejected, SubmissionError, render_script, run_sbatch, sbatch_argv
from .state import next_number
from .time_utils import utc_now
from .tool import ToolHandle, resolve_tool
from .tsv import read_tsv, write_tsv
from .versions import other_version_nodes

SELECTED_COLUMNS = ["node_id", "kind", "tool", "wave", "main_parent", "parents", "force", "external_jobs"]
SKIPPED_COLUMNS = ["node_id", "kind", "reason"]
PREDICTION_COLUMNS = [
    "node_id", "kind", "features_json", "predicted_time_minutes", "need_time_minutes", "predicted_ram_gb",
    "allocated_time_minutes", "allocated_ram_gb", "allocated_cpus", "resource_model_id", "prediction_reason",
    "resource_limit_status",
]
GROUP_COLUMNS = [
    "group_id", "wave", "tool", "node_id", "kind", "group_order", "force", "allocated_time_minutes",
    "allocated_ram_gb", "allocated_cpus", "predicted_run_time_minutes", "attempt_id",
]
ARRAY_COLUMNS = [
    "array_id", "wave", "allocated_time_minutes", "allocated_ram_gb", "allocated_cpus", "group_id",
    "array_task_index", "depends_on", "depends_on_jobs", "slurm_job_id",
]
SUBMISSION_COLUMNS = ["array_id", "wave", "tasks", "slurm_job_id", "dependency", "status", "error"]


@dataclass
class PlanResult:
    frontier: Frontier
    plan_id: str | None = None
    plan_dir: Path | None = None
    groups: list[Group] = field(default_factory=list)
    arrays: list[Array] = field(default_factory=list)
    retries: dict[str, str] = field(default_factory=dict)  # node id -> why its resources were raised ("retry after ...")
    other_versions: dict[str, tuple[str | None, str]] = field(default_factory=dict)  # done nodes built by another tool version

    @property
    def empty(self) -> bool:
        return self.plan_dir is None


def tool_handles(references: Iterable[str]) -> dict[str, ToolHandle]:
    return {ref: resolve_tool(ref) for ref in dict.fromkeys(references)}


def _versioned_handles(graph: Graph, node_ids: Iterable[str]) -> dict[str, ToolHandle]:
    """Handles of the tools of ``node_ids`` that resolve; a tool that cannot be imported has no version to compare."""
    out = {}
    for ref in dict.fromkeys(graph.nodes[n].tool for n in node_ids):
        try:
            out[ref] = resolve_tool(ref)
        except Exception:  # noqa: BLE001 - a plan of other tools must not depend on this one
            pass
    return out


def make_plan(
    config: dict[str, Any],
    selection: Selection = Selection(),
    *,
    chain: bool = False,
    force: Sequence[str] = (),
    force_descendants: bool = False,
    retry_failed: bool = False,
    retry_policy: str | None = None,
    respect_attempt_cap: bool = False,
    resource_model: str | None = None,
    one_node_per_group: bool = False,
    max_nodes_per_group: int | None = None,
    rebuild_other_versions: bool = False,
) -> PlanResult:
    """Plan the selected nodes; returns an empty result (no directory) when nothing is plannable.

    Done nodes of the closure that another version of their tool built are listed in the result
    (:mod:`simmgr.versions`); ``rebuild_other_versions`` plans them as forced rebuilds.
    """
    nodes_dir = configured_path(config, "nodes_dir")
    with connect(registry_path(config)) as conn:
        graph = load_graph(conn)
        targets = select(conn, graph, selection)
        unknown_forced = [n for n in force if n not in graph.nodes]
        if unknown_forced:
            raise KeyError(f"not registered: {', '.join(unknown_forced)}")
        rules = RetryRules.from_config(config, retry_failed, retry_policy, respect_attempt_cap)
        closure_nodes = graph.ancestors_and_self(targets)
        other_versions = other_version_nodes(graph, closure_nodes, nodes_dir, _versioned_handles(graph, closure_nodes))
        if rebuild_other_versions:
            force = [*force, *(n for n in other_versions if n not in force)]
        frontier = compute_frontier(
            graph, targets, nodes_dir, chain=chain, force=force, force_descendants=force_descendants,
            retry_failed=retry_failed and not respect_attempt_cap, retry=decider(conn, graph, rules, configured_path(config, "plans_dir")), stale_after=float(config.get("scheduler", {}).get("stale_after", 900)),
            ended_jobs=ended_jobs(conn),
            held=non_run_holds(conn, rules.max_non_runs) if respect_attempt_cap else None,
        )
        planned = frontier.planned
        if not planned:
            return PlanResult(frontier, other_versions=other_versions)
        features = node_features(config, conn, planned)
        previous = latest_attempts(conn, planned, configured_path(config, "plans_dir"))
    predictions = predict_nodes(
        config, [{"node_id": n, **features[n]} for n in planned], resource_model, rules.escalation, previous
    )
    handles = tool_handles(graph.nodes[n].tool for n in planned)
    items = []
    for prediction in predictions:
        node = graph.nodes[prediction["node_id"]]
        info = handles[node.tool].kind(node.kind)
        items.append(
            Item(
                node_id=node.id, kind=node.kind, tool=node.tool, wave=frontier.wave_of[node.id],
                main_parent=node.main_parent, one_per_job=one_node_per_group or info.packing == "one_per_job",
                predicted_minutes=float(prediction["predicted_time_minutes"]),
                need_minutes=float(prediction["need_time_minutes"]),
                ram_gb=int(prediction["allocated_ram_gb"]), cpus=int(prediction["allocated_cpus"]),
                force=node.id in frontier.forced,
            )
        )
    resources = config["resources"]
    max_nodes = max_nodes_per_group or resources.get("max_nodes_per_group")
    groups = pack_groups(items, int(resources["max_job_time_minutes"]), int(resources["min_time_minutes"]),
                         int(max_nodes) if max_nodes else None)
    node_parents = {n: graph.nodes[n].parents for n in planned}
    arrays = pack_arrays(groups, int(config["slurm"].get("max_array_size", 1000)), node_parents, frontier.external_jobs)
    link_arrays(arrays, node_parents, frontier.external_jobs)
    arrays = submission_order(arrays)

    plan_id = f"plan_{next_number(state_path(config), 'last_plan_number'):03d}"
    plan_dir = configured_path(config, "plans_dir") / plan_id
    plan_dir.mkdir(parents=True, exist_ok=False)
    flags = {
        "chain": chain, "force": sorted(force), "force_descendants": force_descendants, "retry_failed": retry_failed,
        "retry_policy": retry_policy, "respect_attempt_cap": respect_attempt_cap, "resource_model": resource_model, "one_node_per_group": one_node_per_group,
        "max_nodes_per_group": max_nodes, "rebuild_other_versions": rebuild_other_versions,
        "other_version_nodes": len(other_versions),
    }
    _write_plan(config, plan_id, plan_dir, graph, frontier, predictions, groups, arrays, selection, flags)
    with connect(registry_path(config)) as conn, transaction(conn):
        conn.execute(
            "INSERT INTO plans(plan_id, plan_path, created_at, status, selection_summary, resource_model_id, notes) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (plan_id, str(plan_dir), utc_now(), st.PLAN_CREATED, selection.describe(),
             ",".join(sorted({p["resource_model_id"] for p in predictions})), json.dumps(flags, sort_keys=True)),
        )
    retries = {p["node_id"]: p["prediction_reason"] for p in predictions if p["prediction_reason"].startswith("retry after")}
    return PlanResult(frontier, plan_id, plan_dir, groups, arrays, retries, other_versions)


def _write_plan(
    config: dict[str, Any], plan_id: str, plan_dir: Path, graph: Graph, frontier: Frontier,
    predictions: list[dict[str, Any]], groups: list[Group], arrays: list[Array], selection: Selection, flags: dict[str, Any],
) -> None:
    planned = frontier.planned
    write_tsv(plan_dir / "selected_nodes.tsv", [
        {
            "node_id": n, "kind": graph.nodes[n].kind, "tool": graph.nodes[n].tool, "wave": frontier.wave_of[n],
            "main_parent": graph.nodes[n].main_parent, "parents": ",".join(graph.nodes[n].parents),
            "force": int(n in frontier.forced), "external_jobs": ",".join(frontier.external_jobs.get(n, ())),
        }
        for n in planned
    ], SELECTED_COLUMNS)
    write_tsv(plan_dir / "skipped_nodes.tsv", [
        {"node_id": n, "kind": graph.nodes[n].kind, "reason": frontier.reason.get(n, "")}
        for n in frontier.ids(UNAVAILABLE)
    ], SKIPPED_COLUMNS)
    write_tsv(plan_dir / "resource_predictions.tsv", predictions, PREDICTION_COLUMNS)
    _write_groups(plan_dir, groups, {p["node_id"]: p for p in predictions}, {})
    write_tsv(plan_dir / "arrays.tsv", [
        {
            "array_id": a.array_id, "wave": a.wave, "allocated_time_minutes": a.time_minutes,
            "allocated_ram_gb": a.ram_gb, "allocated_cpus": a.cpus, "group_id": g.group_id,
            "array_task_index": index, "depends_on": ",".join(a.depends_on),
            "depends_on_jobs": ",".join(a.depends_on_jobs), "slurm_job_id": "",
        }
        for a in arrays for index, g in enumerate(a.groups, start=1)
    ], ARRAY_COLUMNS)
    (plan_dir / "sbatch_commands.sh").write_text(render_script(config, plan_id, arrays), encoding="utf-8")
    atomic_write_json(plan_dir / "plan.json", {
        "plan_id": plan_id,
        "created_at": utc_now(),
        "selection": selection.describe(),
        "flags": flags,
        "counts": frontier.counts(),
        "waves": [len(w) for w in frontier.waves],
        "groups": len(groups),
        "arrays": [
            {"array_id": a.array_id, "wave": a.wave, "tasks": len(a.groups), "time_minutes": a.time_minutes,
             "ram_gb": a.ram_gb, "cpus": a.cpus, "depends_on": a.depends_on, "depends_on_jobs": a.depends_on_jobs}
            for a in arrays
        ],
    })


def _write_groups(plan_dir: Path, groups: Sequence[Group], predictions: dict[str, dict[str, Any]], attempt_ids: dict[str, str]) -> None:
    rows = []
    for group in groups:
        for order, item in enumerate(group.items, start=1):
            rows.append({
                "group_id": group.group_id, "wave": group.wave, "tool": group.tool, "node_id": item.node_id,
                "kind": item.kind, "group_order": order, "force": int(item.force),
                "allocated_time_minutes": group.time_minutes, "allocated_ram_gb": group.ram_gb,
                "allocated_cpus": group.cpus, "predicted_run_time_minutes": predictions[item.node_id]["predicted_time_minutes"],
                "attempt_id": attempt_ids.get(item.node_id, ""),
            })
    path = plan_dir / "groups.tsv"
    tmp = path.with_name(f".groups.tsv.tmp-{os.getpid()}")
    write_tsv(tmp, rows, GROUP_COLUMNS)
    os.replace(tmp, path)


# --- reading a plan back -------------------------------------------------------------


def resolve_plan_dir(config: dict[str, Any], plan: str | Path | None) -> Path:
    plans_dir = configured_path(config, "plans_dir")
    if plan in (None, "latest"):
        plans = sorted(p for p in plans_dir.glob("plan_*") if (p / "arrays.tsv").exists())
        if not plans:
            raise SystemExit("No plans found")
        return plans[-1]
    path = Path(plan)
    if not path.is_absolute() and (plans_dir / path).exists():
        return plans_dir / path
    path = path.expanduser().resolve()
    if not path.exists():
        raise SystemExit(f"No plan {plan}")
    return path


def read_plan(plan_dir: Path) -> tuple[list[Group], list[Array], dict[str, dict[str, str]]]:
    """Groups and arrays from the TSVs, and each node's groups.tsv row (with attempt ids if submitted)."""
    group_rows = read_tsv(plan_dir / "groups.tsv")
    by_group: dict[str, list[dict[str, str]]] = {}
    for r in group_rows:
        by_group.setdefault(r["group_id"], []).append(r)
    groups: dict[str, Group] = {}
    for gid, members in by_group.items():
        members.sort(key=lambda r: int(r["group_order"]))
        first = members[0]
        items = [
            Item(r["node_id"], r["kind"], r["tool"], int(r["wave"]), "", False, float(r["predicted_run_time_minutes"] or 0),
                 0.0, int(float(r["allocated_ram_gb"])), int(r["allocated_cpus"]), bool(int(r["force"] or 0)))
            for r in members
        ]
        groups[gid] = Group(gid, int(first["wave"]), first["tool"], items, int(first["allocated_time_minutes"]),
                            int(float(first["allocated_ram_gb"])), int(first["allocated_cpus"]))
    arrays: dict[str, Array] = {}
    for r in sorted(read_tsv(plan_dir / "arrays.tsv"), key=lambda r: (r["array_id"], int(r["array_task_index"]))):
        if r["array_id"] not in arrays:
            arrays[r["array_id"]] = Array(
                r["array_id"], int(r["wave"]), int(r["allocated_time_minutes"]), int(float(r["allocated_ram_gb"])),
                int(r["allocated_cpus"]), [], [d for d in r["depends_on"].split(",") if d],
                [j for j in r["depends_on_jobs"].split(",") if j],
            )
        arrays[r["array_id"]].groups.append(groups[r["group_id"]])
    return list(groups.values()), submission_order(list(arrays.values())), {r["node_id"]: r for r in group_rows}


# --- submission ----------------------------------------------------------------------


@dataclass
class SubmitResult:
    plan_id: str
    job_ids: dict[str, str]
    failed_array: str | None = None
    error: str | None = None
    not_submitted: list[str] = field(default_factory=list)
    attempts: int = 0

    @property
    def ok(self) -> bool:
        return self.failed_array is None


class StalePlan(RuntimeError):
    """The registry changed since the plan was made; make a new plan."""


def submit_plan(config: dict[str, Any], plan: str | Path | None = None, dry_run: bool = False) -> SubmitResult:
    """Submit a plan created by :func:`make_plan` (see the module docstring)."""
    plan_dir = resolve_plan_dir(config, plan)
    plan_id = plan_dir.name
    groups, arrays, _ = read_plan(plan_dir)
    nodes_dir = configured_path(config, "nodes_dir")
    forced = {i.node_id for g in groups for i in g.items if i.force}
    with connect(registry_path(config)) as conn:
        record = row(conn, "SELECT status FROM plans WHERE plan_id = ?", (plan_id,))
        if record is None:
            raise SystemExit(f"{plan_id} is not registered")
        if record["status"] != st.PLAN_CREATED:
            raise SystemExit(f"{plan_id} is {record['status']}; a plan is submitted once (make a new plan)")
        _check_fresh(conn, nodes_dir, [i.node_id for g in groups for i in g.items], forced)
        active_jobs = {
            r["slurm_job_id"]
            for r in conn.execute(
                f"SELECT DISTINCT slurm_job_id FROM attempts WHERE status IN ({','.join('?' for _ in st.ACTIVE)}) AND slurm_job_id IS NOT NULL",
                tuple(sorted(st.ACTIVE)),
            )
        }
        numbers = {}
        for group in groups:
            for item in group.items:
                latest = row(conn, "SELECT MAX(attempt) AS latest FROM attempts WHERE node_id = ?", (item.node_id,))
                numbers[item.node_id] = int(latest["latest"] or 0) + 1
    attempt_ids = {n: make_attempt_id(n, k) for n, k in numbers.items()}
    predictions = {r["node_id"]: r for r in read_tsv(plan_dir / "resource_predictions.tsv")}
    if not dry_run:
        _write_groups(plan_dir, groups, predictions, attempt_ids)  # before sbatch: a task may start at once

    result = SubmitResult(plan_id, {})
    submission: list[dict[str, Any]] = []
    for array in arrays:
        if result.failed_array:
            result.not_submitted.append(array.array_id)
            submission.append({"array_id": array.array_id, "wave": array.wave, "tasks": len(array.groups), "status": "not_submitted"})
            continue
        # a dependency on a job that is no longer active in the registry is dropped: Slurm may
        # have forgotten it, and the task checks its parents' markers anyway
        external = [j for j in array.depends_on_jobs if j in active_jobs]
        deps = [result.job_ids.get(a, f"<{a}>") for a in array.depends_on] + external
        argv = sbatch_argv(config, plan_id, array, deps)
        if dry_run:
            print(" ".join(argv))
            result.job_ids[array.array_id] = f"<{array.array_id}>"
            continue
        # the attempts exist (as 'submitting') before sbatch runs: if this process dies between
        # sbatch and the bookkeeping, the rows are there for collect to reconcile with Slurm by job
        # name, instead of a running job nobody recorded
        _record_attempts(config, plan_id, array, attempt_ids)
        try:
            job_id = run_sbatch(argv)
        except SubmissionError as exc:
            if isinstance(exc, SbatchRejected):
                _discard_attempts(config, plan_id, array, attempt_ids)  # nothing was queued
            # otherwise sbatch may have queued a job whose id we could not read: the 'submitting'
            # rows stay, and collect looks the job up by name
            result.failed_array, result.error = array.array_id, str(exc)
            submission.append({"array_id": array.array_id, "wave": array.wave, "tasks": len(array.groups),
                               "status": "failed", "error": str(exc), "dependency": ":".join(deps)})
            continue
        result.job_ids[array.array_id] = job_id
        result.attempts += _confirm_attempts(config, plan_id, array, job_id)
        submission.append({"array_id": array.array_id, "wave": array.wave, "tasks": len(array.groups),
                           "slurm_job_id": job_id, "dependency": ":".join(deps), "status": "submitted"})
    if dry_run:
        return result
    write_tsv(plan_dir / "submission.tsv", submission, SUBMISSION_COLUMNS)
    rows_ = read_tsv(plan_dir / "arrays.tsv")
    for r in rows_:
        r["slurm_job_id"] = result.job_ids.get(r["array_id"], "")
    write_tsv(plan_dir / "arrays.tsv", rows_, ARRAY_COLUMNS)
    status = st.PLAN_SUBMITTED if result.ok else st.PLAN_PARTIALLY_SUBMITTED
    with connect(registry_path(config)) as conn, transaction(conn):
        conn.execute("UPDATE plans SET status = ?, submitted_at = ? WHERE plan_id = ?", (status, utc_now(), plan_id))
        update_metadata(conn)
    return result


def _check_fresh(conn: sqlite3.Connection, nodes_dir: Path, node_ids: Sequence[str], forced: set[str]) -> None:
    problems = []
    for node_id in node_ids:
        node = row(conn, "SELECT status, artifact_path FROM nodes WHERE id = ?", (node_id,))
        if node is None:
            problems.append(f"{node_id} is not registered")
        elif node["status"] in st.ACTIVE:
            problems.append(f"{node_id} has an active attempt")
        elif node_id not in forced and (node["status"] == st.SUCCEEDED or is_complete(nodes_dir, node_id, "marker")):
            problems.append(f"{node_id} is already complete")
    if problems:
        raise StalePlan("the plan is stale (" + "; ".join(problems[:5]) + (" ..." if len(problems) > 5 else "") + "); make a new plan")


def _record_attempts(config: dict[str, Any], plan_id: str, array: Array, attempt_ids: dict[str, str]) -> int:
    """Insert the array's attempts as ``submitting`` (before ``sbatch`` runs)."""
    now = utc_now()
    count = 0
    with connect(registry_path(config)) as conn, transaction(conn):
        for index, group in enumerate(array.groups, start=1):
            log = group_log_path(config, plan_id, group.group_id)
            for item in group.items:
                aid = attempt_ids[item.node_id]
                conn.execute(
                    """
                    INSERT INTO attempts(attempt_id, node_id, attempt, status, plan_id, group_id, array_id, slurm_job_id,
                      slurm_array_task_id, allocated_time_minutes, allocated_ram_gb, allocated_cpus, attempt_log_path,
                      created_at, submitted_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, NULL, ?)
                    """,
                    (aid, item.node_id, int(aid.rsplit("_a", 1)[1]), st.SUBMITTING, plan_id, group.group_id, array.array_id,
                     str(index), group.time_minutes, float(group.ram_gb), group.cpus, str(log), now, now),
                )
                count += 1
        refresh_statuses(conn, [i.node_id for g in array.groups for i in g.items])
        update_metadata(conn)
    return count


def _confirm_attempts(config: dict[str, Any], plan_id: str, array: Array, job_id: str) -> int:
    """``sbatch`` returned ``job_id``: the array's ``submitting`` attempts become ``submitted``."""
    now = utc_now()
    with connect(registry_path(config)) as conn, transaction(conn):
        cur = conn.execute(
            "UPDATE attempts SET status = ?, slurm_job_id = ?, submitted_at = ?, updated_at = ? "
            "WHERE plan_id = ? AND array_id = ? AND status = ?",
            (st.SUBMITTED, job_id, now, now, plan_id, array.array_id, st.SUBMITTING),
        )
        refresh_statuses(conn, [i.node_id for g in array.groups for i in g.items])
        update_metadata(conn)
    return cur.rowcount


def _discard_attempts(config: dict[str, Any], plan_id: str, array: Array, attempt_ids: dict[str, str]) -> None:
    """``sbatch`` refused the array: forget its ``submitting`` attempts, as if never made."""
    nodes = [i.node_id for g in array.groups for i in g.items]
    with connect(registry_path(config)) as conn, transaction(conn):
        conn.execute(
            f"DELETE FROM attempts WHERE plan_id = ? AND array_id = ? AND status = ? AND attempt_id IN ({','.join('?' for _ in nodes)})",
            (plan_id, array.array_id, st.SUBMITTING, *[attempt_ids[n] for n in nodes]),
        )
        refresh_statuses(conn, nodes)
        update_metadata(conn)


def group_log_path(config: dict[str, Any], plan_id: str, group_id: str) -> Path:
    return configured_path(config, "logs_dir") / "groups" / f"{plan_id}_{group_id}.jsonl"


# --- the compute-node side -------------------------------------------------------------


@contextlib.contextmanager
def sigterm_as_exit():
    """Turn SIGTERM into ``SystemExit(143)`` while the block runs.

    Slurm sends SIGTERM at the time limit, on preemption and on ``scancel``, then SIGKILL
    ``KillWait`` seconds later (60 s here). Python's default for SIGTERM ends the process without
    running ``finally`` clauses, which left the node's claim, its work directory and the group log
    as they were; raising ``SystemExit`` instead lets the runner release the claim, remove the
    work directory and log the node as terminated. SIGKILL (and the kernel's OOM kill) cannot be
    caught, and for those the stale-claim rules and ``collect`` still apply.
    """
    def handler(signum, frame):
        raise SystemExit(128 + signum)

    try:
        previous = signal.signal(signal.SIGTERM, handler)
    except ValueError:  # not the main thread: nothing to install
        yield
        return
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def run_plan_task(config: dict[str, Any], plan: str, array_id: str, index: int) -> int:
    """Run the group at ``index`` of ``array_id``: reads only the plan directory and node files."""
    plan_dir = resolve_plan_dir(config, plan)
    rows_ = [r for r in read_tsv(plan_dir / "arrays.tsv") if r["array_id"] == array_id and int(r["array_task_index"]) == int(index)]
    if not rows_:
        raise SystemExit(f"{plan_dir.name}: no task {index} in {array_id}")
    group_id = rows_[0]["group_id"]
    members = sorted((r for r in read_tsv(plan_dir / "groups.tsv") if r["group_id"] == group_id), key=lambda r: int(r["group_order"]))
    tool = resolve_tool(members[0]["tool"])
    context = {
        r["node_id"]: {"attempt_id": r["attempt_id"] or None, "plan_id": plan_dir.name, "group_id": group_id, "array_id": array_id}
        for r in members
    }
    group_fields = {
        "plan_id": plan_dir.name, "group_id": group_id, "array_id": array_id, "array_task_index": int(index),
        "slurm_array_job_id": os.environ.get("SLURM_ARRAY_JOB_ID"), "slurm_job_id": os.environ.get("SLURM_JOB_ID"),
    }
    with sigterm_as_exit():
        result = run_group(
            configured_path(config, "nodes_dir"), [r["node_id"] for r in members], tool,
            cache_size=int(config.get("scheduler", {}).get("cache_size", 2)),
            force={r["node_id"] for r in members if int(r["force"] or 0)},
            stale_after=float(config.get("scheduler", {}).get("stale_after", 900)),
            group_log=group_log_path(config, plan_dir.name, group_id), context=context, group_fields=group_fields,
        )
    for outcome in result.outcomes:
        print(json.dumps(outcome.as_dict(), sort_keys=True))
    return exit_code(result.outcomes)


# --- the controller loop ---------------------------------------------------------------


@dataclass
class LoopResult:
    rounds: int
    plans: list[str]
    finished: bool
    last_counts: dict[str, int]


def run_until_done(
    config: dict[str, Any],
    selection: Selection = Selection(),
    *,
    chain: bool = False,
    poll_seconds: float = 60.0,
    max_rounds: int = 10_000,
    probe: Any = None,
    sleep: Any = None,
    force: Sequence[str] = (),
    **plan_options: Any,
) -> LoopResult:
    """``collect``, ``plan``, ``submit`` until nothing is plannable and nothing is active.

    ``force`` applies to the first plan only. A round that submits nothing sleeps ``poll_seconds``.
    """
    import time

    from .collect import collect

    sleep = sleep or time.sleep
    plans: list[str] = []
    counts: dict[str, int] = {}
    for number in range(1, max_rounds + 1):
        collect(config, probe=probe)
        result = make_plan(config, selection, chain=chain, force=force if number == 1 else (),
                           **{**plan_options, "respect_attempt_cap": True})
        if not result.empty:
            submitted = submit_plan(config, result.plan_id)
            plans.append(result.plan_id)
            if not submitted.ok:
                raise SystemExit(f"{result.plan_id}: sbatch failed for {submitted.failed_array}: {submitted.error}")
        with connect(registry_path(config)) as conn:
            active = row(conn, f"SELECT COUNT(*) AS n FROM attempts WHERE status IN ({','.join('?' for _ in st.ACTIVE)})",
                         tuple(sorted(st.ACTIVE)))["n"]
        counts = result.frontier.counts()
        if result.empty and not active:
            return LoopResult(number, plans, True, counts)
        if result.empty or active:
            sleep(poll_seconds)
    return LoopResult(max_rounds, plans, False, counts)
