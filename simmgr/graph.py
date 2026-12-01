"""From a study to a graph of content-addressed nodes.

``plan_study`` is the seam that sheets (S2) call for every expanded study: it asks the
tool to complete the study, asks it to plan the nodes, checks the plan, and computes every
node's identity bottom-up. Nothing here touches the registry or the file system.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

from .canonical import canonical_digest
from .identity import Node, make_node
from .tool import NodeRequest, ToolError, ToolHandle


@dataclass(frozen=True)
class StudyPlan:
    """The outcome of planning one study.

    ``complete`` is the complete spec; ``spec_digest`` is the sha256 of its canonical JSON;
    ``nodes`` are the distinct nodes in topological order (parents first); ``by_local``
    maps each request's local name to its node id (two requests that are identical
    collapse onto one node, which is what content addressing is for).
    """

    complete: dict
    spec_digest: str
    nodes: tuple[Node, ...]
    by_local: Mapping[str, str]


def plan_study(tool: ToolHandle, study: dict, check_idempotent: bool = True) -> StudyPlan:
    complete = tool.complete(study)
    if check_idempotent and tool.complete(complete) != complete:
        raise ToolError(f"tool {tool.name!r}: complete() is not idempotent (complete(complete(x)) != complete(x))")
    nodes, by_local = build_nodes(tool, tool.plan(complete))
    return StudyPlan(complete=complete, spec_digest=canonical_digest(complete), nodes=nodes, by_local=by_local)


def build_nodes(tool: ToolHandle, requests: Sequence[NodeRequest]) -> tuple[tuple[Node, ...], dict[str, str]]:
    """Validate requests and compute identities bottom-up."""
    by_name: dict[str, NodeRequest] = {}
    for request in requests:
        if request.local_name in by_name:
            raise ToolError(f"tool {tool.name!r}: duplicate local node name {request.local_name!r}")
        by_name[request.local_name] = request
    for request in requests:
        tool.kind(request.kind)
        for input_name, parent in request.inputs.items():
            if parent not in by_name:
                raise ToolError(
                    f"tool {tool.name!r}: node {request.local_name!r} input {input_name!r} "
                    f"names unknown node {parent!r}"
                )

    nodes: dict[str, Node] = {}  # keyed by node id, in insertion (topological) order
    by_local: dict[str, str] = {}
    state: dict[str, int] = {}  # 1 = in progress, 2 = done

    def visit(name: str, trail: tuple[str, ...]) -> str:
        if state.get(name) == 2:
            return by_local[name]
        if state.get(name) == 1:
            raise ToolError(f"tool {tool.name!r}: the planned nodes contain a cycle: {' -> '.join(trail + (name,))}")
        state[name] = 1
        request = by_name[name]
        parent_ids = {key: visit(parent, trail + (name,)) for key, parent in sorted(request.inputs.items())}
        info = tool.kind(request.kind)
        node = make_node(request.kind, info.schema, info.behavior, request.spec, parent_ids)
        existing = nodes.setdefault(node.id, node)
        if existing.digest != node.digest:
            raise ToolError(f"node id collision on {node.id}; widen identity.ID_LENGTH")
        by_local[name] = node.id
        state[name] = 2
        return node.id

    for request in requests:
        visit(request.local_name, ())
    return tuple(nodes.values()), by_local
