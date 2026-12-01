"""Subcommands of the scheduler: ``plan``, ``submit``, ``collect``, ``run`` and ``run-plan-task``.

``simmgr plan``     select nodes, write a plan directory (nothing is submitted)
``simmgr submit``   submit a plan's arrays, chained with ``afterany``
``simmgr collect``  update active attempts from group logs, markers and Slurm; record artifacts
``simmgr run``      plan and submit once; ``--until-done`` loops collect, plan, submit;
                    ``--local --jobs N`` runs the graph in a local process pool instead
``simmgr run-plan-task``  what one Slurm array task runs (``$SLURM_ARRAY_TASK_ID`` as ``--index``)
"""

from __future__ import annotations

import argparse
import json
import sys

from .collect import collect
from .config import load_project_config
from .frontier import Selection
from .localrun import run_local
from .controller_lock import ControllerBusy, controller_lock
from .scheduler import StalePlan, make_plan, run_plan_task, run_until_done, sigterm_as_exit, submit_plan

COMMANDS = ("plan", "submit", "collect", "run", "run-plan-task")


def _project(p: argparse.ArgumentParser) -> None:
    p.add_argument("--project-config")
    p.add_argument("--global-config")


def _selection(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("selection (ancestors of the selected nodes are always included)")
    g.add_argument("--node", action="append", default=[], help="a node id (repeatable)")
    g.add_argument("--nodes-file", help="file with one node id per line")
    g.add_argument("--kind", action="append", default=[], help="only nodes of this kind (repeatable)")
    g.add_argument("--sheet", help="only nodes of studies of this sheet id")
    g.add_argument("--set", dest="set_path", help="only nodes of studies at or below this collection path")
    g.add_argument("--descendants-of", action="append", default=[], help="only this node and its descendants (repeatable)")
    p.add_argument("--force", action="append", default=[], metavar="NODE",
                   help="rebuild this node even if complete (repeatable); its descendants are kept")
    p.add_argument("--force-descendants", action="store_true", help="also rebuild every descendant of the --force nodes")
    p.add_argument("--retry-failed", action="store_true", help="schedule nodes whose latest attempt failed again")


def _planning(p: argparse.ArgumentParser) -> None:
    p.add_argument("--chain", action="store_true", help="plan every wave now, each array afterany its parents' arrays")
    p.add_argument("--retry-policy", choices=["oom", "timeout", "auto"],
                   help="retry nodes that failed that way with more of the resource (auto: both)")
    p.add_argument("--resource-model", help="'latest' (default: per kind), 'none', or a model file")
    p.add_argument("--one-node-per-group", action="store_true", help="no group packing (every node its own array task)")
    p.add_argument("--max-nodes-per-group", type=int)
    p.add_argument("--rebuild-other-versions", action="store_true",
                   help="also rebuild done nodes whose artifact was built by another version of their tool "
                        "(plan always lists them)")


def add_parsers(sub: "argparse._SubParsersAction") -> None:
    plan = sub.add_parser("plan", help="plan the ready frontier (and with --chain every wave) into groups and arrays")
    _project(plan)
    _selection(plan)
    _planning(plan)

    submit = sub.add_parser("submit", help="submit a plan's arrays to Slurm")
    _project(submit)
    submit.add_argument("--plan", default="latest")
    submit.add_argument("--dry-run", action="store_true", help="print the sbatch commands only")

    coll = sub.add_parser("collect", help="update active attempts and record complete artifacts")
    _project(coll)
    coll.add_argument("--plan")

    run = sub.add_parser("run", help="plan and submit (or --local: run here); --until-done loops")
    _project(run)
    _selection(run)
    _planning(run)
    run.add_argument("--local", action="store_true", help="run in a local process pool, not on Slurm")
    run.add_argument("--jobs", type=int, default=1, help="local worker processes")
    run.add_argument("--batch-size", type=int, help="local: at most this many nodes per batch")
    run.add_argument("--until-done", action="store_true", help="Slurm: loop collect, plan, submit until nothing is left")
    run.add_argument("--poll-seconds", type=float, default=60.0)

    task = sub.add_parser("run-plan-task", help="(compute node) run one array task of a submitted plan")
    _project(task)
    task.add_argument("--plan", required=True)
    task.add_argument("--array", required=True)
    task.add_argument("--index", type=int, required=True)


def _make_selection(args: argparse.Namespace) -> Selection:
    ids = list(args.node)
    if args.nodes_file:
        lines = [line.strip().split("\t")[0] for line in open(args.nodes_file, encoding="utf-8") if line.strip()]
        ids += [x for x in lines if x != "node_id"]  # a pilot set (TSV with a node_id header) works too
    return Selection(tuple(ids), tuple(args.kind), args.sheet, args.set_path, tuple(args.descendants_of))


def _plan_options(args: argparse.Namespace) -> dict:
    return dict(retry_failed=args.retry_failed, retry_policy=args.retry_policy, resource_model=args.resource_model,
                one_node_per_group=args.one_node_per_group, max_nodes_per_group=args.max_nodes_per_group,
                force_descendants=args.force_descendants, rebuild_other_versions=args.rebuild_other_versions)


def _report_plan(result) -> None:
    counts = result.frontier.counts()
    if result.empty:
        out = {"plan": None, "nodes": counts, "message": "nothing to plan"}
        out.update(_versions_report(result))
        print(json.dumps(out, sort_keys=True))
        return
    report = {
        "plan": result.plan_id, "plan_dir": str(result.plan_dir), "nodes": counts,
        "waves": [len(w) for w in result.frontier.waves], "groups": len(result.groups),
        "arrays": [{"array": a.array_id, "wave": a.wave, "tasks": len(a.groups), "after": a.depends_on} for a in result.arrays],
    }
    if result.retries:  # which retried nodes get more resources, and by how much
        report["retries"] = {"count": len(result.retries), "reasons": dict(sorted(result.retries.items())[:20])}
    report.update(_versions_report(result))
    print(json.dumps(report, sort_keys=True))


def _versions_report(result) -> dict:
    """Done nodes built by another version of their tool: how many, which versions, a sample."""
    if not result.other_versions:
        return {}
    pairs = {}
    for old, new in result.other_versions.values():
        pairs[f"{old} -> {new}"] = pairs.get(f"{old} -> {new}", 0) + 1
    return {"other_version_nodes": {"count": len(result.other_versions), "versions": dict(sorted(pairs.items())),
                                    "sample": sorted(result.other_versions)[:5],
                                    "note": "done, but built by another tool version; --rebuild-other-versions rebuilds them"}}


def run(args: argparse.Namespace) -> int:
    config = load_project_config(args.project_config, args.global_config)
    if args.command == "run-plan-task":
        return run_plan_task(config, args.plan, args.array, args.index)  # a compute node: never the controller
    try:
        with controller_lock(config, f"simmgr {args.command}"), sigterm_as_exit():
            return _controller(args, config)
    except ControllerBusy as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3


def _controller(args: argparse.Namespace, config: dict) -> int:
    if args.command == "collect":
        print(json.dumps(collect(config, args.plan), sort_keys=True))
        return 0
    if args.command == "submit":
        try:
            result = submit_plan(config, args.plan, args.dry_run)
        except StalePlan as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(json.dumps({"plan": result.plan_id, "jobs": result.job_ids, "attempts": result.attempts,
                          "failed_array": result.failed_array, "error": result.error, "not_submitted": result.not_submitted},
                         sort_keys=True))
        return 0 if result.ok else 1
    selection = _make_selection(args)
    if args.command == "plan":
        _report_plan(make_plan(config, selection, chain=args.chain, force=args.force, **_plan_options(args)))
        return 0
    # run
    if args.local:
        result = run_local(config, selection, jobs=args.jobs, force=args.force, force_descendants=args.force_descendants,
                           retry_failed=args.retry_failed, batch_size=args.batch_size)
        print(json.dumps({"plan": result.plan_id, "counts": result.counts(), "batches": result.batches,
                          "not_run": result.not_run, "skipped": result.skipped}, sort_keys=True))
        return 0 if result.ok else 1
    if args.until_done:
        loop = run_until_done(config, selection, chain=args.chain, poll_seconds=args.poll_seconds, force=args.force,
                              **_plan_options(args))
        print(json.dumps({"rounds": loop.rounds, "plans": loop.plans, "finished": loop.finished, "nodes": loop.last_counts},
                         sort_keys=True))
        return 0 if loop.finished and not loop.last_counts.get("unavailable") else 1
    result = make_plan(config, selection, chain=args.chain, force=args.force, **_plan_options(args))
    _report_plan(result)
    if result.empty:
        return 0
    submitted = submit_plan(config, result.plan_id)
    print(json.dumps({"plan": submitted.plan_id, "jobs": submitted.job_ids, "failed_array": submitted.failed_array,
                      "error": submitted.error}, sort_keys=True))
    return 0 if submitted.ok else 1
