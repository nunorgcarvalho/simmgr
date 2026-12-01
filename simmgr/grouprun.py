"""The group runner: run a list of nodes in one process with a cache of loaded parents.

Nodes are ordered so that a node follows any parent that is also in the group, and, within
that constraint, so that nodes with the same main parent are adjacent (affinity); the cache of
loaded parents (:class:`simmgr.noderun.ParentCache`) then loads each parent once for all the
light nodes that use it. The main parent of a node is its parent under the first input name
in sorted order. A failed node does not stop the group: its descendants in the group are
reported ``blocked`` (their parent has no artifact) and the rest run.

Events of every node go to the node's own log; the group's start, finish and per-node results
also go to ``group_log`` when given.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Collection, Mapping, Sequence

from .claims import DEFAULT_HEARTBEAT_INTERVAL, DEFAULT_STALE_AFTER
from .events import json_safe
from .identity import Node
from . import memory
from .logging_utils import append_jsonl
from .nodestore import read_node
from . import status as st
from .noderun import BUILT, FAILED, NodeOutcome, ParentCache, run_node
from .tool import ToolHandle


@dataclass
class GroupResult:
    outcomes: list[NodeOutcome]
    cache_hits: int
    cache_loads: int

    @property
    def ok(self) -> bool:
        return all(o.ok for o in self.outcomes)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for item in self.outcomes:
            out[item.outcome] = out.get(item.outcome, 0) + 1
        return out


def main_parent(node: Node) -> str:
    """The parent under the first input name in sorted order ("" for a node without parents)."""
    return node.inputs[min(node.inputs)] if node.inputs else ""


def order_nodes(nodes: Sequence[Node]) -> list[Node]:
    """Parents before children within the group, then grouped by main parent, then by id."""
    by_id = {n.id: n for n in nodes}
    depth: dict[str, int] = {}

    def level(node: Node) -> int:
        if node.id not in depth:
            depth[node.id] = 0  # cycles cannot occur (ids are content hashes); this only guards recursion
            parents = [by_id[p] for p in node.inputs.values() if p in by_id]
            depth[node.id] = 1 + max((level(p) for p in parents), default=-1)
        return depth[node.id]

    return sorted(by_id.values(), key=lambda n: (level(n), main_parent(n), n.id))


def run_group(
    nodes_dir: str | Path,
    node_ids: Sequence[str],
    tool: ToolHandle,
    *,
    cache_size: int = 2,
    force: bool | Collection[str] = False,
    stale_after: float = DEFAULT_STALE_AFTER,
    heartbeat_interval: float = DEFAULT_HEARTBEAT_INTERVAL,
    group_log: str | Path | None = None,
    verify: str = "size",
    context: Mapping[str, Mapping[str, Any]] | None = None,
    group_fields: Mapping[str, Any] | None = None,
) -> GroupResult:
    """Run ``node_ids`` in one process. ``force`` is a flag for all nodes or the set of ids to
    rebuild. ``context`` maps a node id to fields added to its events and to its lines in the
    group log (the scheduler passes the attempt id); ``group_fields`` go on every group-log line.
    """
    nodes = order_nodes([read_node(nodes_dir, nid) for nid in dict.fromkeys(node_ids)])
    forced = (lambda nid: bool(force)) if isinstance(force, bool) else (lambda nid, f=frozenset(force): nid in f)
    context = context or {}
    common = dict(group_fields or {})
    cache = ParentCache(cache_size)

    def log(event: str, **fields: Any) -> None:
        if group_log is not None:
            append_jsonl(group_log, {"event": event, **{k: json_safe(v) for k, v in {**common, **fields}.items()}})

    log("group_started", nodes=[n.id for n in nodes])
    outcomes = []
    for node in nodes:
        extra = dict(context.get(node.id, {}))
        log("group_node_started", node_id=node.id, kind=node.kind, **extra)
        reset = memory.reset_peak()
        try:
            outcome = run_node(nodes_dir, node.id, tool, cache=cache, force=forced(node.id), stale_after=stale_after,
                               heartbeat_interval=heartbeat_interval, verify=verify, context=extra)
        except (KeyboardInterrupt, SystemExit) as exc:
            # the process was told to stop (SIGTERM at the time limit or on preemption): say so in
            # the log, with the signal as the exit code, so collect can name the Slurm cause
            code = exc.code if isinstance(exc, SystemExit) and isinstance(exc.code, int) else 130
            terminated = NodeOutcome(node.id, FAILED, node.kind, status=st.FAILED_UNKNOWN,
                                     reason=f"terminated ({type(exc).__name__}, exit code {code})", detail={"exit_code": -(code - 128) if code > 128 else code})
            log("group_node_finished", **{**terminated.as_dict(), **extra})
            log("group_terminated", remaining=[n.id for n in nodes[len(outcomes) + 1:]])
            raise
        outcomes.append(outcome)
        peak = {}
        if outcome.outcome in (BUILT, FAILED):  # the others ran nothing, so their peak says nothing
            peak = {"peak_rss_gb": memory.peak_rss_gb(), "peak_rss_reset": reset}
        log("group_node_finished", **{**outcome.as_dict(), **extra, **peak})
    result = GroupResult(outcomes, cache.hits, cache.loads)
    log("group_finished", counts=result.counts(), cache_hits=cache.hits, cache_loads=cache.loads)
    return result
