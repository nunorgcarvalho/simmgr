from __future__ import annotations

import argparse
import sys

from .build_manifest import build_manifest
from .collect_status import collect_status
from .export_registry import export_registry
from .ingest_manifest import ingest_manifest
from .init_project import init_project
from .plan_jobs import plan_jobs
from .query_runs import query_runs, should_print_status_summary, status_summary_text
from .node_commands import run_node_command, run_node_group_command
from .claims import DEFAULT_STALE_AFTER
from .resources import learn_resources
from .run_group import run_group
from .run_local import format_summary, run_local
from .run_one import run_one
from .submit_jobs import submit_jobs
from .suggest_pilot import suggest_pilot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="simmgr")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init")
    init.add_argument("--project-root")
    init.add_argument("--global-config")
    init.add_argument("--force", action="store_true")

    build = sub.add_parser("build-manifest")
    _project_args(build)

    ingest = sub.add_parser("ingest-manifest")
    _project_args(ingest)
    ingest.add_argument("--manifest", default="latest")

    query = sub.add_parser("query")
    _project_args(query)
    query.add_argument("--where")
    query.add_argument("--status")
    query.add_argument("--output")

    pilot = sub.add_parser("suggest-pilot")
    _project_args(pilot)
    pilot.add_argument("--n-runs", type=int, default=10)
    pilot.add_argument("--output")
    pilot.add_argument("--seed", type=int)

    learn = sub.add_parser("learn-resources")
    _project_args(learn)

    plan = sub.add_parser("plan-jobs")
    _project_args(plan)
    plan.add_argument("--where")
    plan.add_argument("--status")
    plan.add_argument("--pilot-set")
    plan.add_argument("--resource-model", default=None)
    plan.add_argument("--retry-policy", choices=["oom", "timeout"])
    plan.add_argument("--generous-resources", action="store_true")
    plan.add_argument("--one-run-per-group", action="store_true")

    submit = sub.add_parser("submit-jobs")
    _project_args(submit)
    submit.add_argument("--plan", default="latest")
    submit.add_argument("--dry-run", action="store_true")

    group = sub.add_parser("run-group")
    group.add_argument("--project-config", required=True)
    group.add_argument("--global-config")
    group.add_argument("--plan-id", required=True)
    group.add_argument("--group-id")
    group.add_argument("--array-id")
    group.add_argument("--array-task-index", type=int)

    one = sub.add_parser("run-one")
    one.add_argument("--project-config", required=True)
    one.add_argument("--global-config")
    one.add_argument("--attempt-id", required=True)

    node = sub.add_parser("run-node", help="build one node's artifact (skips a complete node, refuses a claimed one)")
    _project_args(node)
    node.add_argument("--node", required=True)
    _node_run_args(node)

    ngroup = sub.add_parser("run-node-group", help="build several nodes in one process with a cache of loaded parents")
    _project_args(ngroup)
    ngroup.add_argument("--node", action="append", default=[], help="repeatable")
    ngroup.add_argument("--nodes-file", help="file with one node id per line")
    ngroup.add_argument("--cache-size", type=int, default=2)
    ngroup.add_argument("--group-log")
    _node_run_args(ngroup)

    local = sub.add_parser("run-local")
    _project_args(local)
    local.add_argument("--spec", required=True)
    local.add_argument("--force", action="store_true", help="regenerate populations even if already saved")
    local.add_argument("--dry-run", action="store_true", help="plan populations + trait runs without executing")

    collect = sub.add_parser("collect-status")
    _project_args(collect)
    collect.add_argument("--plan")
    collect.add_argument("--attempt")

    export = sub.add_parser("export-registry")
    _project_args(export)
    export.add_argument("--output-dir")
    export.add_argument("--tables", nargs="*")

    dashboard = sub.add_parser("dashboard")
    _project_args(dashboard)
    dashboard.add_argument("--host", default="127.0.0.1")
    dashboard.add_argument("--port", type=int, default=8000)
    dashboard.add_argument("--launch-browser", action="store_true")

    from . import sheet_cli

    sheet_cli.add_parser(sub)

    # --- results and housekeeping (select, export-results, diff-sheet, gc) ---
    from . import results_cli

    results_cli.add_parsers(sub)

    args = parser.parse_args(argv)
    if args.command == "expand-sheet":
        return sheet_cli.run(args)
    if args.command in results_cli.COMMANDS:
        return results_cli.run(args)
    if args.command == "init":
        root = init_project(args.project_root, args.global_config, args.force)
        print(root)
    elif args.command == "build-manifest":
        print(build_manifest(args.project_config, args.global_config))
    elif args.command == "ingest-manifest":
        print(ingest_manifest(args.project_config, args.manifest, args.global_config))
    elif args.command == "query":
        data = query_runs(args.project_config, args.where, args.status, args.output, args.global_config)
        if should_print_status_summary(args.status):
            print(status_summary_text(data, "query results"))
        _print_rows(data)
    elif args.command == "suggest-pilot":
        print(suggest_pilot(args.project_config, args.n_runs, args.output, args.seed, args.global_config))
    elif args.command == "learn-resources":
        print(learn_resources(args.project_config, args.global_config))
    elif args.command == "plan-jobs":
        print(
            plan_jobs(
                args.project_config,
                args.where,
                args.status,
                args.pilot_set,
                args.resource_model,
                args.retry_policy,
                args.generous_resources,
                args.one_run_per_group,
                args.global_config,
            )
        )
    elif args.command == "submit-jobs":
        out = submit_jobs(args.project_config, args.plan, args.dry_run, args.global_config)
        if out:
            print(out)
    elif args.command == "run-group":
        return run_group(args.project_config, args.plan_id, args.group_id, args.array_id, args.array_task_index, args.global_config)
    elif args.command == "run-one":
        return run_one(args.project_config, args.attempt_id, args.global_config)
    elif args.command == "run-node":
        return run_node_command(args.project_config, args.node, args.tool, args.force, args.stale_after, args.global_config)
    elif args.command == "run-node-group":
        ids = list(args.node)
        if args.nodes_file:
            ids += [line.strip() for line in open(args.nodes_file, encoding="utf-8") if line.strip()]
        if not ids:
            parser.error("run-node-group needs --node or --nodes-file")
        return run_node_group_command(args.project_config, ids, args.tool, args.force, args.stale_after, args.cache_size,
                                      args.group_log, args.global_config)
    elif args.command == "run-local":
        summary = run_local(args.project_config, args.spec, args.force, args.dry_run, args.global_config)
        print(format_summary(summary), end="")
    elif args.command == "collect-status":
        print(collect_status(args.project_config, args.plan, args.attempt, args.global_config))
    elif args.command == "export-registry":
        print(export_registry(args.project_config, args.output_dir, args.tables, args.global_config))
    elif args.command == "dashboard":
        from .dashboard import launch_dashboard

        launch_dashboard(args.project_config, args.global_config, args.host, args.port, args.launch_browser)
    return 0


def _node_run_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--tool", help="module:object; default: the tool recorded in the registry")
    parser.add_argument("--force", action="store_true", help="rebuild even if the artifact is complete")
    parser.add_argument("--stale-after", type=float, default=DEFAULT_STALE_AFTER, help="seconds without a heartbeat before a claim is stale")


def _project_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project-config")
    parser.add_argument("--global-config")


def _print_rows(rows: list[dict]) -> None:
    if not rows:
        print("No rows")
        return
    columns = list(rows[0].keys())
    print("\t".join(columns))
    for row in rows:
        print("\t".join(str(row.get(c, "")) for c in columns))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
