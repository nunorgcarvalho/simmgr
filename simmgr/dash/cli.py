"""``simmgr dashboard``: serve the dashboard, write its static export or a snapshot, add a project.

::

    simmgr dashboard [serve]  [--projects-file F] [--project ROOT ...] [--project-config CFG]
                              [--port 8765] [--host 127.0.0.1] [--no-live]
    simmgr dashboard export   -o DIR      [same project options] [--no-live]
    simmgr dashboard snapshot -o FILE     --project ROOT [--depth 2] [--no-live]
    simmgr dashboard add ROOT [--id ID] [--config CFG] [--card FILE] [--labels FILE ...]
                              [--panels FILE ...] [--projects-file F]

Projects come from ``--project`` roots and ``--project-config`` files (each with its entry in the
projects file, if it has one, for its sidecars) or, with neither, from the projects file (default
``~/.config/simmgr/dashboard.yaml``). The server binds to 127.0.0.1 and prints its address with
the access token; ``SIMMGR_DASH_TOKEN`` in the environment fixes the token (it is never taken on
the command line, where other users of the node could read it). Nothing here writes to a project:
``add`` writes only the projects file, and ``export`` and ``snapshot`` refuse a destination inside
a project.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Any

ACTIONS = ("serve", "export", "snapshot", "add")
DEFAULT_PORT = 8765
TOKEN_ENV = "SIMMGR_DASH_TOKEN"


def add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("action", nargs="?", choices=ACTIONS, default="serve",
                   help="serve (the default), export, snapshot, or add")
    p.add_argument("root", nargs="?", help="add: the project root to list")
    p.add_argument("--projects-file", help="default ~/.config/simmgr/dashboard.yaml")
    p.add_argument("--project", action="append", default=[], metavar="ROOT",
                   help="show only this project root (repeatable); its projects-file entry is used if it has one")
    p.add_argument("--project-config", action="append", default=[], metavar="CFG",
                   help="show only the project of this config (repeatable)")
    p.add_argument("--global-config", help=argparse.SUPPRESS)
    p.add_argument("--no-live", action="store_true", help="registry only: no live overlay, no Slurm queries")
    p.add_argument("--host", default="127.0.0.1", help="serve: the address to bind (default 127.0.0.1)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"serve: the port (default {DEFAULT_PORT})")
    p.add_argument("-o", "--output", help="export: the directory; snapshot: the file")
    p.add_argument("--depth", type=int, default=2, help="snapshot: tree depth (default 2)")
    p.add_argument("--id", help="add: the project's id (default: the root's directory name)")
    p.add_argument("--config", help="add: the project config (default <root>/project_config.yaml)")
    p.add_argument("--card", help="add: the project card")
    p.add_argument("--labels", action="append", help="add: a labels file (repeatable)")
    p.add_argument("--panels", action="append", help="add: a panel file (repeatable)")


def _entries_from_configs(configs: list[str], projects_file: str | None):
    from .. import sidecars as sc
    from ..config import load_project_config

    out = []
    for cfg in configs:
        root = load_project_config(cfg)["project_root"]
        entry = sc.find_project_entry(root, projects_file)
        out.append(sc.ProjectEntry(id=entry.id, root=entry.root, config=str(Path(cfg).expanduser().resolve()),
                                   card=entry.card, labels=entry.labels, panels=entry.panels))
    return out


def open_projects(args: argparse.Namespace, slurm):
    from .. import sidecars as sc
    from .projects import Projects

    if args.project or args.project_config:
        entries = [sc.find_project_entry(r, args.projects_file) for r in args.project]
        entries += _entries_from_configs(args.project_config, args.projects_file)
        seen: dict[str, Any] = {}
        for e in entries:
            seen.setdefault(e.id, e)
        return Projects(seen.values(), slurm, live=not args.no_live)
    return Projects.from_file(args.projects_file, slurm, live=not args.no_live)


def run(args: argparse.Namespace) -> int:
    if args.action == "add":
        return _add(args)
    from .slurmwatch import SlurmWatch

    slurm = None if args.no_live else SlurmWatch()
    projects = open_projects(args, slurm)
    for problem in projects.problems:
        print(f"projects file: {problem.path}" + (f":{problem.line}" if problem.line else "") + f": {problem.message}",
              file=sys.stderr)
    if args.action == "serve":
        if not projects.by_id:
            print("No projects to show: list one with `simmgr dashboard add ROOT`, or pass --project ROOT.",
                  file=sys.stderr)
        from .server import serve

        serve(projects, args.host, args.port, os.environ.get(TOKEN_ENV) or None)
        return 0
    if not args.output:
        print(f"simmgr dashboard {args.action}: -o/--output is required", file=sys.stderr)
        return 2
    if args.action == "export":
        from .export import write_export

        if not projects.by_id:
            print("No projects to export.", file=sys.stderr)
            return 2
        out, report = write_export(projects, args.output, slurm)
        for pid, c in report.items():
            what = ", ".join(f"{v} {k}" for k, v in c.items()) if c else "not readable, listed only"
            print(f"{pid}: {what}", file=sys.stderr)
        print(out / "index.html")
        return 0
    from .snapshot import write_snapshot

    if len(projects.by_id) != 1:
        print("simmgr dashboard snapshot needs exactly one project (--project ROOT)", file=sys.stderr)
        return 2
    print(write_snapshot(next(iter(projects)), args.output, slurm, args.depth, projects))
    return 0


def _add(args: argparse.Namespace) -> int:
    from .. import sidecars as sc

    if not args.root:
        print("simmgr dashboard add needs the project root: simmgr dashboard add ROOT", file=sys.stderr)
        return 2
    try:
        path, entry = add_project(args.root, args.projects_file, id=args.id, config=args.config, card=args.card,
                                  labels=args.labels, panels=args.panels)
    except ValueError as exc:
        print(f"simmgr dashboard add: {exc}", file=sys.stderr)
        return 1
    print(f"{path}: added {entry['id']} ({entry['root']})")
    return 0


def add_project(root: str, projects_file: str | None = None, *, id: str | None = None, config: str | None = None,
                card: str | None = None, labels: list[str] | None = None, panels: list[str] | None = None
                ) -> tuple[Path, dict[str, Any]]:
    """Append one entry to the projects file (created if missing). Existing text and comments are
    kept: the entry is added at the end of the ``projects`` list. Refuses an id or a root already
    listed, and a file that does not then read back with the new entry."""
    import yaml

    from .. import sidecars as sc

    file = Path(projects_file or sc.DEFAULT_PROJECTS_FILE).expanduser()
    root_path = Path(root).expanduser().resolve()
    if not root_path.is_dir():
        raise ValueError(f"{root_path} is not a directory")
    entry: dict[str, Any] = {"id": id or root_path.name, "root": str(root_path)}
    for key, value in (("config", config), ("card", card)):
        if value:
            entry[key] = str(Path(value).expanduser().resolve())
    for key, values in (("labels", labels), ("panels", panels)):
        if values:
            entry[key] = [str(Path(v).expanduser().resolve()) for v in values]
    before = sc.load_projects_file(file)
    for e in before.projects:
        if e.id == entry["id"]:
            raise ValueError(f"the id {entry['id']!r} is already listed in {file} (choose another with --id)")
        if Path(e.root) == root_path:
            raise ValueError(f"{root_path} is already listed in {file} as {e.id!r}")
    block = yaml.safe_dump([entry], sort_keys=False, default_flow_style=False)
    if not file.exists() or not file.read_text(encoding="utf-8").strip():
        file.parent.mkdir(parents=True, exist_ok=True)
        text = f"schema: {sc.PROJECTS_SCHEMA}\nprojects:\n" + _indent(block, "")
    else:
        text = file.read_text(encoding="utf-8")
        data = yaml.safe_load(text) or {}
        keys = list(data) if isinstance(data, dict) else []
        if not keys or keys[-1] != "projects" or not isinstance(data.get("projects"), (list, type(None))):
            raise ValueError(f"{file} does not end with its 'projects' list; add the entry by hand:\n{block}")
        lines = text.splitlines()
        start = next(i for i, line in enumerate(lines) if re.match(r"^projects\s*:", line))
        indent = next((m.group(1) for line in lines[start + 1:] if (m := re.match(r"^(\s*)- ", line))), "")
        text = text.rstrip("\n") + "\n" + _indent(block, indent)
    after_text = text
    tmp = file.with_name(f".{file.name}.tmp")
    tmp.write_text(after_text, encoding="utf-8")
    check = sc.load_projects_file(tmp)
    if check.problems or not any(e.id == entry["id"] for e in check.projects):
        tmp.unlink(missing_ok=True)
        raise ValueError(f"the new entry would not read back from {file}; add it by hand:\n{block}")
    os.replace(tmp, file)
    return file, entry


def _indent(block: str, indent: str) -> str:
    return "".join(indent + line if line.strip() else line for line in block.splitlines(keepends=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="simmgr dashboard", description=__doc__.split("\n\n")[0])
    add_arguments(parser)
    return run(parser.parse_args(argv))
