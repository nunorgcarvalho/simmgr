"""Run one node: skip it if complete, refuse it if a parent is missing, claim it, build it.

``run_node`` is the unit of work behind ``simmgr run-node`` and the group runner. It never
touches the registry (workers do not write it); everything it records is in the node
directory: the artifact and its marker, and ``events.jsonl``.

Outcomes (``NodeOutcome.outcome``)
    ``skipped``  the node already has a complete artifact; nothing ran
    ``built``    the tool ran and the artifact was published
    ``blocked``  a parent has no complete artifact; nothing ran
    ``claimed``  another live process holds the node's claim; nothing ran
    ``failed``   the tool raised (``status`` = ``failed_simulator_error``) or its output was
                 invalid (``failed_validation``); no artifact exists and the claim is released
"""

from __future__ import annotations

import shutil
import time
import traceback
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from . import status as st
from .artifacts import (
    AlreadyPublished,
    ArtifactError,
    artifact_digest,
    clean_work_dirs,
    collect_summary,
    is_complete,
    new_work_dir,
    open_artifact,
    publish,
    read_marker,
)
from .claims import DEFAULT_HEARTBEAT_INTERVAL, DEFAULT_STALE_AFTER, try_claim
from .events import EventSink, node_event
from .identity import Node
from .nodestore import claim_path, node_dir, read_node
from .tool import Artifact, RunContext, ToolHandle

SKIPPED, BUILT, BLOCKED, CLAIMED, FAILED = "skipped", "built", "blocked", "claimed", "failed"
OUTCOMES = (SKIPPED, BUILT, BLOCKED, CLAIMED, FAILED)


@dataclass
class NodeOutcome:
    node_id: str
    outcome: str
    kind: str = ""
    status: str | None = None
    reason: str = ""
    elapsed_seconds: float | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """The node has a complete artifact afterwards (it was built or was already there)."""
        return self.outcome in (SKIPPED, BUILT)

    def as_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "kind": self.kind,
            "outcome": self.outcome,
            "status": self.status,
            "reason": self.reason,
            "elapsed_seconds": self.elapsed_seconds,
            **self.detail,
        }


class ParentCache:
    """A small LRU of parents loaded with ``tool.load``, shared by the nodes of one group.

    Reached from a tool as ``ctx.load(artifact)``. Entries are keyed by node id; ``capacity``
    bounds memory (the group runner orders nodes by main parent, so a capacity of one or two
    gives a hit rate near one). A tool without ``load`` gets ``ToolError``.
    """

    def __init__(self, capacity: int = 2):
        if capacity < 0:
            raise ValueError("capacity must be >= 0")
        self.capacity = capacity
        self._items: "OrderedDict[str, Any]" = OrderedDict()
        self.hits = 0
        self.loads = 0

    def get(self, tool: ToolHandle, artifact: Artifact, emit: Callable[..., None] | None = None) -> Any:
        key = artifact.node_id
        if key in self._items:
            self._items.move_to_end(key)
            self.hits += 1
            if emit:
                emit("parent_cache_hit", parent=key)
            return self._items[key]
        value = tool.load(artifact.kind, artifact)
        self.loads += 1
        if emit:
            emit("parent_loaded", parent=key)
        if self.capacity:
            self._items[key] = value
            while len(self._items) > self.capacity:
                self._items.popitem(last=False)
        return value

    def invalidate(self, node_id: str) -> None:
        self._items.pop(node_id, None)

    def __contains__(self, node_id: str) -> bool:
        return node_id in self._items

    def __len__(self) -> int:
        return len(self._items)


def tool_version(tool: ToolHandle) -> str | None:
    """The tool's version description: its ``version`` attribute or method, else ``None``."""
    version = getattr(tool.tool, "version", None)
    if callable(version):
        version = version()
    return None if version is None else str(version)


def run_node(
    nodes_dir: str | Path,
    node_id: str,
    tool: ToolHandle,
    *,
    cache: ParentCache | None = None,
    force: bool = False,
    stale_after: float = DEFAULT_STALE_AFTER,
    heartbeat_interval: float = DEFAULT_HEARTBEAT_INTERVAL,
    sink: EventSink | None = None,
    verify: str = "size",
    context: Mapping[str, Any] | None = None,
) -> NodeOutcome:
    """Bring one node to a complete artifact, exactly once across all processes.

    ``context`` (for example the attempt, plan and group ids of a scheduled run) is added to
    every event this call writes, so the node's log can be joined to its attempt.
    """
    node = read_node(nodes_dir, node_id)
    info = tool.kind(node.kind)  # raises for a kind the tool does not declare
    cache = cache if cache is not None else ParentCache(0)

    extra = dict(context or {})

    def emit(name: str, /, **fields: Any) -> None:
        node_event(nodes_dir, node.id, node.kind, name, sink, **{**extra, **fields})

    def done(outcome: str, **kw: Any) -> NodeOutcome:
        return NodeOutcome(node.id, outcome, node.kind, **kw)

    if not force and is_complete(nodes_dir, node.id, verify):
        emit("skipped", reason="complete")
        return done(SKIPPED, status=st.SUCCEEDED, reason="artifact already complete")

    missing = {name: pid for name, pid in sorted(node.inputs.items()) if not is_complete(nodes_dir, pid, verify)}
    if missing:
        emit("blocked", missing_parents=missing)
        return done(BLOCKED, reason="parents without a complete artifact: " + ", ".join(f"{k}={v}" for k, v in missing.items()),
                    detail={"missing_parents": missing})

    node_dir(nodes_dir, node.id).mkdir(parents=True, exist_ok=True)
    claim = try_claim(claim_path(nodes_dir, node.id), stale_after, heartbeat_interval)
    if claim is None:
        emit("claim_busy")
        return done(CLAIMED, reason="another process holds the claim")
    start = time.time()
    work: Path | None = None
    try:
        emit("claimed", owner=claim.owner)
        if not force and is_complete(nodes_dir, node.id, verify):  # finished while we were claiming
            emit("skipped", reason="complete after claim")
            return done(SKIPPED, status=st.SUCCEEDED, reason="artifact already complete")
        clean_work_dirs(nodes_dir, node.id)
        work = new_work_dir(nodes_dir, node.id, claim.token)
        inputs = {name: open_artifact(nodes_dir, pid, verify) for name, pid in sorted(node.inputs.items())}
        ctx = RunContext(node.id, node.kind, event=emit, load=lambda artifact: cache.get(tool, artifact, emit))
        emit("started", inputs=dict(node.inputs), cost=info.cost)
        try:
            returned = tool.run(node.kind, dict(node.spec), inputs, work, ctx)
            summary = collect_summary(work, returned)
            if not claim.still_held():
                emit("claim_lost", reason="the claim was broken as stale during the build")
                return done(CLAIMED, reason="claim lost during the build; output discarded")
            elapsed = time.time() - start
            marker = publish(
                nodes_dir, node, work, summary,
                tool_name=tool.name, tool_version=tool_version(tool), owner=claim.owner,
                elapsed_seconds=elapsed, replace=force,
                input_digests={pid: artifact_digest(read_marker(nodes_dir, pid)) for pid in sorted(set(node.inputs.values()))},
            )
        except AlreadyPublished as exc:
            emit("skipped", reason=str(exc))
            return done(SKIPPED, status=st.SUCCEEDED, reason=str(exc))
        except ArtifactError as exc:
            emit("failed", status=st.FAILED_VALIDATION, error=str(exc))
            return done(FAILED, status=st.FAILED_VALIDATION, reason=str(exc), elapsed_seconds=time.time() - start)
        except (KeyboardInterrupt, SystemExit) as exc:  # SIGTERM from Slurm (see scheduler.sigterm_as_exit)
            emit("failed", status=st.FAILED_UNKNOWN, error=f"terminated: {type(exc).__name__}({exc})")
            raise  # the finally clause below removes the work directory and releases the claim
        except Exception as exc:  # the tool's own failure
            emit("failed", status=st.FAILED_SIMULATOR_ERROR, error=f"{type(exc).__name__}: {exc}", traceback=traceback.format_exc())
            return done(FAILED, status=st.FAILED_SIMULATOR_ERROR, reason=f"{type(exc).__name__}: {exc}",
                        elapsed_seconds=time.time() - start)
        work = None  # renamed into place
        cache.invalidate(node.id)
        emit("succeeded", elapsed_seconds=elapsed, files=len(marker["files"]), summary=marker["summary"])
        return done(BUILT, status=st.SUCCEEDED, elapsed_seconds=elapsed)
    finally:
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)
        claim.release()
        emit("released")
