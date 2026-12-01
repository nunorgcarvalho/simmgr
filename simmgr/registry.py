"""The registry: SQLite access, written only by the controller (schema 3, see registry_schema).

Functions here take an open connection and never open transactions themselves except where
noted; callers wrap related writes in :func:`transaction`.
"""

from __future__ import annotations

import json
import sqlite3
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from . import __version__
from . import status as st
from .canonical import canonical_json
from .identity import Node
from .migrations import create_schema, ensure_current
from .time_utils import utc_now


class IdentityConflict(RuntimeError):
    """A node id is already registered with different content or a different tool."""


def connect(path: str | Path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    ensure_current(conn)
    return conn


def connect_readonly(path: str | Path) -> sqlite3.Connection:
    """Open a registry that must not change: SQLite's read-only mode, no migration, no directory created.

    For the dashboard and the dry run of collect. The connection cannot write (any attempt raises),
    waits at most the busy timeout for a writer, and refuses a registry that is not at the current
    schema (an older one would need a migration, which is a write).
    """
    from urllib.parse import quote

    from .migrations import RegistryVersionError, current_version
    from .registry_schema import SCHEMA_VERSION

    resolved = Path(path).resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"no registry at {resolved}")
    conn = sqlite3.connect(f"file:{quote(str(resolved))}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA query_only = ON")
    version = current_version(conn)
    if version != SCHEMA_VERSION:
        conn.close()
        raise RegistryVersionError(f"registry schema {version} is not the current schema {SCHEMA_VERSION}; run a simmgr command on the project to migrate it")
    return conn


def initialize(path: str | Path) -> None:
    with connect(path) as conn:
        if conn.execute("PRAGMA user_version").fetchone()[0] == 0:
            create_schema(conn)
        now = utc_now()
        for key, value in {"created_at": now, "updated_at": now, "simmgr_version": __version__}.items():
            conn.execute("INSERT OR IGNORE INTO registry_metadata(key, value) VALUES (?, ?)", (key, value))
        conn.commit()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
    except Exception:
        conn.rollback()
        raise
    else:
        conn.commit()


def rows(conn: sqlite3.Connection, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]


def row(conn: sqlite3.Connection, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
    value = conn.execute(sql, tuple(params)).fetchone()
    return dict(value) if value is not None else None


def update_metadata(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO registry_metadata(key, value) VALUES ('updated_at', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (utc_now(),),
    )
    conn.execute(
        "INSERT INTO registry_metadata(key, value) VALUES ('simmgr_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (__version__,),
    )


# --- nodes and edges ---------------------------------------------------------------


def add_nodes(conn: sqlite3.Connection, tool: str, nodes: Iterable[Node], now: str | None = None) -> list[str]:
    """Register nodes (parents before children) and return the ids that were new.

    Idempotent: a node that is already registered with the same digest and tool is left as is.
    The same id with another digest or another tool raises :class:`IdentityConflict`.
    Every parent must be registered already or appear earlier in ``nodes``.
    """
    now = now or utc_now()
    new: list[str] = []
    for node in nodes:
        existing = row(conn, "SELECT digest, tool FROM nodes WHERE id = ?", (node.id,))
        if existing is not None:
            if existing["digest"] != node.digest or existing["tool"] != tool:
                raise IdentityConflict(
                    f"node {node.id} is already registered with another digest or tool "
                    f"(tool {existing['tool']!r} vs {tool!r}); schema strings must be namespaced by tool"
                )
            continue
        for input_name, parent in node.inputs.items():
            if row(conn, "SELECT 1 AS present FROM nodes WHERE id = ?", (parent,)) is None:
                raise KeyError(f"node {node.id}: input {input_name!r} names unregistered parent {parent}")
        conn.execute(
            """
            INSERT INTO nodes(id, digest, kind, tool, schema, behavior, status, first_seen_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (node.id, node.digest, node.kind, tool, node.schema, node.behavior, st.WAITING, now, now),
        )
        for input_name, parent in sorted(node.inputs.items()):
            conn.execute("INSERT INTO edges(child, input_name, parent) VALUES (?, ?, ?)", (node.id, input_name, parent))
        new.append(node.id)
    if new:
        refresh_statuses(conn, new)
    return new


def get_node_row(conn: sqlite3.Connection, node_id: str) -> dict[str, Any] | None:
    found = row(conn, "SELECT * FROM nodes WHERE id = ?", (node_id,))
    if found is not None:
        found["inputs"] = parents(conn, node_id)
    return found


def list_nodes(conn: sqlite3.Connection, kind: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
    clauses, params = [], []
    if kind is not None:
        clauses.append("kind = ?")
        params.append(kind)
    data = rows(conn, "SELECT * FROM nodes" + (" WHERE " + " AND ".join(clauses) if clauses else "") + " ORDER BY id", params)
    if status is not None:
        data = [r for r in data if st.matches(r["status"], status)]
    return data


def parents(conn: sqlite3.Connection, node_id: str) -> dict[str, str]:
    return {r["input_name"]: r["parent"] for r in conn.execute("SELECT input_name, parent FROM edges WHERE child = ?", (node_id,))}


def children(conn: sqlite3.Connection, node_id: str) -> list[str]:
    return [r["child"] for r in conn.execute("SELECT DISTINCT child FROM edges WHERE parent = ? ORDER BY child", (node_id,))]


def _closure(conn: sqlite3.Connection, start: Iterable[str], direction: str) -> list[str]:
    column, other = ("child", "parent") if direction == "up" else ("parent", "child")
    seen: dict[str, None] = {}
    queue = deque(start)
    while queue:
        current = queue.popleft()
        for r in conn.execute(f"SELECT DISTINCT {other} AS n FROM edges WHERE {column} = ? ORDER BY n", (current,)):
            if r["n"] not in seen:
                seen[r["n"]] = None
                queue.append(r["n"])
    return list(seen)


def ancestors(conn: sqlite3.Connection, node_id: str) -> list[str]:
    """Every node ``node_id`` depends on, transitively (not including itself)."""
    return _closure(conn, [node_id], "up")


def descendants(conn: sqlite3.Connection, node_id: str) -> list[str]:
    """Every node that depends on ``node_id``, transitively (not including itself)."""
    return _closure(conn, [node_id], "down")


# --- status roll-up -----------------------------------------------------------------


def refresh_node_summary(conn: sqlite3.Connection, node_id: str) -> bool:
    """Recompute one node's attempt roll-up and derived status; True if the status changed."""
    attempts = rows(conn, "SELECT * FROM attempts WHERE node_id = ? ORDER BY attempt", (node_id,))
    parent_statuses = [
        r["status"]
        for r in conn.execute("SELECT n.status FROM edges e JOIN nodes n ON n.id = e.parent WHERE e.child = ?", (node_id,))
    ]
    previous = row(conn, "SELECT status, artifact_path FROM nodes WHERE id = ?", (node_id,))
    complete = previous is not None and previous["artifact_path"] is not None
    status = st.derive_node_status([a["status"] for a in attempts], parent_statuses, artifact_complete=complete)
    successes = [a for a in attempts if a["status"] == st.SUCCEEDED]
    best = successes[-1] if successes else (attempts[-1] if attempts else None)
    conn.execute(
        "UPDATE nodes SET status = ?, attempt_count = ?, best_attempt_id = ?, updated_at = ? WHERE id = ?",
        (status, len(attempts), best["attempt_id"] if best else None, utc_now(), node_id),
    )
    return previous is None or previous["status"] != status


def record_artifact(conn: sqlite3.Connection, node_id: str, artifact_path: str | None, summary: Mapping[str, Any] | None = None) -> None:
    """Record (or, with ``None``, forget) a node's complete artifact; the caller refreshes statuses.

    The controller calls this when it sees a completion marker, whatever process made it; a
    recorded artifact makes the node ``succeeded`` (see :func:`simmgr.status.derive_node_status`).
    """
    conn.execute(
        "UPDATE nodes SET artifact_path = ?, summary_json = ?, updated_at = ? WHERE id = ?",
        (artifact_path, canonical_json(dict(summary)) if summary is not None else None, utc_now(), node_id),
    )


def refresh_statuses(conn: sqlite3.Connection, node_ids: Iterable[str]) -> None:
    """Recompute the given nodes and, wherever a status changed, their children, to a fixed point.

    This is how readiness and blocking propagate: the status of a node with no attempt depends
    on its parents' statuses.
    """
    queue = deque(dict.fromkeys(node_ids))
    while queue:
        current = queue.popleft()
        if refresh_node_summary(conn, current):
            queue.extend(children(conn, current))


# --- sheets, studies and their nodes ---------------------------------------------------


def add_sheet(
    conn: sqlite3.Connection,
    sheet_id: str,
    tool: str,
    sheet: Mapping[str, Any],
    name: str | None = None,
    source_path: str | None = None,
    now: str | None = None,
) -> bool:
    """Register a sheet as written (stored as canonical JSON). Returns True if it was new."""
    cur = conn.execute(
        "INSERT OR IGNORE INTO sheets(sheet_id, tool, name, source_path, sheet_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (sheet_id, tool, name, source_path, canonical_json(dict(sheet)), now or utc_now()),
    )
    return cur.rowcount == 1


def add_study(
    conn: sqlite3.Connection,
    study_id: str,
    sheet_id: str,
    collection_path: str,
    axis_values: Mapping[str, Any],
    replicates: Mapping[str, Any],
    spec_digest: str,
    study_nodes: Mapping[str, str],
    now: str | None = None,
) -> bool:
    """Register one expanded study and the nodes (by role name) it uses. Returns True if it was new."""
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO studies(study_id, sheet_id, collection_path, axis_values_json, replicates_json, spec_digest, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (study_id, sheet_id, collection_path, canonical_json(dict(axis_values)), canonical_json(dict(replicates)), spec_digest, now or utc_now()),
    )
    for local_name, node_id in study_nodes.items():
        conn.execute(
            "INSERT OR IGNORE INTO study_nodes(study_id, local_name, node_id) VALUES (?, ?, ?)",
            (study_id, local_name, node_id),
        )
    return cur.rowcount == 1


def study_node_ids(conn: sqlite3.Connection, study_id: str) -> dict[str, str]:
    return {r["local_name"]: r["node_id"] for r in conn.execute("SELECT local_name, node_id FROM study_nodes WHERE study_id = ?", (study_id,))}


def get_study(conn: sqlite3.Connection, study_id: str) -> dict[str, Any] | None:
    found = row(conn, "SELECT * FROM studies WHERE study_id = ?", (study_id,))
    if found is None:
        return None
    found["axis_values"] = json.loads(found.pop("axis_values_json"))
    found["replicates"] = json.loads(found.pop("replicates_json"))
    found["nodes"] = study_node_ids(conn, study_id)
    return found
