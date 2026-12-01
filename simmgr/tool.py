"""The tool protocol: what a simulator-like tool implements (integration design, section 6.2).

simmgr knows a tool only through this interface. A tool is named in a sheet as
``module:object`` and is matched *structurally*: it never imports simmgr, so the values
it returns may be plain dicts or any object with the right attributes. :class:`ToolHandle`
is the one place where a tool is validated and its answers are coerced into the typed
records below; the rest of simmgr talks to the handle.

Required of a tool
    ``name``                                   a short string
    ``kinds() -> {kind: KindInfo-like}``       the node kinds it can run
    ``complete(study) -> study``               validate and fill every default; idempotent
    ``plan(study) -> [NodeRequest-like]``      split a complete study into nodes
    ``run(kind, spec, inputs, out, ctx)``      write the artifact into the directory ``out``

Optional
    ``load(kind, artifact) -> object``         keep a parent in memory between nodes
    ``features(kind, spec) -> {name: float}``  numeric inputs of the resource model

``KindInfo-like`` means a mapping or an object with the attributes ``schema``,
``behavior``, ``cost``, ``packing`` and ``replicate_path`` (the last four optional with
the defaults of :class:`KindInfo`). ``NodeRequest-like`` means a mapping or an object
with ``local_name``, ``kind``, ``spec`` and ``inputs``.

What simmgr hands to ``run``: an :class:`Artifact` for each input (``node_id``, ``kind``,
``path``, ``summary``) and a :class:`RunContext` (``node_id``, ``kind``, ``event``, ``load``).
A tool may rely on exactly those attributes. ``ctx.load(artifact)`` returns what the tool's own
``load`` gives for that input, through the group runner's cache of loaded parents; the returned
object is shared between nodes of a group, so a tool must treat it as read-only.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable

from .canonical import check_canonical

COSTS = ("light", "heavy")
PACKINGS = ("group", "one_per_job")


class ToolError(ValueError):
    """A tool does not satisfy the protocol, or returned something malformed."""


@dataclass(frozen=True)
class KindInfo:
    """What the tool declares about one node kind."""

    schema: str
    behavior: int
    cost: str = "light"
    packing: str = "group"
    replicate_path: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.schema, str) or not self.schema:
            raise ToolError(f"KindInfo.schema must be a non-empty string, got {self.schema!r}")
        if isinstance(self.behavior, bool) or not isinstance(self.behavior, int) or self.behavior < 0:
            raise ToolError(f"KindInfo.behavior must be a non-negative integer, got {self.behavior!r}")
        if self.cost not in COSTS:
            raise ToolError(f"KindInfo.cost must be one of {COSTS}, got {self.cost!r}")
        if self.packing not in PACKINGS:
            raise ToolError(f"KindInfo.packing must be one of {PACKINGS}, got {self.packing!r}")
        if self.replicate_path is not None and not isinstance(self.replicate_path, str):
            raise ToolError(f"KindInfo.replicate_path must be a string or None, got {self.replicate_path!r}")

    @classmethod
    def coerce(cls, value: Any) -> "KindInfo":
        if isinstance(value, cls):
            return value
        return cls(**_fields(value, required=("schema", "behavior"), optional=("cost", "packing", "replicate_path"), what="KindInfo"))


@dataclass(frozen=True)
class NodeRequest:
    """One node a study needs: ``inputs`` maps an input name to another request's ``local_name``."""

    local_name: str
    kind: str
    spec: Mapping[str, Any]
    inputs: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.local_name, str) or not self.local_name:
            raise ToolError(f"NodeRequest.local_name must be a non-empty string, got {self.local_name!r}")
        if not isinstance(self.kind, str) or not self.kind:
            raise ToolError(f"NodeRequest {self.local_name!r}: kind must be a non-empty string")
        if not isinstance(self.spec, Mapping):
            raise ToolError(f"NodeRequest {self.local_name!r}: spec must be a mapping")
        try:
            check_canonical(dict(self.spec))
        except (TypeError, ValueError) as exc:
            raise ToolError(f"NodeRequest {self.local_name!r}: spec is not canonical JSON: {exc}") from exc
        inputs = dict(self.inputs or {})
        for name, parent in inputs.items():
            if not isinstance(name, str) or not name or not isinstance(parent, str) or not parent:
                raise ToolError(f"NodeRequest {self.local_name!r}: inputs must map names to local names, got {inputs!r}")
        object.__setattr__(self, "inputs", inputs)

    @classmethod
    def coerce(cls, value: Any) -> "NodeRequest":
        if isinstance(value, cls):
            return value
        return cls(**_fields(value, required=("local_name", "kind", "spec"), optional=("inputs",), what="NodeRequest"))


@dataclass(frozen=True)
class Artifact:
    """A completed node's directory, as handed to a tool."""

    node_id: str
    kind: str
    path: Path
    summary: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class RunContext:
    """What a running node may use: its identity and an event sink (``event(name, **fields)``)."""

    node_id: str
    kind: str
    event: Callable[..., None] = lambda name, /, **fields: None
    load: Callable[[Artifact], Any] = field(default=lambda artifact: _no_loader(artifact))


def _no_loader(artifact: Artifact) -> Any:
    raise ToolError(f"no loader is available for the artifact of node {artifact.node_id}")


@runtime_checkable
class Tool(Protocol):
    """The structural interface; ``isinstance(x, Tool)`` checks presence of the required members."""

    name: str

    def kinds(self) -> Mapping[str, Any]: ...

    def complete(self, study: dict) -> dict: ...

    def plan(self, study: dict) -> Sequence[Any]: ...

    def run(self, kind: str, spec: dict, inputs: Mapping[str, Artifact], out: Path, ctx: RunContext) -> None: ...


class ToolHandle:
    """A validated tool: ``kinds`` coerced once, ``plan`` returning :class:`NodeRequest` records."""

    def __init__(self, tool: Any):
        missing = [m for m in ("kinds", "complete", "plan", "run") if not callable(getattr(tool, m, None))]
        if missing or not isinstance(getattr(tool, "name", None), str) or not tool.name:
            problems = [f"method {m}()" for m in missing]
            if not isinstance(getattr(tool, "name", None), str) or not tool.name:
                problems.append("a non-empty string attribute `name`")
            raise ToolError(f"{tool!r} does not implement the simmgr tool protocol; missing " + ", ".join(problems))
        self.tool = tool
        self.name: str = tool.name
        raw = tool.kinds()
        if not isinstance(raw, Mapping) or not raw:
            raise ToolError(f"tool {self.name!r}: kinds() must return a non-empty mapping of kind -> KindInfo")
        self.kinds: dict[str, KindInfo] = {}
        for kind, info in raw.items():
            if not isinstance(kind, str) or not kind:
                raise ToolError(f"tool {self.name!r}: kind names must be non-empty strings, got {kind!r}")
            self.kinds[kind] = KindInfo.coerce(info)

    @property
    def can_load(self) -> bool:
        return callable(getattr(self.tool, "load", None))

    @property
    def has_features(self) -> bool:
        return callable(getattr(self.tool, "features", None))

    def kind(self, kind: str) -> KindInfo:
        try:
            return self.kinds[kind]
        except KeyError:
            raise ToolError(f"tool {self.name!r} declares no node kind {kind!r} (it declares {sorted(self.kinds)})") from None

    def complete(self, study: dict) -> dict:
        out = self.tool.complete(study)
        if not isinstance(out, dict):
            raise ToolError(f"tool {self.name!r}: complete() must return a dict, got {type(out).__name__}")
        return out

    def plan(self, study: dict) -> list[NodeRequest]:
        return [NodeRequest.coerce(item) for item in self.tool.plan(study)]

    def run(self, kind: str, spec: dict, inputs: Mapping[str, Artifact], out: Path, ctx: RunContext) -> Any:
        """Run the tool; the return value (``None``, or a summary mapping) is passed through."""
        self.kind(kind)
        return self.tool.run(kind, spec, inputs, out, ctx)

    def load(self, kind: str, artifact: Artifact) -> Any:
        if not self.can_load:
            raise ToolError(f"tool {self.name!r} has no load()")
        return self.tool.load(kind, artifact)

    def features(self, kind: str, spec: dict) -> dict[str, float]:
        """Numeric resource-model inputs for a node; empty when the tool declares none."""
        if not self.has_features:
            return {}
        out = self.tool.features(kind, spec)
        return {str(k): float(v) for k, v in dict(out).items()}


def resolve_tool(reference: str) -> ToolHandle:
    """Resolve ``module:object`` (the object may be dotted; a class is instantiated with no arguments)."""
    module_name, sep, attr = reference.partition(":")
    if not sep or not module_name or not attr:
        raise ToolError(f"a tool reference must look like 'module:object', got {reference!r}")
    obj: Any = importlib.import_module(module_name)
    for part in attr.split("."):
        try:
            obj = getattr(obj, part)
        except AttributeError:
            raise ToolError(f"module {module_name!r} has no attribute path {attr!r}") from None
    if isinstance(obj, type):
        obj = obj()
    return ToolHandle(obj)


def _fields(value: Any, required: tuple[str, ...], optional: tuple[str, ...], what: str) -> dict[str, Any]:
    getter: Callable[[str, Any], Any]
    if isinstance(value, Mapping):
        unknown = set(value) - set(required) - set(optional)
        if unknown:
            raise ToolError(f"{what}: unknown fields {sorted(unknown)}")
        getter = value.get
    else:
        getter = lambda name, default: getattr(value, name, default)  # noqa: E731
    sentinel = object()
    out: dict[str, Any] = {}
    for name in required:
        item = getter(name, sentinel)
        if item is sentinel:
            raise ToolError(f"{what}: missing required field {name!r} in {value!r}")
        out[name] = item
    for name in optional:
        item = getter(name, sentinel)
        if item is not sentinel:
            out[name] = item
    return out
