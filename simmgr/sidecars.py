"""Readers for the files that describe a project from outside simmgr (dashboard design, section 8).

Four small formats, each with a JSON Schema in ``simmgr/schemas/``. simmgr defines them and does
not interpret them: they are names, grouping keys and text that the dashboard and ``simmgr select``
show or group by.

=====================================  ==========================================================
``simmgr.dashboard_projects/1``        the projects file (``~/.config/simmgr/dashboard.yaml``)
``simmgr.project_card/1``              a project's title, links and chosen hierarchies (YAML)
``simmgr.labels/1``                    names and values attached to studies (JSON lines)
``simmgr.panel/1``                     a tool's own summary of results (JSON)
=====================================  ==========================================================

A reader never raises for a bad file. It returns what it could read together with a list of
:class:`Problem` (file, line when there is one, message), so that a malformed sidecar is reported
and the project still loads. Problems with one entry or one line leave the others in place.

Typical use::

    entry = find_project_entry(config["project_root"])      # the projects file, else the defaults
    sidecars = load_sidecars(entry)                         # card, labels, panels, problems
    per_study = resolve_labels(sidecars.labels, studies)    # study id -> {label name: [values]}
"""

from __future__ import annotations

import glob
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import yaml

PROJECTS_SCHEMA = "simmgr.dashboard_projects/1"
CARD_SCHEMA = "simmgr.project_card/1"
LABELS_SCHEMA = "simmgr.labels/1"
PANEL_SCHEMA = "simmgr.panel/1"

DEFAULT_PROJECTS_FILE = "~/.config/simmgr/dashboard.yaml"
MATCH_KEYS = ("spec_digest", "study_id", "sheet", "set", "node")
STATUS_GROUPS = ("done", "running", "queued", "pending", "blocked", "failed")  # design section 2.2

SCHEMA_FILES = {
    PROJECTS_SCHEMA: "dashboard_projects.schema.json",
    CARD_SCHEMA: "project_card.schema.json",
    LABELS_SCHEMA: "labels.schema.json",
    PANEL_SCHEMA: "panel.schema.json",
}


# --- problems and schemas ------------------------------------------------------------------


@dataclass(frozen=True)
class Problem:
    """Something wrong in a sidecar file: where, and what."""

    path: str
    message: str
    line: int | None = None

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.message}" if self.line else f"{self.path}: {self.message}"


def schema_path(name: str) -> Path:
    """The JSON Schema file of a format (``name`` is the schema string, e.g. ``simmgr.labels/1``)."""
    return Path(__file__).resolve().parent / "schemas" / SCHEMA_FILES[name]


def load_schema(name: str) -> dict[str, Any]:
    return json.loads(schema_path(name).read_text(encoding="utf-8"))


def validation_errors(instance: Any, name: str) -> list[str]:
    """Messages for every way ``instance`` breaks the schema ``name`` (empty when it is valid).

    Each message starts with the place in the document, e.g. ``tiles[2].value: ...``.
    """
    from jsonschema import Draft202012Validator

    validator = Draft202012Validator(load_schema(name))
    out = []
    for error in sorted(validator.iter_errors(instance), key=lambda e: list(map(str, e.absolute_path))):
        place = _place(error.absolute_path)
        out.append(f"{place}: {error.message}" if place else error.message)
    return out


def _place(path: Iterable[Any]) -> str:
    text = ""
    for part in path:
        text += f"[{part}]" if isinstance(part, int) else (f".{part}" if text else str(part))
    return text


# --- the projects file -----------------------------------------------------------------------


@dataclass(frozen=True)
class ProjectEntry:
    """One project of the projects file, with the defaults of design 8.1 filled in.

    ``config`` is the project config the project is opened with; ``card`` a file path (it may not
    exist); ``labels`` and ``panels`` are lists of paths, expanded from the default directories
    when the entry names none.
    """

    id: str
    root: str
    config: str
    card: str
    labels: tuple[str, ...] = ()
    panels: tuple[str, ...] = ()


@dataclass
class ProjectsFile:
    path: str
    projects: list[ProjectEntry] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)


def default_entry(root: str | Path, id: str | None = None, config: str | Path | None = None) -> ProjectEntry:
    """The entry for a project that has no line in the projects file: everything at its defaults."""
    root_path = Path(root).expanduser().resolve()
    return _entry(root_path, id or root_path.name, config, None, None, None)


def load_projects_file(path: str | Path | None = None) -> ProjectsFile:
    """Read the projects file (default ``~/.config/simmgr/dashboard.yaml``).

    A missing file is an empty list of projects, not a problem. A bad entry (not a mapping, no
    ``id`` or ``root``, an id used twice, a field of the wrong type) is a problem and is skipped;
    the other entries are kept. Relative paths are taken from the directory of the file.
    """
    file = Path(path or DEFAULT_PROJECTS_FILE).expanduser()
    out = ProjectsFile(str(file))
    if not file.exists():
        return out
    data = _read_yaml(file, out.problems)
    if data is None:
        return out
    if not isinstance(data, dict):
        out.problems.append(Problem(str(file), "the top level must be a mapping with a 'projects' list"))
        return out
    if data.get("schema", PROJECTS_SCHEMA) != PROJECTS_SCHEMA:
        out.problems.append(Problem(str(file), f"unknown schema {data.get('schema')!r} (expected {PROJECTS_SCHEMA})"))
        return out
    entries = data.get("projects")
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        out.problems.append(Problem(str(file), "'projects' must be a list"))
        return out
    seen: set[str] = set()
    for index, item in enumerate(entries):
        label = f"projects[{index}]"
        errors = _entry_errors(item)
        if errors:
            out.problems.extend(Problem(str(file), f"{label}: {e}") for e in errors)
            continue
        if item["id"] in seen:
            out.problems.append(Problem(str(file), f"{label}: the id {item['id']!r} is already used by an earlier entry"))
            continue
        seen.add(item["id"])
        base = file.resolve().parent
        out.projects.append(_entry(_resolve(item["root"], base), item["id"], _opt(item, "config", base), _opt(item, "card", base),
                                   _opt_list(item, "labels", base), _opt_list(item, "panels", base)))
    return out


def _entry_errors(item: Any) -> list[str]:
    if not isinstance(item, dict):
        return ["an entry must be a mapping"]
    errors = [f"'{k}' is required and must be a non-empty string" for k in ("id", "root")
              if not isinstance(item.get(k), str) or not item.get(k)]
    for key in ("config", "card"):
        if item.get(key) is not None and not isinstance(item[key], str):
            errors.append(f"'{key}' must be a string")
    for key in ("labels", "panels"):
        value = item.get(key)
        if value is not None and not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
            errors.append(f"'{key}' must be a list of strings")
    return errors


def _resolve(text: str, base: Path) -> Path:
    path = Path(text).expanduser()
    return (path if path.is_absolute() else base / path).resolve()


def _opt(item: Mapping[str, Any], key: str, base: Path) -> Path | None:
    return _resolve(item[key], base) if item.get(key) else None


def _opt_list(item: Mapping[str, Any], key: str, base: Path) -> list[Path] | None:
    return [_resolve(v, base) for v in item[key]] if item.get(key) is not None else None


def _entry(root: Path, id: str, config: Path | str | None, card: Path | None,
           labels: Sequence[Path] | None, panels: Sequence[Path] | None) -> ProjectEntry:
    sidecars = root / "dashboard"
    return ProjectEntry(
        id=id, root=str(root),
        config=str(Path(config).expanduser().resolve()) if config else str(root / "project_config.yaml"),
        card=str(card or sidecars / "card.yaml"),
        labels=tuple(str(p) for p in labels) if labels is not None else tuple(sorted(glob.glob(str(sidecars / "labels" / "*.jsonl")))),
        panels=tuple(str(p) for p in panels) if panels is not None else tuple(sorted(glob.glob(str(sidecars / "panels" / "*.json")))),
    )


def find_project_entry(root: str | Path, projects_file: str | Path | None = None) -> ProjectEntry:
    """The projects-file entry whose root is ``root``, else the defaults for ``root``.

    This is how ``simmgr select`` finds the labels of the project it is opened on (the sidecar
    files may live outside the project, so the projects file is consulted first). Problems with
    the projects file do not matter here: no matching entry means the defaults.
    """
    target = Path(root).expanduser().resolve()
    for entry in load_projects_file(projects_file).projects:
        if Path(entry.root) == target:
            return entry
    return default_entry(target)


# --- the card, labels and panels ----------------------------------------------------------------


@dataclass
class Card:
    """A project card (design 8.2): the YAML mapping as written, schema-checked."""

    path: str
    data: dict[str, Any]


@dataclass
class LabelRow:
    """One line of a labels file: what it matches, the labels, and where it came from."""

    path: str
    line: int
    match_key: str
    match_value: str
    labels: dict[str, Any]


@dataclass
class Panel:
    path: str
    data: dict[str, Any]


@dataclass
class Sidecars:
    """Everything a project's sidecar files gave, plus every problem met reading them."""

    entry: ProjectEntry
    card: Card | None = None
    labels: list[LabelRow] = field(default_factory=list)
    panels: list[Panel] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)


def load_card(path: str | Path, *, required: bool = False) -> tuple[Card | None, list[Problem]]:
    """Read a project card. A missing file is no card and no problem unless ``required``."""
    file = Path(path)
    problems: list[Problem] = []
    if not file.exists():
        return None, ([Problem(str(file), "file not found")] if required else [])
    data = _read_yaml(file, problems)
    if data is None:
        return None, problems or [Problem(str(file), "the file is empty")]
    errors = validation_errors(data, CARD_SCHEMA)
    if errors:
        return None, [Problem(str(file), e) for e in errors]
    return Card(str(file), data), []


def load_labels(paths: Iterable[str | Path]) -> tuple[list[LabelRow], list[Problem]]:
    """Read labels files in the order given (later rows override earlier ones, see :func:`resolve_labels`).

    A line that is not JSON, or breaks ``simmgr.labels/1``, is a problem with its line number and
    is skipped. Blank lines are ignored.
    """
    rows: list[LabelRow] = []
    problems: list[Problem] = []
    for path in paths:
        file = Path(path)
        try:
            text = file.read_text(encoding="utf-8")
        except OSError as exc:
            problems.append(Problem(str(file), f"cannot read: {exc.strerror or exc}"))
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError as exc:
                problems.append(Problem(str(file), f"not valid JSON: {exc}", number))
                continue
            errors = validation_errors(row, LABELS_SCHEMA)
            if errors:
                problems.extend(Problem(str(file), e, number) for e in errors)
                continue
            (key, value), = row["match"].items()
            rows.append(LabelRow(str(file), number, key, str(value), dict(row["labels"])))
    return rows, problems


def load_panels(paths: Iterable[str | Path]) -> tuple[list[Panel], list[Problem]]:
    """Read panel files (one JSON object each); an invalid file is a problem and is left out."""
    panels: list[Panel] = []
    problems: list[Problem] = []
    for path in paths:
        file = Path(path)
        try:
            text = file.read_text(encoding="utf-8")
        except OSError as exc:
            problems.append(Problem(str(file), f"cannot read: {exc.strerror or exc}"))
            continue
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            problems.append(Problem(str(file), f"not valid JSON: {exc.msg}", exc.lineno))
            continue
        errors = validation_errors(data, PANEL_SCHEMA)
        if errors:
            problems.extend(Problem(str(file), e) for e in errors)
            continue
        panels.append(Panel(str(file), data))
    return panels, problems


def load_sidecars(entry: ProjectEntry) -> Sidecars:
    """The card, labels and panels of one project. A named file that is missing is a problem."""
    out = Sidecars(entry)
    out.card, out.problems = load_card(entry.card)
    out.labels, problems = load_labels(entry.labels)
    out.problems += problems
    out.panels, problems = load_panels(entry.panels)
    out.problems += problems
    return out


def _read_yaml(file: Path, problems: list[Problem]) -> Any:
    try:
        return yaml.safe_load(file.read_text(encoding="utf-8"))
    except OSError as exc:
        problems.append(Problem(str(file), f"cannot read: {exc.strerror or exc}"))
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        problems.append(Problem(str(file), f"not valid YAML: {getattr(exc, 'problem', None) or exc}",
                                mark.line + 1 if mark is not None else None))
    return None


# --- resolving labels onto studies ----------------------------------------------------------------


def resolve_labels(rows: Sequence[LabelRow], studies: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, list[Any]]]:
    """``{study_id: {label name: [values]}}`` for every study that has a label.

    ``studies`` are mappings with ``study_id``, ``spec_digest``, ``sheet_id``, ``sheet_name`` (may
    be missing), ``collection_path`` and ``nodes`` (the ids of the nodes the study uses). A row
    applies to every study it matches (``spec_digest``, ``study_id`` and ``node`` exactly; ``sheet``
    by name or id prefix; ``set`` as a collection path and everything below it). Rows are applied
    in order and a later row overrides an earlier one label by label; a ``null`` value removes the
    label. A scalar value is returned as a one-item list, so every label is a list of values.
    """
    studies = list(studies)
    by_digest: dict[str, list[str]] = {}
    by_node: dict[str, list[str]] = {}
    for s in studies:
        by_digest.setdefault(s.get("spec_digest") or "", []).append(s["study_id"])
        for node in s.get("nodes") or ():
            by_node.setdefault(node, []).append(s["study_id"])
    ids = {s["study_id"] for s in studies}
    out: dict[str, dict[str, list[Any]]] = {}
    for row in rows:
        if row.match_key == "spec_digest":
            targets = by_digest.get(row.match_value, [])
        elif row.match_key == "study_id":
            targets = [row.match_value] if row.match_value in ids else []
        elif row.match_key == "node":
            targets = by_node.get(row.match_value, [])
        elif row.match_key == "sheet":
            targets = [s["study_id"] for s in studies
                       if row.match_value == s.get("sheet_name") or str(s.get("sheet_id") or "").startswith(row.match_value)]
        else:  # set
            want = row.match_value.strip("/")
            targets = [s["study_id"] for s in studies
                       if want == "" or s["collection_path"] == want or s["collection_path"].startswith(want + "/")]
        for study_id in targets:
            mine = out.setdefault(study_id, {})
            for name, value in row.labels.items():
                if value is None:
                    mine.pop(name, None)
                else:
                    mine[name] = list(value) if isinstance(value, list) else [value]
    return {k: v for k, v in out.items() if v}


def study_label_inputs(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The study descriptions :func:`resolve_labels` needs, read from a registry connection."""
    studies = {
        r["study_id"]: {**dict(r), "nodes": []}
        for r in conn.execute(
            "SELECT s.study_id, s.sheet_id, h.name AS sheet_name, s.collection_path, s.spec_digest "
            "FROM studies s JOIN sheets h ON h.sheet_id = s.sheet_id ORDER BY s.study_id"
        )
    }
    for r in conn.execute("SELECT study_id, node_id FROM study_nodes ORDER BY study_id, node_id"):
        if r["study_id"] in studies:
            studies[r["study_id"]]["nodes"].append(r["node_id"])
    return list(studies.values())


def registry_labels(conn: sqlite3.Connection, rows: Sequence[LabelRow]) -> dict[str, dict[str, list[Any]]]:
    """:func:`resolve_labels` over the studies of a registry."""
    return resolve_labels(rows, study_label_inputs(conn)) if rows else {}
