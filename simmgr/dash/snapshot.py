"""The snapshot of one project (``simmgr.dashboard_snapshot/1``, design 8.5).

The summary of 3.2; the tree of every hierarchy (the card's and the built-in presets) to a stated
depth, every level reached; every plan with its arrays and per-task states; the problems; and the
queue as of the snapshot. It is what the progress site's Runs view reads and what the static
export is built from. Each part is exactly the body of the matching API response, so it validates
against the same schemas.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import detail, overview, tree
from .where import Evaluator

if TYPE_CHECKING:
    from .projects import Project, Projects
    from .slurmwatch import SlurmWatch

SCHEMA = "simmgr.dashboard_snapshot/1"
DEFAULT_DEPTH = 2
MAX_LEVELS = 2000


def _levels(project: "Project", view, hierarchy: dict[str, Any], depth: int, link_templates: dict[str, str],
            evaluator: Evaluator, cache: dict) -> list[dict[str, Any]]:
    """Every level of a hierarchy from the root down to ``depth`` keys of path, breadth first."""
    out: list[dict[str, Any]] = []
    frontier: list[list[Any]] = [[]]
    by = hierarchy["by"]
    while frontier and len(out) < MAX_LEVELS:
        path = frontier.pop(0)
        body = tree.level(view, by=by, unit=hierarchy["unit"], path=path, config_path=project.config_path,
                          link_templates=link_templates, evaluator=evaluator, unit_cache=cache, limit=tree.MAX_LIMIT)
        out.append({**project.freshness(), **body})
        if len(path) < min(depth, len(by)):
            frontier += [path + [child["key"]] for child in body["children"]]
    return out


def snapshot(project: "Project", slurm: "SlurmWatch | None" = None, depth: int = DEFAULT_DEPTH,
             queue: dict[str, Any] | None = None) -> dict[str, Any]:
    view = project.view()
    fresh = project.freshness()
    card = project.card()
    links = {str(k): str(v) for k, v in (card.get("link_templates") or {}).items()}
    hierarchies, _ = overview.hierarchies(card)
    evaluator = Evaluator(view, project.nodes_dir)
    cache: dict = {}
    return {
        "schema": SCHEMA, "generated_at": overview.now_iso(), "project": project.id, "root": project.root,
        "depth": depth,
        "summary": {**fresh, **overview.summary(project, view, slurm)},
        "trees": [{"hierarchy": h["name"], "by": h["by"], "unit": h["unit"],
                   "levels": _levels(project, view, h, depth, links, evaluator, cache)} for h in hierarchies],
        "plans": [{**fresh, **detail.plan(project, view, p, slurm)} for p in sorted(view.facts.plans)],
        "problems": {"generated_at": overview.now_iso(), "problems": overview.problems_of(project, view, slurm)},
        "queue": queue,
    }


def write_snapshot(project: "Project", output: str | Path, slurm: "SlurmWatch | None" = None,
                   depth: int = DEFAULT_DEPTH, projects: "Projects | None" = None) -> Path:
    """Write the snapshot atomically to ``output`` (never inside the project)."""
    output = Path(output).resolve()
    root = Path(project.root).resolve()
    if output == root or root in output.parents:
        raise ValueError(f"the snapshot must be written outside the project ({output} is inside {root})")
    queue = overview.queue_page(projects, slurm) if projects is not None and slurm is not None else None
    data = snapshot(project, slurm, depth, queue)
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{output.name}.", dir=output.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=1, default=str)
            handle.write("\n")
        os.replace(tmp, output)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return output
