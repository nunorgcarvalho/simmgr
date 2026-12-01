"""Housekeeping: what a sheet edit does (``diff-sheet``) and removing what nothing needs (``gc``).

**Current and superseded sheets.** Editing a sheet file and expanding it again registers a new
sheet (its id is the digest of its content); the old one stays in the registry. Sheets that
were registered from the same source file form a *lineage*; the newest of a lineage is
*current*, the older ones are *superseded*. A sheet registered without a source file is its
own lineage. ``--keep-sheet`` (gc) names sheets that stay current whatever their age.

**Orphans.** A node is *live* if a study of a current sheet uses it, or a live node depends on
it, or it is being worked on (an active attempt, or a claim directory). Every other node is an
*orphan*. ``gc`` removes orphan nodes (registry rows and directory) and superseded sheets
(registry rows and sheet directory). It only ever deletes ``<nodes_dir>/<id>`` and
``<sheets_dir>/<id>`` for ids it read from the registry, never follows a symlink, and without
``delete=True`` it changes nothing. Directories in the nodes directory that the registry does
not know are reported, never removed (a ``store_nodes`` in progress writes files first).
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import status as st
from .artifacts import is_complete
from .canonical import canonical_json
from .nodestore import claim_path
from .registry import ancestors, rows, transaction
from .sheet import Expansion
from .sheet_store import sheet_dir


class HousekeepingError(ValueError):
    pass


# --- lineages -----------------------------------------------------------------------------


def _lineage_key(sheet: Mapping[str, Any]) -> str:
    source = sheet["source_path"]
    return "file:" + os.path.abspath(os.path.expanduser(source)) if source else "id:" + sheet["sheet_id"]


def sheet_lineages(conn: sqlite3.Connection, keep: Iterable[str] = ()) -> tuple[list[str], list[str]]:
    """``(current, superseded)`` sheet ids. ``keep`` (full ids or prefixes) stay current."""
    sheets = rows(conn, "SELECT sheet_id, source_path FROM sheets ORDER BY created_at, rowid")
    ids = [s["sheet_id"] for s in sheets]
    pinned: set[str] = set()
    for text in keep:
        found = [i for i in ids if i.startswith(text)]
        if len(found) != 1:
            raise HousekeepingError(f"--keep-sheet {text!r} matches {len(found)} sheets; need exactly one")
        pinned.add(found[0])
    newest: dict[str, str] = {}
    for s in sheets:
        newest[_lineage_key(s)] = s["sheet_id"]
    current = [i for i in ids if i in pinned or i in newest.values()]
    return current, [i for i in ids if i not in current]


def _sheet_nodes(conn: sqlite3.Connection, sheet_ids: Iterable[str]) -> set[str]:
    out: set[str] = set()
    for sheet_id in sheet_ids:
        out |= {r["node_id"] for r in conn.execute(
            "SELECT DISTINCT sn.node_id FROM study_nodes sn JOIN studies s ON s.study_id = sn.study_id WHERE s.sheet_id = ?", (sheet_id,))}
    return out


def _study_key(collection_path: str, axes: Mapping[str, Any], replicates: Mapping[str, Any], spec_digest: str) -> str:
    """A study's identity across sheet edits: its study id includes the sheet's digest, so it cannot be compared."""
    return canonical_json([collection_path, dict(axes), dict(replicates), spec_digest])


def _sheet_study_keys(conn: sqlite3.Connection, sheet_id: str) -> set[str]:
    return {
        _study_key(r["collection_path"], json.loads(r["axis_values_json"]), json.loads(r["replicates_json"]), r["spec_digest"])
        for r in conn.execute(
            "SELECT collection_path, axis_values_json, replicates_json, spec_digest FROM studies WHERE sheet_id = ?", (sheet_id,))
    }


# --- diff-sheet ---------------------------------------------------------------------------


def find_baseline(conn: sqlite3.Connection, source_path: str | None, against: str | None) -> str | None:
    """The registered sheet an edited sheet file is compared with."""
    if against:
        ids = [r["sheet_id"] for r in rows(conn, "SELECT sheet_id FROM sheets")]
        found = [i for i in ids if i.startswith(against)]
        if len(found) != 1:
            raise HousekeepingError(f"--against {against!r} matches {len(found)} sheets; need exactly one")
        return found[0]
    if not source_path:
        return None
    key = "file:" + os.path.abspath(os.path.expanduser(source_path))
    same = [s["sheet_id"] for s in rows(conn, "SELECT sheet_id, source_path FROM sheets ORDER BY created_at, rowid")
            if s["source_path"] and _lineage_key(s) == key]
    return same[-1] if same else None


def diff_sheet(conn: sqlite3.Connection, nodes_dir: str | Path, expansion: Expansion, baseline: str | None) -> dict[str, Any]:
    """What registering ``expansion`` would add, keep and orphan relative to ``baseline``.

    Studies are compared by content (collection path, axes, replicates, complete spec digest),
    since a study id includes the sheet's digest and changes with every edit: ``added`` (not
    registered), ``kept`` (also under the baseline), ``registered_elsewhere`` (registered
    under another sheet only), ``dropped`` (baseline studies the edit no longer makes). The
    study lists hold those keys (canonical JSON), not ids. Nodes: ``added`` (not in the registry),
    ``kept`` (used by the baseline and still needed), ``shared`` (registered, but only used
    by other sheets), and ``orphaned`` (used by the baseline, not needed by the edit, and not
    used by any other current sheet either: the nodes ``gc`` would remove once the edit is
    registered).
    """
    new_nodes = {n.id: n for n in expansion.nodes}
    new_keys = {_study_key(s.collection_path, s.axis_values, s.replicates, s.spec_digest) for s in expansion.studies}
    base_keys = _sheet_study_keys(conn, baseline) if baseline else set()
    registered_keys = {_study_key(r["collection_path"], json.loads(r["axis_values_json"]), json.loads(r["replicates_json"]), r["spec_digest"])
                       for r in rows(conn, "SELECT collection_path, axis_values_json, replicates_json, spec_digest FROM studies")}
    registered_nodes = {r["id"]: r for r in rows(conn, "SELECT id, kind, status FROM nodes")}
    base_nodes = _sheet_nodes(conn, [baseline]) if baseline else set()
    current, _ = sheet_lineages(conn)
    others = _sheet_nodes(conn, [s for s in current if s != baseline])
    needed = set(new_nodes)
    live = needed | others
    for node_id in list(needed | others):
        if node_id in registered_nodes:
            live |= set(ancestors(conn, node_id))
    orphaned = sorted(base_nodes - live)
    added_nodes = sorted(set(new_nodes) - set(registered_nodes))
    kept_nodes = sorted((set(new_nodes) & base_nodes))
    shared = sorted((set(new_nodes) & set(registered_nodes)) - base_nodes)

    def by_kind(ids: Iterable[str]) -> dict[str, int]:
        out: dict[str, int] = {}
        for i in ids:
            kind = registered_nodes[i]["kind"] if i in registered_nodes else new_nodes[i].kind
            out[kind] = out.get(kind, 0) + 1
        return dict(sorted(out.items()))

    return {
        "baseline_sheet": baseline,
        "new_sheet": expansion.sheet_id,
        "studies": {
            "added": sorted(new_keys - registered_keys),
            "kept": sorted(new_keys & base_keys),
            "registered_elsewhere": sorted((new_keys & registered_keys) - base_keys),
            "dropped": sorted(base_keys - new_keys),
        },
        "nodes": {
            "added": added_nodes,
            "kept": kept_nodes,
            "shared": shared,
            "orphaned": orphaned,
            "added_by_kind": by_kind(added_nodes),
            "orphaned_by_kind": by_kind(orphaned),
            "orphaned_with_artifact": sum(1 for i in orphaned if is_complete(nodes_dir, i)),
        },
    }


def diff_counts(diff: Mapping[str, Any]) -> dict[str, Any]:
    """The diff with lists replaced by their lengths."""
    out: dict[str, Any] = {"baseline_sheet": diff["baseline_sheet"], "new_sheet": diff["new_sheet"]}
    for group in ("studies", "nodes"):
        out[group] = {k: (len(v) if isinstance(v, list) else v) for k, v in diff[group].items()}
    return out


# --- gc -----------------------------------------------------------------------------------


@dataclass
class GcPlan:
    current_sheets: list[str]
    superseded_sheets: list[str]
    orphans: list[dict[str, Any]]
    protected: list[dict[str, Any]] = field(default_factory=list)   # would be orphans but are being worked on
    unregistered_dirs: list[str] = field(default_factory=list)      # in the nodes directory, unknown to the registry

    def summary(self) -> dict[str, Any]:
        return {
            "current_sheets": len(self.current_sheets),
            "superseded_sheets": len(self.superseded_sheets),
            "orphan_nodes": len(self.orphans),
            "orphan_nodes_with_artifact": sum(1 for o in self.orphans if o["complete"]),
            "protected_active": len(self.protected),
            "unregistered_dirs": len(self.unregistered_dirs),
        }


def plan_gc(conn: sqlite3.Connection, nodes_dir: str | Path, keep_sheets: Iterable[str] = ()) -> GcPlan:
    current, superseded = sheet_lineages(conn, keep_sheets)
    nodes = {r["id"]: r for r in rows(conn, "SELECT id, kind, status FROM nodes")}
    roots = _sheet_nodes(conn, current)
    protected = {i for i, r in nodes.items() if r["status"] in st.ACTIVE or claim_path(nodes_dir, i).exists()}
    live = set(roots)
    for node_id in roots | protected:
        live.add(node_id)
        live |= set(ancestors(conn, node_id))
    orphans = [
        {"node_id": i, "kind": nodes[i]["kind"], "status": nodes[i]["status"], "complete": is_complete(nodes_dir, i)}
        for i in sorted(set(nodes) - live)
    ]
    held = [{"node_id": i, "kind": nodes[i]["kind"], "status": nodes[i]["status"]}
            for i in sorted(protected - roots)]
    unregistered: list[str] = []
    base = Path(nodes_dir)
    if base.is_dir():
        unregistered = sorted(p.name for p in base.iterdir() if p.name not in nodes)
    return GcPlan(current, superseded, orphans, held, unregistered)


def _safe_remove_dir(base: str | Path, name: str) -> bool:
    """Remove ``<base>/<name>`` if it is a real directory directly inside ``base``; True if removed."""
    if not name or name in (".", "..") or "/" in name or os.sep in name:
        raise HousekeepingError(f"refusing to remove {name!r}: not a plain directory name")
    root = Path(base).resolve()
    target = root / name
    if target.is_symlink() or not target.is_dir():
        if target.is_symlink():
            raise HousekeepingError(f"refusing to remove {target}: it is a symlink")
        return False
    if target.resolve().parent != root:
        raise HousekeepingError(f"refusing to remove {target}: it is not directly inside {root}")
    shutil.rmtree(target)
    return True


def apply_gc(conn: sqlite3.Connection, nodes_dir: str | Path, sheets_dir: str | Path, plan: GcPlan) -> dict[str, int]:
    """Delete what ``plan`` lists: registry rows first (one transaction), then the directories."""
    orphan_ids = [o["node_id"] for o in plan.orphans]
    with transaction(conn):
        for sheet_id in plan.superseded_sheets:
            conn.execute("DELETE FROM study_nodes WHERE study_id IN (SELECT study_id FROM studies WHERE sheet_id = ?)", (sheet_id,))
            conn.execute("DELETE FROM studies WHERE sheet_id = ?", (sheet_id,))
            conn.execute("DELETE FROM sheets WHERE sheet_id = ?", (sheet_id,))
        for node_id in orphan_ids:
            conn.execute("DELETE FROM edges WHERE child = ? OR parent = ?", (node_id, node_id))
            conn.execute("DELETE FROM attempts WHERE node_id = ?", (node_id,))
            conn.execute("DELETE FROM nodes WHERE id = ?", (node_id,))
    removed_nodes = sum(_safe_remove_dir(nodes_dir, i) for i in orphan_ids)
    removed_sheets = sum(_safe_remove_dir(sheets_dir, i) for i in plan.superseded_sheets)
    return {"nodes_removed": len(orphan_ids), "node_dirs_removed": removed_nodes,
            "sheets_removed": len(plan.superseded_sheets), "sheet_dirs_removed": removed_sheets}
