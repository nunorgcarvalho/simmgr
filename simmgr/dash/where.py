"""The filter box: ``simmgr select --where`` expressions, evaluated over a view in memory.

The grammar and the comparison rules are the CLI's (:func:`simmgr.selection.parse_expression` and
:func:`simmgr.selection.compare`); only the evaluation is done here, over the fact tables, so that
a filter costs no registry query and sees the live overlay's statuses. The tests check that this
evaluator and ``simmgr select`` pick the same pairs.

Fields: those of :mod:`simmgr.selection` (``kind``, ``status``, ``sheet``, ``set``, ``axis.<path>``,
``replicate.<kind>``, ``params.<path>``, ``node``, ``descendants-of``, ``ancestors-of``) and the
design's extensions (2.3, 3.3): ``label.<name>``, ``plan``, ``wave``, ``verdict`` (of the node's
latest attempt) and ``study`` (a study by a prefix of its id).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from .. import status as st
from ..paths import PathError, resolve
from ..selection import And, Not, Or, SelectionError, Term, compare, parse_expression

if TYPE_CHECKING:
    from .facts import View

Pair = tuple  # (study or None, node, role)
EQUALITY_ONLY = ("kind", "status", "sheet", "set", "node", "study", "descendants-of", "ancestors-of", "plan", "verdict")
FIELDS = ["kind", "status", "sheet", "set", "study", "node", "axis.<path>", "replicate.<kind>", "label.<name>", "plan",
          "wave", "verdict", "params.<path>", "descendants-of", "ancestors-of"]


def _text(raw: str) -> str:
    try:
        value = json.loads(raw)
    except ValueError:
        return raw
    return value if isinstance(value, str) else raw


class Evaluator:
    def __init__(self, view: "View", nodes_dir: str | Path | None = None):
        self.view = view
        self.facts = view.facts
        self.nodes_dir = nodes_dir
        self._specs: dict[str, Any] = {}

    def select(self, expression: str | None, pairs: list[Pair] | None = None) -> list[Pair]:
        pairs = self.facts.pairs if pairs is None else pairs
        if expression is None or not expression.strip():
            return list(pairs)
        tree = parse_expression(expression)
        keep = self._evaluate(tree, pairs)
        return [p for p in pairs if (p[0], p[1]) in keep]

    def _evaluate(self, node: Any, pairs: list[Pair]) -> set:
        if isinstance(node, Term):
            pred = self._predicate(node)
            return {(p[0], p[1]) for p in pairs if pred(p)}
        if isinstance(node, Not):
            return {(p[0], p[1]) for p in pairs} - self._evaluate(node.operand, pairs)
        if isinstance(node, And):
            result = self._evaluate(node.operands[0], pairs)
            for operand in node.operands[1:]:
                result &= self._evaluate(operand, pairs)
            return result
        result: set = set()
        for operand in node.operands:
            result |= self._evaluate(operand, pairs)
        return result

    def _node_by_prefix(self, text: str) -> str:
        if text in self.facts.nodes:
            return text
        found = [n for n in self.facts.nodes if n.startswith(text)]
        if len(found) != 1:
            raise SelectionError(f"{text!r} matches {len(found)} nodes; need exactly one")
        return found[0]

    def _closure(self, start: str, up: bool) -> set[str]:
        edges = self.facts.parents if up else self.facts.children
        seen: set[str] = set()
        stack = [start]
        while stack:
            for _, other in edges.get(stack.pop(), ()):
                if other not in seen:
                    seen.add(other)
                    stack.append(other)
        return seen

    def _spec(self, node: str) -> Any:
        if node not in self._specs:
            if self.nodes_dir is None:
                raise SelectionError("params.* terms need the project's nodes directory")
            from ..nodestore import read_spec

            try:
                self._specs[node] = read_spec(self.nodes_dir, node)
            except (OSError, ValueError):
                self._specs[node] = None
        return self._specs[node]

    def _latest(self, node: str) -> dict[str, Any] | None:
        return self.view.last_attempt(node)

    def _predicate(self, term: Term) -> Callable[[Pair], bool]:
        f, op, raw = term.field, term.op, term.value
        facts, view = self.facts, self.view
        if f in EQUALITY_ONLY and op not in ("=", "!="):
            raise SelectionError(f"{f} supports only = and != (got {op})")
        negate = op == "!="
        if f == "kind":
            want = _text(raw)
            base = lambda p: facts.nodes[p[1]]["kind"] == want
        elif f == "status":
            want = _text(raw)
            if want not in st.GROUPS and want not in st.NODE_STATUSES:
                raise SelectionError(f"unknown status or status group {want!r}")
            base = lambda p: st.matches(view.status(p[1]), want)
        elif f == "node":
            want = _text(raw)
            base = lambda p: p[1].startswith(want)
        elif f == "study":
            want = _text(raw)
            base = lambda p: p[0] is not None and p[0].startswith(want)
        elif f == "sheet":
            want = _text(raw)

            def base(p: Pair) -> bool:
                study = facts.studies.get(p[0])
                return study is not None and (study["sheet_name"] == want or study["sheet_id"].startswith(want))
        elif f == "set":
            want = _text(raw).strip("/")

            def base(p: Pair) -> bool:
                study = facts.studies.get(p[0])
                if study is None:
                    return False
                path = study["set"]
                return want == "" or path == want or path.startswith(want + "/")
        elif f in ("descendants-of", "ancestors-of"):
            anchor = self._node_by_prefix(_text(raw))
            members = self._closure(anchor, up=(f == "ancestors-of"))
            base = lambda p: p[1] in members
        elif f in ("plan", "verdict"):
            want = _text(raw)

            number = None
            if f == "plan":
                try:
                    coerced = json.loads(raw)
                except ValueError:
                    coerced = None
                if isinstance(coerced, int) and not isinstance(coerced, bool):
                    number = coerced  # plan=5 is plan_005, as in simmgr select

            def value_of(p: Pair) -> Any:
                latest = self._latest(p[1])
                if latest is None:
                    return None
                return latest["plan_id"] if f == "plan" else facts.verdict(latest["attempt_id"])

            def base(p: Pair) -> bool:
                value = value_of(p)
                if value is None:
                    return False
                if number is not None:
                    tail = str(value).rsplit("_", 1)[-1]
                    return tail.isdigit() and int(tail) == number
                return value == want
            if negate:
                return lambda p, b=base: value_of(p) is not None and not b(p)
        elif f == "wave":
            def value_of(p: Pair) -> Any:
                latest = self._latest(p[1])
                return None if latest is None else facts.wave(latest)

            def base(p: Pair) -> bool:
                value = value_of(p)
                return value is not None and compare(value, "=" if negate else op, raw)
            if negate:
                return lambda p, b=base: value_of(p) is not None and not b(p)
            return base
        elif f.startswith(("axis.", "replicate.", "params.", "label.")):
            head, _, key = f.partition(".")
            if not key:
                raise SelectionError(f"{f!r} needs a name after the dot")

            def values(p: Pair) -> list[Any] | None:
                if head == "params":
                    source = self._spec(p[1])
                    if source is None:
                        return None
                    try:
                        return [resolve(source, key)]
                    except PathError:
                        return None
                study = facts.studies.get(p[0])
                if study is None:
                    return None
                if head == "label":
                    found = study["labels"].get(key)
                    return list(found) if found else None
                mapping = study["axes"] if head == "axis" else study["replicates"]
                return [mapping[key]] if key in mapping else None

            def base(p: Pair) -> bool:
                found = values(p)
                return found is not None and any(compare(v, "=" if negate else op, raw) for v in found)

            if negate:
                # != on a missing value does not match (the value is unknown), as in simmgr select
                return lambda p, b=base: values(p) is not None and not b(p)
            return base
        else:
            raise SelectionError(f"unknown selection field {f!r}")
        return (lambda p, b=base: not b(p)) if negate else base
