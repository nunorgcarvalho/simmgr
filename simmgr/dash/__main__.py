"""``python -m simmgr.dash``: run the new dashboard's server, or write a project's snapshot.

Until ``simmgr dashboard`` is switched to this package (task D7), this is how it is started::

    python -m simmgr.dash serve [--projects-file FILE] [--project ROOT ...] [--port 8765]
    python -m simmgr.dash snapshot --project ROOT -o FILE [--projects-file FILE] [--depth 2]

Projects come from ``--project`` roots (each with its projects-file entry if it has one) or, with
none, from the projects file (default ``~/.config/simmgr/dashboard.yaml``). The server binds to
127.0.0.1 and prints its address with the access token.
"""

from __future__ import annotations

import argparse
import sys

from .projects import Projects
from .slurmwatch import SlurmWatch


def _projects(args: argparse.Namespace, slurm: SlurmWatch | None) -> Projects:
    if args.project:
        return Projects.from_roots(args.project, slurm, live=not args.no_live, projects_file=args.projects_file)
    return Projects.from_file(args.projects_file, slurm, live=not args.no_live)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m simmgr.dash")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("serve", "snapshot"):
        p = sub.add_parser(name)
        p.add_argument("--projects-file", help="default ~/.config/simmgr/dashboard.yaml")
        p.add_argument("--project", action="append", default=[], help="a project root (repeatable)")
        p.add_argument("--no-live", action="store_true", help="registry only: no overlay, no Slurm queries")
    serve = sub.choices["serve"]
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    snap = sub.choices["snapshot"]
    snap.add_argument("-o", "--output", required=True)
    snap.add_argument("--depth", type=int, default=2)
    args = parser.parse_args(argv)
    slurm = None if args.no_live else SlurmWatch()
    projects = _projects(args, slurm)
    for problem in projects.problems:
        print(f"projects file: {problem.path}" + (f":{problem.line}" if problem.line else "") + f": {problem.message}",
              file=sys.stderr)
    if args.command == "serve":
        from .server import serve as run

        run(projects, args.host, args.port)
        return 0
    from .snapshot import write_snapshot

    if len(projects.by_id) != 1:
        parser.error("snapshot needs exactly one project (--project ROOT)")
    project = next(iter(projects))
    print(write_snapshot(project, args.output, slurm, args.depth, projects))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
