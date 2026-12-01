"""The static export (design 5): the interface's own files and one snapshot of every answer it needs.

``simmgr dashboard export -o DIR`` writes ``DIR/index.html`` and the page's scripts and styles,
plus ``DIR/export.js``, which sets ``window.SIMMGR_EXPORT = {"schema", "taken_at", "responses"}``.
``responses`` maps each request URL, built exactly as ``web/data.js`` builds it, to the body the
live server would have answered. The page then reads from that map instead of the server and
hides what an export cannot do (logs, custom levels, the filter, refresh). It opens from disk.

What is in it, per project: the summary; the dimensions; every level of every hierarchy (the
card's and the built-in presets) to full depth; the study, node and attempt panels (all of them
up to :data:`MAX_PANELS` nodes, else only nodes with problems and their attempts); the plans,
each plan and each of its arrays; the problems, resources and results (overall and by the first
level of each hierarchy). Across projects: the list of projects, the queue and the problems.

Nothing is written inside a project.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

from . import detail, overview, tree
from .projects import ProjectUnreadable
from .resources import resources as resources_view
from .where import Evaluator

if TYPE_CHECKING:
    from .projects import Project, Projects
    from .slurmwatch import SlurmWatch

SCHEMA = "simmgr.dashboard_export/1"
WEB_DIR = Path(__file__).resolve().parent / "web"
MAX_PANELS = 5000  # nodes; above this only nodes with problems get a panel
MAX_LEVELS = 5000  # tree levels per hierarchy

# --- request keys, exactly as web/data.js builds them -----------------------------------------------

_FORM_SAFE = set(b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789*-._")
_COMPONENT_SAFE = set(b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.!~*'()")


def _form(text: str) -> str:
    """``URLSearchParams`` serialization of one name or value (application/x-www-form-urlencoded)."""
    out = []
    for byte in text.encode("utf-8"):
        if byte in _FORM_SAFE:
            out.append(chr(byte))
        elif byte == 0x20:
            out.append("+")
        else:
            out.append(f"%{byte:02X}")
    return "".join(out)


def component(text: Any) -> str:
    """JavaScript's ``encodeURIComponent``."""
    return "".join(chr(b) if b in _COMPONENT_SAFE else f"%{b:02X}" for b in str(text).encode("utf-8"))


def _js_value(value: Any) -> Any:
    """A value as it is after a JSON round trip through JavaScript (1.0 is 1)."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, list):
        return [_js_value(v) for v in value]
    return value


def js_json(value: Any) -> str:
    """``JSON.stringify`` of a plain value."""
    return json.dumps(_js_value(value), separators=(",", ":"), ensure_ascii=False)


def request_key(route: str, params: dict[str, Any] | None = None) -> str:
    """``url(route, params)`` of web/data.js: keys sorted, empty values dropped, lists joined by commas."""
    parts = []
    for name in sorted(params or {}):
        value = params[name]
        if value is None or value == "":
            continue
        if isinstance(value, (list, tuple)):
            if not value:
                continue
            value = ",".join(str(v) for v in value)
        elif isinstance(value, bool):
            value = "true" if value else "false"
        parts.append(_form(name) + "=" + _form(str(value)))
    return route + ("?" + "&".join(parts) if parts else "")


def tree_key(pid: str, by: list[str], unit: str, path: list[Any], where: str | None = None) -> str:
    return request_key(f"/api/p/{component(pid)}/tree", {"by": by, "unit": unit, "where": where, "path": js_json(path)})


# --- building the responses ----------------------------------------------------------------------------


def _project_responses(project: "Project", slurm: "SlurmWatch | None", responses: dict[str, Any],
                       max_panels: int = MAX_PANELS) -> dict[str, int]:
    """Add one project's responses; return counts of what was added, for the report."""
    pid = project.id
    base = f"/api/p/{component(pid)}"
    view = project.view()
    fresh = project.freshness()
    card = project.card()
    links = {str(k): str(v) for k, v in (card.get("link_templates") or {}).items()}
    hier, _ = overview.hierarchies(card)
    evaluator = Evaluator(view, project.nodes_dir)
    cache: dict = {}
    counts = {"levels": 0, "studies": 0, "nodes": 0, "attempts": 0, "plans": 0, "arrays": 0}

    def put(key: str, body: dict[str, Any]) -> None:
        responses[key] = {**fresh, **body}

    put(base + "/summary", overview.summary(project, view, slurm))
    put(base + "/dimensions", tree.dimensions(view, hier))

    for h in hier:
        by, unit = list(h["by"]), h.get("unit") or "node"
        frontier: list[list[Any]] = [[]]
        done = 0
        while frontier and done < MAX_LEVELS:
            path = frontier.pop(0)
            body = tree.level(view, by=by, unit=unit, path=path, config_path=project.config_path, link_templates=links,
                              evaluator=evaluator, unit_cache=cache, limit=tree.MAX_LIMIT)
            put(tree_key(pid, by, unit, path), body)
            done += 1
            if len(path) < len(by):
                frontier += [path + [_js_value(child["key"])] for child in body["children"]]
        counts["levels"] += done

    problems = overview.problems_of(project, view, slurm)
    put(base + "/problems", {"generated_at": overview.now_iso(), "problems": problems})
    put(base + "/resources", resources_view(project, view))
    firsts = {None} | {h["by"][0] for h in hier if h["by"]}
    for by in firsts:
        put(request_key(base + "/results", {"by": by}), overview.results(project, view, by, None))

    put(base + "/plans", detail.plans(view))
    for plan_id in sorted(view.facts.plans):
        body = detail.plan(project, view, plan_id, slurm)
        put(f"{base}/plan/{component(plan_id)}", body)
        counts["plans"] += 1
        for wave in body.get("waves") or []:
            for array in wave.get("arrays") or []:
                aid = array.get("array_id")
                if not aid:
                    continue
                try:
                    put(f"{base}/plan/{component(plan_id)}/array/{component(aid)}",
                        detail.plan_array(project, view, plan_id, aid, slurm))
                    counts["arrays"] += 1
                except detail.NotFound:
                    continue

    nodes: Iterable[str] = view.facts.nodes
    if len(view.facts.nodes) > max_panels:
        flagged = set()
        for p in problems:
            flagged.update(p.get("nodes") or [])
        nodes = sorted(flagged)[:max_panels]
    else:
        for sid in sorted(view.facts.studies):
            put(f"{base}/study/{component(sid)}", detail.study(project, view, sid))
            counts["studies"] += 1
    for nid in sorted(nodes):
        put(f"{base}/node/{component(nid)}", detail.node(project, view, nid, slurm))
        counts["nodes"] += 1
        for aid in view.facts.node_attempts.get(nid, []):
            put(f"{base}/attempt/{component(aid)}", detail.attempt(project, view, aid))
            counts["attempts"] += 1
    return counts


def build(projects: "Projects", slurm: "SlurmWatch | None" = None, max_panels: int = MAX_PANELS
          ) -> tuple[dict[str, Any], dict[str, dict[str, int]]]:
    """The export's data (``window.SIMMGR_EXPORT``) and what it holds per project."""
    responses: dict[str, Any] = {"/api/projects": overview.projects_page(projects, slurm),
                                 "/api/queue": overview.queue_page(projects, slurm),
                                 "/api/problems": overview.all_problems(projects, slurm)}
    report: dict[str, dict[str, int]] = {}
    for project in projects:
        try:
            report[project.id] = _project_responses(project, slurm, responses, max_panels)
        except ProjectUnreadable:
            report[project.id] = {}
    return {"schema": SCHEMA, "taken_at": overview.now_iso(), "responses": responses}, report


def _inside_a_project(path: Path, projects: "Projects") -> Path | None:
    for project in projects:
        root = Path(project.root).resolve()
        if path == root or root in path.parents:
            return root
    return None


def write_export(projects: "Projects", out_dir: str | Path, slurm: "SlurmWatch | None" = None,
                 max_panels: int = MAX_PANELS) -> tuple[Path, dict[str, dict[str, int]]]:
    """Write the static export to ``out_dir`` (created; never inside a listed project). Files of an
    earlier export there are replaced; other files are left alone."""
    out = Path(out_dir).expanduser().resolve()
    inside = _inside_a_project(out, projects)
    if inside is not None:
        raise ValueError(f"the export must be written outside the projects ({out} is inside {inside})")
    data, report = build(projects, slurm, max_panels)
    out.mkdir(parents=True, exist_ok=True)
    for item in WEB_DIR.iterdir():
        if item.name == "index.html":
            continue
        target = out / item.name
        if item.is_dir():
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(item, target)
        else:
            shutil.copy2(item, target)
    page = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    marker = '<script src="data.js"></script>'
    if marker not in page:
        raise RuntimeError("web/index.html has no data.js script tag to put the export before")
    page = page.replace(marker, '<script src="export.js"></script>\n  ' + marker, 1)
    _write_text(out / "index.html", page)
    text = json.dumps(data, separators=(",", ":"), default=str)
    _write_text(out / "export.js", "/* simmgr dashboard: static export, " + data["taken_at"] + " */\n"
                "window.SIMMGR_EXPORT = " + text + ";\n")
    return out, report


def _write_text(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        umask = os.umask(0)
        os.umask(umask)
        os.chmod(tmp, 0o666 & ~umask)  # as an ordinary file would be (mkstemp makes it private)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
