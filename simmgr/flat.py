"""Flat runs on the node graph: the old one-script-per-run pipeline, expressed as nodes.

A flat run is a node of kind ``run`` with no parents whose spec is ``{"params": {...},
"replicate": k}``. This module exists only so the manifest / plan / submit / collect
pipeline keeps working on registry schema 3 until the scheduler (S4), status collection
(S5) and the subprocess tool (S7) replace it; it is not part of the tool protocol.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .canonical import canonical_json
from .config import configured_path
from .identity import Node, make_node
from .ids import stable_hash
from .nodestore import read_spec
from .registry import rows

FLAT_TOOL = "simmgr.flat"
FLAT_KIND = "run"
FLAT_SCHEMA = "simmgr.flat/1"
FLAT_BEHAVIOR = 1


def flat_node(params: dict[str, Any], replicate: int) -> Node:
    return make_node(FLAT_KIND, FLAT_SCHEMA, FLAT_BEHAVIOR, {"params": params, "replicate": int(replicate)})


def param_set_id(params: dict[str, Any]) -> str:
    """Runs that differ only in replicate share this id (what the pilot sampler groups by)."""
    return stable_hash(canonical_json(params))


def flat_run_rows(conn, config: dict[str, Any]) -> list[dict[str, Any]]:
    """One dict per flat run: node id as ``node_id``, status, attempt roll-up and the spec's params."""
    data = rows(
        conn,
        """
        SELECT n.id AS node_id, n.status, n.attempt_count, n.best_attempt_id, n.first_seen_at, n.updated_at,
               (SELECT MIN(s.sheet_id) FROM study_nodes sn JOIN studies s USING(study_id) WHERE sn.node_id = n.id) AS first_manifest_id,
               (SELECT MAX(s.sheet_id) FROM study_nodes sn JOIN studies s USING(study_id) WHERE sn.node_id = n.id) AS last_manifest_id
        FROM nodes n WHERE n.tool = ? AND n.kind = ?
        ORDER BY n.id
        """,
        (FLAT_TOOL, FLAT_KIND),
    )
    nodes_dir = configured_path(config, "nodes_dir")
    out = []
    for item in data:
        spec = read_spec(nodes_dir, item["node_id"])
        item["param_set_id"] = param_set_id(spec["params"])
        item["replicate"] = spec["replicate"]
        item["params_json"] = canonical_json(spec["params"])
        out.append(item)
    return out


def attach_params(config: dict[str, Any], data: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add ``params_json`` (read from each row's node spec) to rows that carry a ``node_id``."""
    nodes_dir = Path(configured_path(config, "nodes_dir"))
    cache: dict[str, str] = {}
    for item in data:
        node_id = item["node_id"]
        if node_id not in cache:
            cache[node_id] = canonical_json(read_spec(nodes_dir, node_id)["params"])
        item["params_json"] = cache[node_id]
    return data
