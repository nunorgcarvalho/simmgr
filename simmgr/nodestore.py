"""Where a node's complete spec lives: ``<nodes_dir>/<id>/spec.json``.

The file is self-describing (id, kind, schema, behavior, spec, inputs), so a node's
identity can be re-verified from the file alone; reading one recomputes the identity and
refuses a file whose content does not match its name. The artifact, logs and completion
marker of a node live in the same directory; ``artifacts.py`` and ``claims.py`` own those.

Layout of one node directory::

    nodes/<id>/
        spec.json         identity and complete spec (this module)
        artifact/         the tool's output; ``artifact/artifact.json`` is the completion marker
        events.jsonl      append-only events of every attempt on this node
        claim/            exists only while some process is building the node
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterable

from .atomic_io import atomic_write_json
from .canonical import loads_strict
from .identity import Node, node_from_dict
from .registry import add_nodes, transaction

SPEC_FILE = "spec.json"
ARTIFACT_DIR = "artifact"
MARKER_FILE = "artifact.json"
EVENTS_FILE = "events.jsonl"
CLAIM_DIR = "claim"


def node_dir(nodes_dir: str | Path, node_id: str) -> Path:
    return Path(nodes_dir) / node_id


def spec_path(nodes_dir: str | Path, node_id: str) -> Path:
    return node_dir(nodes_dir, node_id) / SPEC_FILE


def artifact_dir(nodes_dir: str | Path, node_id: str) -> Path:
    return node_dir(nodes_dir, node_id) / ARTIFACT_DIR


def marker_path(nodes_dir: str | Path, node_id: str) -> Path:
    return artifact_dir(nodes_dir, node_id) / MARKER_FILE


def events_path(nodes_dir: str | Path, node_id: str) -> Path:
    return node_dir(nodes_dir, node_id) / EVENTS_FILE


def claim_path(nodes_dir: str | Path, node_id: str) -> Path:
    return node_dir(nodes_dir, node_id) / CLAIM_DIR


def write_node(nodes_dir: str | Path, node: Node) -> Path:
    """Write ``spec.json`` atomically (a no-op when the identical file is already there)."""
    path = spec_path(nodes_dir, node.id)
    if path.exists():
        existing = read_node(nodes_dir, node.id)
        if existing.digest != node.digest:
            raise ValueError(f"{path} holds a different node than {node.id}")
        return path
    atomic_write_json(path, node.to_dict())
    return path


def read_node(nodes_dir: str | Path, node_id: str) -> Node:
    """Read a node's ``spec.json`` and verify that its content is the identity it is stored under."""
    path = spec_path(nodes_dir, node_id)
    try:
        data = loads_strict(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise FileNotFoundError(f"no spec for node {node_id} at {path}") from None
    node = node_from_dict(data)
    if node.id != node_id:
        raise ValueError(f"{path} holds node {node.id}, not {node_id}")
    return node


def read_spec(nodes_dir: str | Path, node_id: str) -> dict:
    return dict(read_node(nodes_dir, node_id).spec)


def store_nodes(conn: sqlite3.Connection, nodes_dir: str | Path, tool: str, nodes: Iterable[Node]) -> list[str]:
    """Write the spec files, then register the nodes in one transaction; return the new ids.

    Files first: a crash between the two leaves harmless spec files that the next call reuses.
    """
    nodes = list(nodes)
    for node in nodes:
        write_node(nodes_dir, node)
    with transaction(conn):
        return add_nodes(conn, tool, nodes)
