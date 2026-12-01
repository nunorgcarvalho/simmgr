"""Sheets: how a user writes many studies compactly, and how they are expanded.

A sheet (integration design, section 6.3) is a plain mapping::

    schema: simmgr.sheet/1
    tool: package.module:tool            # see simmgr.tool.resolve_tool
    project_seed: 1                      # optional; written at project_seed_path
    project_seed_path: population.seed.project
    base: {...}                          # a study, partial: only what the user cares about
    profiles:                            # named overrides chosen at expansion time
      toy:  {population.founders.n: 2000}
      full: {population.founders.n: 20000}
    override: {...}                      # optional, at any set: path -> value
    axes:                                # optional, at any set
      - product: {population.schedule[1].mating.assortment.r: [0.0, 0.3, 0.6]}
      - zip:     {population.founders.n: [2000, 20000], population.genome.n_sites: [200, 2000]}
    replicates: {population: 6}          # per node kind
    sets:                                # nested sets inherit and refine
      - name: small_n
        override: {population.founders.n: 1000}
        replicates: {population: 20, cohort: 3}

The sheet itself is a *set* (the root, with the empty collection path); each entry of ``sets``
is a child set. Expansion of a set, given the partial study of its parent:

1. apply the set's ``override`` (path -> value, in order);
2. take the product over the set's ``axes`` items (a ``product`` item is the cartesian product
   of its paths' value lists, a ``zip`` item walks equally long lists together; several items
   multiply) and apply each combination;
3. take the product over the per-kind replicate counts (the counts of a set refine those it
   inherits, kind by kind) and write each index at the kind's ``replicate_path`` (declared by
   the tool); a kind without a ``replicate_path`` may only have a count of 1.

A set yields studies of its own (its axes times its replicates) and its child sets add theirs.
``own: true|false`` overrides the default, which is: a set without child sets always yields
studies, and a set with child sets yields studies only if it declares an ``override``, ``axes``
or ``replicates`` itself (a pure grouping set does not yield the bare base).

Every path that is set must exist in the tool's completion of the partial study before the set's
assignments (section 2.3) or in its completion after them, which catches typos; the check runs
once per set, on its first combination. The assignments of one set are applied together and the
result is completed once, so their order in the sheet does not matter.
Each resulting partial study goes through ``graph.plan_study`` (the tool's ``complete`` and
``plan``). Defaults therefore live only in the tool's ``complete``.
"""

from __future__ import annotations

import copy
import itertools
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from .canonical import canonical_digest, check_canonical, loads_strict
from .graph import StudyPlan, plan_study
from .identity import ID_LENGTH, Node
from .paths import PathError, parse_path, resolve, set_path
from .tool import ToolHandle, resolve_tool

SHEET_SCHEMA = "simmgr.sheet/1"
SHEET_KEYS = frozenset(
    {"schema", "tool", "name", "description", "project_seed", "project_seed_path", "base", "profiles", "profile"}
)
SET_KEYS = frozenset({"name", "description", "override", "axes", "replicates", "sets", "own"})
AXIS_KINDS = ("product", "zip")


class SheetError(ValueError):
    """The sheet is malformed or cannot be expanded."""


class UnknownPathError(SheetError):
    """A path in the sheet does not exist in the tool's completion of the study."""


# --- reading -----------------------------------------------------------------------------


def load_sheet(path: str | Path) -> dict[str, Any]:
    """Read a sheet from JSON (``.json``) or YAML (anything else); the result is canonical-able."""
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        data = loads_strict(text)
    else:
        import yaml

        data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise SheetError(f"{path}: a sheet must be a mapping at the top level")
    try:
        check_canonical(data)
    except (TypeError, ValueError) as exc:
        raise SheetError(f"{path}: {exc}") from exc
    return data


def sheet_id(sheet: Mapping[str, Any]) -> str:
    """The id of a sheet: the first 16 hex digits of the digest of the sheet as written."""
    return canonical_digest(dict(sheet))[:ID_LENGTH]


# --- validation ----------------------------------------------------------------------------


def _check_assignments(where: str, value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise SheetError(f"{where} must be a mapping from path to value, got {type(value).__name__}")
    for key in value:
        try:
            parse_path(key)
        except PathError as exc:
            raise SheetError(f"{where}: {exc}") from None
    return dict(value)


def _check_axes(where: str, axes: Any) -> list[tuple[str, dict[str, list]]]:
    if axes is None:
        return []
    if not isinstance(axes, list):
        raise SheetError(f"{where}.axes must be a list of product/zip items")
    items: list[tuple[str, dict[str, list]]] = []
    for position, item in enumerate(axes):
        label = f"{where}.axes[{position}]"
        if not isinstance(item, Mapping) or len(item) != 1 or next(iter(item)) not in AXIS_KINDS:
            raise SheetError(f"{label} must be a mapping with exactly one key, 'product' or 'zip'")
        mode, body = next(iter(item.items()))
        if not isinstance(body, Mapping) or not body:
            raise SheetError(f"{label}.{mode} must be a non-empty mapping from path to a list of values")
        paths = _check_assignments(f"{label}.{mode}", body)
        for path, values in paths.items():
            if not isinstance(values, list) or not values:
                raise SheetError(f"{label}.{mode}: the values of {path!r} must be a non-empty list")
        if mode == "zip" and len({len(v) for v in paths.values()}) > 1:
            raise SheetError(f"{label}.zip: the lists must have equal length, got {({p: len(v) for p, v in paths.items()})}")
        items.append((mode, paths))
    return items


def _check_replicates(where: str, replicates: Any) -> dict[str, int]:
    if replicates is None:
        return {}
    if not isinstance(replicates, Mapping):
        raise SheetError(f"{where}.replicates must be a mapping from node kind to a count")
    for kind, count in replicates.items():
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise SheetError(f"{where}.replicates[{kind!r}] must be a positive integer, got {count!r}")
    return dict(replicates)


@dataclass
class SetNode:
    """A validated set: the root (``name`` None) or a nested one."""

    name: str | None
    path: str
    override: dict[str, Any]
    axes: list[tuple[str, dict[str, list]]]
    replicates: dict[str, int]
    children: list["SetNode"]
    own: bool


def _parse_set(raw: Mapping[str, Any], parent_path: str, is_root: bool) -> SetNode:
    where = "the sheet" if is_root else f"set {parent_path!r}"
    allowed = (SHEET_KEYS | SET_KEYS) if is_root else SET_KEYS
    unknown = set(raw) - allowed
    if unknown:
        raise SheetError(f"{where}: unknown keys {sorted(unknown)} (allowed: {sorted(allowed)})")
    override = _check_assignments(f"{where}.override", raw.get("override"))
    axes = _check_axes(where, raw.get("axes"))
    replicates = _check_replicates(where, raw.get("replicates"))
    raw_children = raw.get("sets")
    if raw_children is not None and not isinstance(raw_children, list):
        raise SheetError(f"{where}.sets must be a list")
    children: list[SetNode] = []
    seen: set[str] = set()
    for child in raw_children or []:
        if not isinstance(child, Mapping) or not isinstance(child.get("name"), str) or not child["name"]:
            raise SheetError(f"every set under {where} needs a non-empty string 'name'")
        name = child["name"]
        if "/" in name:
            raise SheetError(f"set name {name!r} must not contain '/'")
        if name in seen:
            raise SheetError(f"{where}: two child sets are named {name!r}")
        seen.add(name)
        children.append(_parse_set(child, f"{parent_path}/{name}" if parent_path else name, False))
    declared = bool(override or axes or replicates)
    own = raw.get("own")
    if own is None:
        own = declared or not children
    elif not isinstance(own, bool):
        raise SheetError(f"{where}.own must be true or false")
    return SetNode(None if is_root else raw["name"], parent_path, override, axes, replicates, children, own)


def parse_sheet(sheet: Mapping[str, Any]) -> SetNode:
    """Validate the structure of a sheet (not its paths, which need the tool) and return its set tree."""
    if sheet.get("schema") != SHEET_SCHEMA:
        raise SheetError(f"sheet schema must be {SHEET_SCHEMA!r}, got {sheet.get('schema')!r}")
    if not isinstance(sheet.get("tool"), str):
        raise SheetError("the sheet must name its tool as 'module:object'")
    if not isinstance(sheet.get("base", {}), Mapping):
        raise SheetError("sheet.base must be a mapping (a partial study)")
    profiles = sheet.get("profiles") or {}
    if not isinstance(profiles, Mapping):
        raise SheetError("sheet.profiles must be a mapping from profile name to overrides")
    for name, body in profiles.items():
        _check_assignments(f"profile {name!r}", body)
    if ("project_seed" in sheet) != bool(sheet.get("project_seed_path")) and "project_seed" in sheet:
        raise SheetError(
            "project_seed needs project_seed_path: simmgr does not know where a tool keeps its seed "
            "(for example population.seed.project)"
        )
    if sheet.get("project_seed_path"):
        parse_path(sheet["project_seed_path"])
        if "project_seed" not in sheet:
            raise SheetError("project_seed_path is given without project_seed")
    return _parse_set(sheet, "", True)


# --- expansion -------------------------------------------------------------------------------


@dataclass(frozen=True)
class ExpandedStudy:
    study_id: str
    collection_path: str
    axis_values: Mapping[str, Any]
    replicates: Mapping[str, int]
    plan: StudyPlan

    @property
    def spec_digest(self) -> str:
        return self.plan.spec_digest

    @property
    def nodes(self) -> Mapping[str, str]:
        """Local node name -> node id, for the registry's ``study_nodes``."""
        return self.plan.by_local

    def record(self) -> dict[str, Any]:
        """One line of the stored expansion."""
        return {
            "study_id": self.study_id,
            "collection_path": self.collection_path,
            "axis_values": dict(self.axis_values),
            "replicates": dict(self.replicates),
            "spec_digest": self.spec_digest,
            "nodes": dict(sorted(self.plan.by_local.items())),
        }


@dataclass(frozen=True)
class Expansion:
    """A sheet expanded with a tool: every study, with its plan, and the distinct nodes they share."""

    sheet_id: str
    profile: str | None
    tool_name: str
    studies: tuple[ExpandedStudy, ...]
    nodes: tuple[Node, ...]
    duplicates_dropped: int = 0

    @property
    def expansion_id(self) -> str:
        return canonical_digest([s.record() for s in self.studies])[:ID_LENGTH]

    def jsonl(self) -> str:
        return "".join(json.dumps(s.record(), sort_keys=True) + "\n" for s in self.studies)

    def summary(self) -> dict[str, Any]:
        node_refs = sum(len(set(s.plan.by_local.values())) for s in self.studies)
        by_kind: dict[str, int] = {}
        for node in self.nodes:
            by_kind[node.kind] = by_kind.get(node.kind, 0) + 1
        return {
            "sheet_id": self.sheet_id,
            "expansion_id": self.expansion_id,
            "profile": self.profile,
            "studies": len(self.studies),
            "nodes": len(self.nodes),
            "node_uses": node_refs,
            "shared_nodes": sum(1 for n in self.nodes if sum(n.id in s.plan.by_local.values() for s in self.studies) > 1),
            "nodes_by_kind": dict(sorted(by_kind.items())),
            "duplicates_dropped": self.duplicates_dropped,
        }


@dataclass
class _Case:
    partial: dict
    collection: str
    axes: dict[str, Any]
    replicates: dict[str, int]
    counts: dict[str, int]


class _Expander:
    def __init__(self, sheet: Mapping[str, Any], tool: ToolHandle, profile: str | None):
        self.sheet = sheet
        self.tool = tool
        self.profile = profile
        self.sheet_id = sheet_id(sheet)
        self._complete_cache: dict[str, dict] = {}
        self.cases: list[_Case] = []

    def complete(self, partial: dict) -> dict:
        key = canonical_digest(partial)
        if key not in self._complete_cache:
            self._complete_cache[key] = self.tool.complete(copy.deepcopy(partial))
        return self._complete_cache[key]

    def assign(self, partial: dict, assignments: Sequence[tuple[str, Any]], where: str, validate: bool) -> None:
        """Apply ``assignments`` to ``partial`` in place, independent of their order.

        Every value is written into the partial as written, then the tool completes the result
        once. List positions resolve against the completion of ``partial`` *before* the
        assignments (the base as written), never an intermediate state, which a tool may refuse
        (for example ``draws.founders`` before ``redraw: [founders]`` is set). With ``validate``
        every path must exist in that base completion, or else in the completion of the base with
        the *other* assignments of the set applied (a path may be created by another assignment,
        but never by itself: a tool that echoes unknown keys must not make a typo valid).
        """
        if not assignments:
            return
        base = copy.deepcopy(partial)
        missing: dict[str, PathError] = {}  # paths absent from the base completion (checked below)
        if validate:
            for path, _ in assignments:
                try:
                    resolve(self.complete(base), path)
                except PathError as exc:
                    missing[path] = exc
        applied = []
        for path, value in assignments:
            try:
                set_path(partial, path, copy.deepcopy(value), lambda: self.complete(base))
            except PathError as exc:
                if path in missing:
                    raise UnknownPathError(f"{where}: {missing[path]}") from None
                raise SheetError(f"{where}: {exc}") from None
            applied.append((path, value))
        for path, exc in missing.items():
            others = copy.deepcopy(base)
            for other, value in applied:
                if other != path:
                    try:
                        set_path(others, other, copy.deepcopy(value), lambda: self.complete(base))
                    except PathError:
                        pass  # that one is reported on its own
            try:
                resolve(self.complete(others), path)
            except PathError:
                raise UnknownPathError(f"{where}: {exc}") from None

    def start(self) -> _Case:
        partial = copy.deepcopy(dict(self.sheet.get("base") or {}))
        if "project_seed" in self.sheet:
            self.assign(partial, [(self.sheet["project_seed_path"], self.sheet["project_seed"])], "project_seed", True)
        if self.profile is not None:
            profiles = self.sheet.get("profiles") or {}
            if self.profile not in profiles:
                raise SheetError(f"unknown profile {self.profile!r} (the sheet has {sorted(profiles)})")
            self.assign(partial, list((profiles[self.profile] or {}).items()), f"profile {self.profile!r}", True)
        return _Case(partial, "", {}, {}, {})

    def walk(self, node: SetNode, parent: _Case) -> None:
        where = f"set {node.path!r}" if node.name is not None else "the sheet"
        counts = {**parent.counts, **node.replicates}
        for kind, count in counts.items():
            if kind not in self.tool.kinds:
                raise SheetError(f"{where}: replicates names kind {kind!r}, which tool {self.tool.name!r} does not declare ({sorted(self.tool.kinds)})")
            if self.tool.kinds[kind].replicate_path is None and count > 1:
                raise SheetError(f"{where}: kind {kind!r} declares no replicate_path, so it cannot have {count} replicates")
        axis_paths = [p for _, body in node.axes for p in body]
        clash = (set(axis_paths) & set(parent.axes)) | {p for p in axis_paths if axis_paths.count(p) > 1} | (set(node.override) & (set(parent.axes) | set(axis_paths)))
        if clash:
            raise SheetError(f"{where}: path(s) {sorted(clash)} are set by more than one axis or override along the chain of sets")
        reps = list(self._replicate_combos(counts))
        replicate_assignments = [
            [(self.tool.kinds[kind].replicate_path, index) for kind, index in rep.items() if self.tool.kinds[kind].replicate_path]
            for rep in reps
        ]
        validate_overrides = True
        validate_replicates = True
        for combo in self._axis_combos(node.axes):
            partial = copy.deepcopy(parent.partial)
            self.assign(partial, list(node.override.items()) + list(combo.items()), where, validate=validate_overrides)
            validate_overrides = False
            axes = {**parent.axes, **combo}
            if node.own:
                for rep, assignments in zip(reps, replicate_assignments):
                    study = copy.deepcopy(partial)
                    self.assign(study, assignments, where, validate=validate_replicates)
                    validate_replicates = False
                    self.cases.append(_Case(study, node.path, axes, rep, counts))
            for child in node.children:
                # a child starts from this set's partial (before replicates), so axes multiply
                # and the child's replicate counts replace ours kind by kind
                self.walk(child, _Case(partial, node.path, axes, {}, counts))

    @staticmethod
    def _axis_combos(axes: list[tuple[str, dict[str, list]]]):
        per_item: list[list[dict[str, Any]]] = []
        for mode, body in axes:
            if mode == "product":
                paths = list(body)
                per_item.append([dict(zip(paths, values)) for values in itertools.product(*body.values())])
            else:
                paths = list(body)
                per_item.append([dict(zip(paths, values)) for values in zip(*body.values())])
        for choice in itertools.product(*per_item):
            merged: dict[str, Any] = {}
            for part in choice:
                merged.update(part)
            yield merged

    @staticmethod
    def _replicate_combos(counts: Mapping[str, int]):
        kinds = sorted(counts)
        if not kinds:
            yield {}
            return
        for indices in itertools.product(*[range(counts[k]) for k in kinds]):
            yield dict(zip(kinds, indices))


def expand_sheet(sheet: Mapping[str, Any], tool: ToolHandle | None = None, profile: str | None = None) -> Expansion:
    """Expand ``sheet`` into studies (each planned by the tool) and the distinct nodes they share."""
    root = parse_sheet(sheet)
    handle = tool or resolve_tool(sheet["tool"])
    profile = profile if profile is not None else sheet.get("profile")
    expander = _Expander(sheet, handle, profile)
    start = expander.start()
    expander.walk(root, start)
    if not expander.cases:
        raise SheetError("the sheet expands to no studies")
    studies: list[ExpandedStudy] = []
    seen: set[str] = set()
    nodes: dict[str, Node] = {}
    dropped = 0
    for case in expander.cases:
        plan = plan_study(handle, case.partial)
        study_id = canonical_digest(
            {
                "sheet": expander.sheet_id,
                "profile": profile,
                "collection_path": case.collection,
                "axis_values": case.axes,
                "replicates": case.replicates,
                "spec": plan.spec_digest,
            }
        )[:ID_LENGTH]
        if study_id in seen:
            dropped += 1
            continue
        seen.add(study_id)
        studies.append(ExpandedStudy(study_id, case.collection, case.axes, case.replicates, plan))
        for node in plan.nodes:
            nodes.setdefault(node.id, node)
    return Expansion(expander.sheet_id, profile, handle.name, tuple(studies), tuple(nodes.values()), dropped)
