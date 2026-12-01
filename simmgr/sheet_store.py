"""Storing an expansion: files first, then the registry (integration design, section 6.3).

Layout under ``<sheets_dir>/<sheet_id>/``::

    sheet.json                       the sheet as written (canonical-able JSON)
    specs/<digest16>.json            each distinct complete study spec
    expansions/<expansion_id>.jsonl  one line per study: study id, collection path, axis values,
                                     replicate indices, spec digest, node ids by local name

An expansion file is immutable and named by the digest of its content, so expanding again
after the tool changed adds a file instead of overwriting history; the registry keeps every
study ever expanded (a study id includes the spec digest). Node specs go to
``<nodes_dir>/<id>/spec.json`` through :mod:`simmgr.nodestore`.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Mapping

from .atomic_io import atomic_write_json, atomic_write_text
from .nodestore import store_nodes
from .registry import add_sheet, add_study, transaction
from .sheet import Expansion


def sheet_dir(sheets_dir: str | Path, sheet_id: str) -> Path:
    return Path(sheets_dir) / sheet_id


def expansion_path(sheets_dir: str | Path, sheet_id: str, expansion_id: str) -> Path:
    return sheet_dir(sheets_dir, sheet_id) / "expansions" / f"{expansion_id}.jsonl"


def register_expansion(
    conn: sqlite3.Connection,
    nodes_dir: str | Path,
    sheets_dir: str | Path,
    sheet: Mapping[str, Any],
    expansion: Expansion,
    name: str | None = None,
    source_path: str | None = None,
) -> dict[str, Any]:
    """Write the files and register nodes, sheet and studies. Idempotent; returns the counts that were new."""
    base = sheet_dir(sheets_dir, expansion.sheet_id)
    atomic_write_json(base / "sheet.json", dict(sheet))
    for study in expansion.studies:
        spec_file = base / "specs" / f"{study.spec_digest[:16]}.json"
        if not spec_file.exists():
            atomic_write_json(spec_file, study.plan.complete)
    path = expansion_path(sheets_dir, expansion.sheet_id, expansion.expansion_id)
    if not path.exists():
        atomic_write_text(path, expansion.jsonl())
    # nodes.tool is the reference (module:object) workers resolve, not the tool's display name
    new_nodes = store_nodes(conn, nodes_dir, str(sheet["tool"]), expansion.nodes)
    new_studies = 0
    with transaction(conn):
        new_sheet = add_sheet(conn, expansion.sheet_id, str(sheet["tool"]), sheet, name or sheet.get("name"), source_path)
        for study in expansion.studies:
            new_studies += add_study(
                conn,
                study.study_id,
                expansion.sheet_id,
                study.collection_path,
                study.axis_values,
                study.replicates,
                study.spec_digest,
                study.nodes,
            )
    return {"new_sheet": new_sheet, "new_studies": new_studies, "new_nodes": len(new_nodes), "expansion_file": str(path)}
