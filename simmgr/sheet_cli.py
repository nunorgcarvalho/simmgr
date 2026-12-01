"""The ``expand-sheet`` subcommand: expand a sheet, show what it makes, and (unless a dry run) register it."""

from __future__ import annotations

import argparse
import json

from .config import configured_path, load_project_config, registry_path
from .registry import connect
from .sheet import SheetError, expand_sheet, load_sheet
from .sheet_store import register_expansion


def add_parser(sub: "argparse._SubParsersAction") -> None:
    p = sub.add_parser("expand-sheet", help="expand a sheet into studies and shared nodes")
    p.add_argument("--project-config")
    p.add_argument("--global-config")
    p.add_argument("--sheet", required=True, help="the sheet file (YAML or JSON)")
    p.add_argument("--profile", help="a profile of the sheet to apply")
    p.add_argument("--dry-run", action="store_true", help="expand and report; write nothing")
    p.add_argument("--list", action="store_true", help="also list every study")


def run(args: argparse.Namespace) -> int:
    try:
        sheet = load_sheet(args.sheet)
        expansion = expand_sheet(sheet, profile=args.profile)
    except SheetError as exc:
        print(f"error: {exc}")
        return 2
    print(json.dumps(expansion.summary(), indent=2, sort_keys=True))
    if args.list:
        for s in expansion.studies:
            print(f"{s.study_id}\t{s.collection_path}\t{json.dumps(dict(s.axis_values), sort_keys=True)}\t{json.dumps(dict(s.replicates), sort_keys=True)}\t{len(set(s.nodes.values()))} nodes")
    if args.dry_run:
        return 0
    config = load_project_config(args.project_config, args.global_config)
    paths = config["paths"]
    sheets_dir = configured_path(config, "sheets_dir") if "sheets_dir" in paths else configured_path(config, "registry_dir").parent / "sheets"
    with connect(registry_path(config)) as conn:
        out = register_expansion(conn, configured_path(config, "nodes_dir"), sheets_dir, sheet, expansion, source_path=str(args.sheet))
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0
