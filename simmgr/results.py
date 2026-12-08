"""Exporting results (integration design, section 6.6).

``measure`` and ``estimate`` nodes write measurement records into their artifact: a file
``records.jsonl`` (one JSON object per line) or ``records.json`` (a list of objects, or one
object). :func:`export_results` writes every record of every selected node whose artifact is
complete, joined with each study that uses the node, one JSON line per (study, node, record)::

    {"schema": "simmgr.result/1",
     "sheet_id": "...", "study_id": "...",
     "collection_path": "am_strength/small_n",
     "axes": {"population.founders.n": 1000},        # axis values of the study
     "replicates": {"population": 3, "cohort": 1},   # replicate index per node kind
     "node_id": "...", "node_kind": "measure", "node_status": "succeeded",
     "local_names": ["measure:a"],                   # the node's role(s) in the study
     "study_nodes": {"pop": "...", "cohort:a": "...", "measure:a": "..."},   # every node of the study
     "parents": {"cohort": "..."},                   # the node's direct inputs
     "artifact": "/path/to/nodes/<id>/artifact",      # where sidecar files named by the record live
     "record": {...}}                                # the record as the tool wrote it, untouched

A row whose record carries an N_eff block also has ``"neff"``: the standard N_eff record
(``simmgr.neff/1``, :mod:`simmgr.neff`), re-keyed from the block with nothing computed. Rows
without N_eff have no such key.

A node shared by several studies yields one row per study, so a group-by on ``collection_path``
and the axes never loses a replicate. Rows are sorted by collection path, study id, node id and
the record's position, so the file is reproducible.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .artifacts import check_artifact
from . import status as st
from .atomic_io import atomic_write_text
from .canonical import loads_strict
from .neff import attach_neff
from .nodestore import artifact_dir, read_spec
from .registry import parents, rows
from .selection import select

RESULT_SCHEMA = "simmgr.result/1"
ERROR_SCHEMA = "simmgr.node_error/1"
RECORDS_JSONL = "records.jsonl"
RECORDS_JSON = "records.json"


class ResultsError(ValueError):
    pass


def read_records(nodes_dir: str | Path, node_id: str) -> list[dict[str, Any]] | None:
    """The records of a node's artifact, or None if it has none (not a results node or not complete)."""
    if not check_artifact(nodes_dir, node_id):
        return None
    root = artifact_dir(nodes_dir, node_id)
    jsonl, plain = root / RECORDS_JSONL, root / RECORDS_JSON
    try:
        if jsonl.is_file():
            records = [loads_strict(line) for line in jsonl.read_text(encoding="utf-8").splitlines() if line.strip()]
        elif plain.is_file():
            data = loads_strict(plain.read_text(encoding="utf-8"))
            records = data if isinstance(data, list) else [data]
        else:
            return None
    except ValueError as exc:
        raise ResultsError(f"unreadable records of node {node_id}: {exc}") from exc
    if not all(isinstance(r, dict) for r in records):
        raise ResultsError(f"records of node {node_id} must be JSON objects")
    return records


_ERROR_STATUSES = st.FAILED | {st.BLOCKED, st.BLOCKED_BY_PARENT}


def _error_record(conn: sqlite3.Connection, nodes_dir: str | Path, node_id: str, node_rows: dict[str, Any]) -> dict[str, Any]:
    """The record of the error row of a failed or blocked node (``simmgr.node_error/1``).

    It names the node, its kind and status, why its last attempt ended, and each parent that has not
    succeeded; ``spec`` is the node's complete spec, so a tool's reader can tell what the node was
    meant to produce (for popstatgensim, which measurement requests it cost).
    """
    last = conn.execute(
        "SELECT exit_reason FROM attempts WHERE node_id = ? AND status NOT IN ('blocked_by_parent', 'claimed_elsewhere') "
        "ORDER BY attempt DESC LIMIT 1", (node_id,)).fetchone()
    unmet = {name: {"node_id": p, "status": node_rows[p]["status"]}
             for name, p in sorted(parents(conn, node_id).items()) if node_rows[p]["status"] != st.SUCCEEDED}
    return {"schema": ERROR_SCHEMA, "node_id": node_id, "kind": node_rows[node_id]["kind"],
            "status": node_rows[node_id]["status"], "reason": (last["exit_reason"] if last else None),
            "parents_not_succeeded": unmet, "spec": read_spec(nodes_dir, node_id)}


def result_rows(
    conn: sqlite3.Connection, nodes_dir: str | Path, expression: str | None = None, sheet: str | None = None, **context: Any
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """The result rows of a selection, and counts of selected nodes that gave none."""
    selection = select(conn, expression, nodes_dir, sheet, **context)
    studies = {r["study_id"]: r for r in rows(
        conn, "SELECT study_id, sheet_id, collection_path, axis_values_json, replicates_json FROM studies")}
    node_rows = {r["id"]: r for r in rows(conn, "SELECT id, kind, status FROM nodes")}
    pairs = sorted((p for p in selection.pairs if p[0] is not None), key=lambda p: (studies[p[0]]["collection_path"], p[0], p[1]))
    local: dict[str, dict[str, str]] = {}
    for r in rows(conn, "SELECT study_id, local_name, node_id FROM study_nodes ORDER BY study_id, local_name"):
        local.setdefault(r["study_id"], {})[r["local_name"]] = r["node_id"]
    stats = {"nodes_selected": len({p[1] for p in selection.pairs}), "nodes_without_artifact": 0, "nodes_without_records": 0,
             "error_rows": 0, "neff_rows": 0}
    cache: dict[str, list | None] = {}
    out = []
    counted: set[str] = set()
    for study_id, node_id in pairs:
        if node_id not in cache:
            cache[node_id] = read_records(nodes_dir, node_id)
        records = cache[node_id]
        if records is None:
            if node_id not in counted:
                counted.add(node_id)
                key = "nodes_without_artifact" if not check_artifact(nodes_dir, node_id) else "nodes_without_records"
                stats[key] += 1
            if node_rows[node_id]["status"] not in _ERROR_STATUSES:
                continue
        study, mapping = studies[study_id], local[study_id]
        base = {
            "schema": RESULT_SCHEMA,
            "sheet_id": study["sheet_id"],
            "study_id": study_id,
            "collection_path": study["collection_path"],
            "axes": json.loads(study["axis_values_json"]),
            "replicates": json.loads(study["replicates_json"]),
            "node_id": node_id,
            "node_kind": node_rows[node_id]["kind"],
            "node_status": node_rows[node_id]["status"],
            "local_names": sorted(k for k, v in mapping.items() if v == node_id),
            "study_nodes": dict(sorted(mapping.items())),
            "parents": parents(conn, node_id),
            "artifact": str(artifact_dir(nodes_dir, node_id)),
        }
        if records is None:
            out.append({**base, "record": _error_record(conn, nodes_dir, node_id, node_rows)})
            stats["error_rows"] += 1
            continue
        for record in records:
            row = {**base, "record": record}
            stats["neff_rows"] += attach_neff(row)
            out.append(row)
    return out, stats


def export_results(
    conn: sqlite3.Connection,
    nodes_dir: str | Path,
    output: str | Path | None,
    expression: str | None = None,
    sheet: str | None = None,
    neff_only: bool = False,
    **context: Any,
) -> dict[str, Any]:
    """Write the rows as JSONL to ``output`` (stdout when None); return counts.

    ``neff_only`` keeps only the rows that carry the standard N_eff record (``row["neff"]``).

    ``context`` (``plans_dir``, ``labels``) is passed to :func:`simmgr.selection.select`.
    """
    out, stats = result_rows(conn, nodes_dir, expression, sheet, **context)
    if neff_only:
        out = [r for r in out if "neff" in r]
    text = "".join(json.dumps(r, sort_keys=True) + "\n" for r in out)
    if output is None:
        print(text, end="")
    else:
        atomic_write_text(output, text)
    return {**stats, "rows": len(out), "studies": len({r["study_id"] for r in out}), "output": None if output is None else str(output)}
