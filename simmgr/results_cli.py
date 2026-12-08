"""The ``select``, ``export-results``, ``diff-sheet`` and ``gc`` subcommands."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import configured_path, load_project_config, registry_path
from .housekeeping import HousekeepingError, apply_gc, diff_counts, diff_sheet, find_baseline, plan_gc
from .registry import connect, rows
from .results import ResultsError, export_results
from .selection import SelectionError, select
from .sheet import SheetError, expand_sheet, load_sheet

COMMANDS = ("select", "export-results", "diff-sheet", "gc")


def _project(p: argparse.ArgumentParser) -> None:
    p.add_argument("--project-config")
    p.add_argument("--global-config")


def add_parsers(sub: "argparse._SubParsersAction") -> None:
    p = sub.add_parser("select", help="list the nodes (or studies) a selection expression picks")
    _project(p)
    p.add_argument("--where", help="e.g. \"set=am_strength and kind=estimate and axis.population.founders.n>=2000\"; also label.<name>, plan, wave, verdict")
    p.add_argument("--sheet", help="restrict to one sheet (name or id prefix)")
    p.add_argument("--studies", action="store_true", help="list the studies instead of the nodes")

    p = sub.add_parser("export-results", help="write every measurement record with its study's collection path, axes, replicates and node ids")
    _project(p)
    p.add_argument("--sheet", help="restrict to one sheet (name or id prefix)")
    p.add_argument("--where", help="a selection expression (see `simmgr select --help`)")
    p.add_argument("--neff-only", action="store_true", help="write only the rows that carry the standard N_eff record (row[\"neff\"], simmgr.neff/1)")
    p.add_argument("-o", "--output", default="-", help="JSONL file to write (default: standard output)")

    p = sub.add_parser("diff-sheet", help="what registering an edited sheet adds, keeps and orphans")
    _project(p)
    p.add_argument("--sheet", required=True, help="the edited sheet file (YAML or JSON)")
    p.add_argument("--profile")
    p.add_argument("--against", help="registered sheet id (prefix) to compare with; default: the latest sheet registered from the same file")
    p.add_argument("--list", action="store_true", help="list ids instead of counts")

    p = sub.add_parser("gc", help="remove orphaned nodes and superseded sheets (a dry run unless --delete)")
    _project(p)
    p.add_argument("--delete", action="store_true", help="actually delete; without it nothing is changed")
    p.add_argument("--keep-sheet", action="append", default=[], help="a sheet id (prefix) that stays current; repeatable")
    p.add_argument("--list", action="store_true", help="list every orphan node")


def _dirs(config: dict) -> tuple[Path, Path]:
    paths = config["paths"]
    sheets = configured_path(config, "sheets_dir") if "sheets_dir" in paths else configured_path(config, "registry_dir").parent / "sheets"
    return configured_path(config, "nodes_dir"), sheets


def selection_context(config: dict, conn, expression: str | None) -> dict:
    """What ``label.``, ``plan``, ``wave`` and ``verdict`` terms need: the plans directory and the project's labels.

    Labels are read only when the expression mentions them. Problems with the labels files are
    warnings on standard error; the lines that are fine still count.
    """
    from .sidecars import find_project_entry, load_labels, registry_labels

    context: dict = {"plans_dir": configured_path(config, "plans_dir")}
    if expression and "label." in expression:
        rows_, problems = load_labels(find_project_entry(config["project_root"]).labels)
        for problem in problems:
            print(f"warning: {problem}", file=sys.stderr)
        context["labels"] = registry_labels(conn, rows_)
    return context


def run(args: argparse.Namespace) -> int:
    try:
        return _run(args)
    except (SelectionError, ResultsError, HousekeepingError, SheetError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _run(args: argparse.Namespace) -> int:
    config = load_project_config(args.project_config, args.global_config)
    nodes_dir, sheets_dir = _dirs(config)
    with connect(registry_path(config)) as conn:
        if args.command == "select":
            sel = select(conn, args.where, nodes_dir, args.sheet, **selection_context(config, conn, args.where))
            if args.studies:
                print("study_id\tsheet_id\tcollection_path")
                for r in rows(conn, "SELECT study_id, sheet_id, collection_path FROM studies ORDER BY collection_path, study_id"):
                    if r["study_id"] in set(sel.study_ids()):
                        print(f"{r['study_id']}\t{r['sheet_id']}\t{r['collection_path']}")
            else:
                print("node_id\tkind\tstatus")
                wanted = set(sel.node_ids())
                for r in rows(conn, "SELECT id, kind, status FROM nodes ORDER BY id"):
                    if r["id"] in wanted:
                        print(f"{r['id']}\t{r['kind']}\t{r['status']}")
            return 0
        if args.command == "export-results":
            counts = export_results(conn, nodes_dir, None if args.output == "-" else args.output, args.where, args.sheet,
                                     neff_only=args.neff_only, **selection_context(config, conn, args.where))
            print(json.dumps(counts, sort_keys=True), file=sys.stderr)
            return 0
        if args.command == "diff-sheet":
            expansion = expand_sheet(load_sheet(args.sheet), profile=args.profile)
            baseline = find_baseline(conn, str(args.sheet), args.against)
            diff = diff_sheet(conn, nodes_dir, expansion, baseline)
            print(json.dumps(diff if args.list else diff_counts(diff), indent=2, sort_keys=True))
            return 0
        plan = plan_gc(conn, nodes_dir, args.keep_sheet)
        report = {"dry_run": not args.delete, **plan.summary()}
        if args.list:
            report.update(superseded_sheet_ids=plan.superseded_sheets, orphans=plan.orphans,
                          protected=plan.protected, unregistered_dirs=plan.unregistered_dirs)
        if args.delete:
            report.update(apply_gc(conn, nodes_dir, sheets_dir, plan))
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
