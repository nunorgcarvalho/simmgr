"""Node identity (integration design, section 2.4).

A node is identified by the sha256 of the canonical JSON of::

    {"kind": ..., "schema": ..., "behavior": ..., "spec": ..., "inputs": {name: parent id}}

where ``spec`` is the part of a complete spec this node needs and ``inputs`` maps each
input name to the id of the parent node. The first 16 hexadecimal digits are the node id
(the displayed and stored id); the full digest is kept beside it so a truncation collision
is detected instead of silently merging two nodes. Consequences, all tested:

* key order never matters;
* any change to a spec field, to the behavior version, to the schema, to the kind, or to a
  parent's identity changes the id (and so, transitively, every descendant's id);
* the name of the tool and the git description of the tool are not part of identity, so
  schema strings must be namespaced by the tool (``psgs.population/1``) and ordinary
  commits do not invalidate stored nodes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping

from .canonical import canonical_digest

ID_LENGTH = 16
_ID_RE = re.compile(r"^[0-9a-f]{%d}$" % ID_LENGTH)


def is_node_id(value: Any) -> bool:
    return isinstance(value, str) and _ID_RE.match(value) is not None


@dataclass(frozen=True)
class Node:
    """One content-addressed node: its identity and exactly what the identity covers."""

    id: str
    digest: str
    kind: str
    schema: str
    behavior: int
    spec: Mapping[str, Any] = field(compare=False)
    inputs: Mapping[str, str] = field(default_factory=dict, compare=False)

    def identity_payload(self) -> dict[str, Any]:
        return identity_payload(self.kind, self.schema, self.behavior, self.spec, self.inputs)

    def to_dict(self) -> dict[str, Any]:
        """The self-describing form written to ``nodes/<id>/spec.json``."""
        return {"id": self.id, **self.identity_payload()}


def identity_payload(
    kind: str, schema: str, behavior: int, spec: Mapping[str, Any], inputs: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """Validate the five identity fields and return the dict that is hashed."""
    for name, value in (("kind", kind), ("schema", schema)):
        if not isinstance(value, str) or not value:
            raise ValueError(f"node {name} must be a non-empty string, got {value!r}")
    if isinstance(behavior, bool) or not isinstance(behavior, int) or behavior < 0:
        raise ValueError(f"node behavior must be a non-negative integer, got {behavior!r}")
    if not isinstance(spec, Mapping):
        raise TypeError(f"node spec must be a mapping, got {type(spec).__name__}")
    inputs = dict(inputs or {})
    for name, parent in inputs.items():
        if not isinstance(name, str) or not name:
            raise ValueError(f"input names must be non-empty strings, got {name!r}")
        if not is_node_id(parent):
            raise ValueError(f"input {name!r} must name a parent node id ({ID_LENGTH} hex digits), got {parent!r}")
    return {"kind": kind, "schema": schema, "behavior": behavior, "spec": dict(spec), "inputs": inputs}


def node_digest(
    kind: str, schema: str, behavior: int, spec: Mapping[str, Any], inputs: Mapping[str, str] | None = None
) -> str:
    return canonical_digest(identity_payload(kind, schema, behavior, spec, inputs))


def node_id(
    kind: str, schema: str, behavior: int, spec: Mapping[str, Any], inputs: Mapping[str, str] | None = None
) -> str:
    return node_digest(kind, schema, behavior, spec, inputs)[:ID_LENGTH]


def make_node(
    kind: str, schema: str, behavior: int, spec: Mapping[str, Any], inputs: Mapping[str, str] | None = None
) -> Node:
    digest = node_digest(kind, schema, behavior, spec, inputs)
    return Node(
        id=digest[:ID_LENGTH],
        digest=digest,
        kind=kind,
        schema=schema,
        behavior=behavior,
        spec=dict(spec),
        inputs=dict(inputs or {}),
    )


def node_from_dict(data: Mapping[str, Any]) -> Node:
    """Rebuild a node from its ``to_dict`` form, checking that the stored id is the identity."""
    node = make_node(data["kind"], data["schema"], data["behavior"], data["spec"], data.get("inputs") or {})
    if data.get("id") != node.id:
        raise ValueError(f"stored node id {data.get('id')!r} does not match its content (identity {node.id})")
    return node
