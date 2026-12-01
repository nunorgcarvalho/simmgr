from __future__ import annotations

import argparse
import sys

from .export_registry import export_registry
from .init_project import init_project
from .query_runs import query_runs, should_print_status_summary, status_summary_text
from .node_commands import run_node_command, run_node_group_command
from .claims import DEFAULT_STALE_AFTER
from .resources import learn_resources, learn_resources_by_kind
from .run_local import format_summary, run_local
from .suggest_pilot import suggest_pilot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="simmgr")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init")
    init.add_argument("--project-root")
    init.add_argument("--global-config")
    init.add_argument("--force", action="store_true")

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
    pilot.add_argument("--kind")

    learn = sub.add_parser("learn-resources")
    _project_args(learn)
    learn.add_argument("--kind", help="train on attempts of this node kind only (default: one model per kind)")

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

    export = sub.add_parser("export-registry")
    _project_args(export)
    export.add_argument("--output-dir")
    export.add_argument("--tables", nargs="*")

    from .dash import cli as dash_cli

    dashboard = sub.add_parser("dashboard", help="the dashboard: serve it, export it, snapshot a project, add a project",
                               description=dash_cli.__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    dash_cli.add_arguments(dashboard)

    # The dashboard before schema 3's redesign, kept until the new one is accepted (design S4).
    old_dashboard = sub.add_parser("dashboard-old", help="the previous dashboard (to be removed)")
    _project_args(old_dashboard)
    old_dashboard.add_argument("--host", default="127.0.0.1")
    old_dashboard.add_argument("--port", type=int, default=8000)
    old_dashboard.add_argument("--launch-browser", action="store_true")

    from . import scheduler_cli, sheet_cli

    sheet_cli.add_parser(sub)
    scheduler_cli.add_parsers(sub)

    # --- results and housekeeping (select, export-results, diff-sheet, gc) ---
    from . import results_cli

    results_cli.add_parsers(sub)

    args = parser.parse_args(argv)
    if args.command == "expand-sheet":
        return sheet_cli.run(args)
    if args.command in results_cli.COMMANDS:
        return results_cli.run(args)
    if args.command in scheduler_cli.COMMANDS:
        return scheduler_cli.run(args)
    if args.command == "init":
        root = init_project(args.project_root, args.global_config, args.force)
        print(root)
    elif args.command == "query":
        data = query_runs(args.project_config, args.where, args.status, args.output, args.global_config)
        if should_print_status_summary(args.status):
            print(status_summary_text(data, "query results"))
        _print_rows(data)
    elif args.command == "suggest-pilot":
        print(suggest_pilot(args.project_config, args.n_runs, args.output, args.seed, args.global_config, kind=args.kind))
    elif args.command == "learn-resources":
        if args.kind:
            print(learn_resources(args.project_config, args.global_config, kind=args.kind))
        else:
            for kind, result in learn_resources_by_kind(args.project_config, args.global_config).items():
                print(f"{kind}\t{result}")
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
    elif args.command == "export-registry":
        print(export_registry(args.project_config, args.output_dir, args.tables, args.global_config))
    elif args.command == "dashboard":
        return dash_cli.run(args)
    elif args.command == "dashboard-old":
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
