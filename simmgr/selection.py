"""Selection across the three hierarchies (integration design, section 6.6).

An expression combines terms with ``and``, ``or``, ``not`` and parentheses (``not`` binds
tightest, then ``and``, then ``or``). A term is ``<field> <op> <value>`` with ``<op>`` one of
``=  !=  <  <=  >  >=``; whitespace around the operator is optional, and a value with spaces
is quoted. Fields:

=========================  ============================================================
``kind``                   the node's kind (``kind=estimate``)
``status``                 the node's derived status or a selection group, see
                           :mod:`simmgr.status` (``status=failed_oom``, ``status=failed``)
``sheet``                  a sheet by name or by a prefix of its id
``set``                    a collection path: the set itself and everything nested in it
                           (``set=am_strength`` matches ``am_strength/small_n`` too)
``axis.<path>``            the value of an axis at a study (``axis.population.founders.n>=2000``)
``replicate.<kind>``       the replicate index of a node kind at a study
``params.<path>``          a field of the node's complete spec (needs the nodes directory)
``label.<name>``           a label of the study (labels files, see :mod:`simmgr.sidecars`);
                           a label with several values matches if any value does
``plan``                   the plan of the node's latest attempt (``plan=plan_005`` or ``plan=5``)
``wave``                   the wave of that attempt in its plan (numbers compare with ``<`` ... too)
``verdict``                the resource assessment of that attempt (``oom``, ``ram_tight``,
                           ``over_allocated``, ...), from the plan's ``resource_assessment.tsv``
``node``                   a node by a prefix of its id
``study``                  a study by a prefix of its id (the dashboard's tree and panels use it)
``descendants-of``         every node that depends on the given node, transitively
``ancestors-of``           every node the given node depends on, transitively
=========================  ============================================================

``<path>`` is a spec path (:mod:`simmgr.paths`), so ``axis.cohorts[name=a].size=50`` works.
Values are read as JSON when they parse (``2000``, ``0.3``, ``true``) and as text otherwise.
Ordering operators compare numbers only (anything else does not match); ``=`` and ``!=`` also
compare text.

The unit of selection is a *pair* ``(study, node)``: a node shared by several studies appears
once for each, so a study-level term (``set``, ``axis``, ``sheet``) selects the nodes its
matching studies use, and a node-level term (``kind``, ``status``, ``params``) selects every
study that uses a matching node. A node that no study uses is a pair ``(None, node)`` and can
be selected by node-level terms only. :func:`select_nodes` returns the distinct nodes.

``label.*`` is a study-level term, so a node used by no study has no labels. ``plan``, ``wave`` and
``verdict`` are node-level terms about the node's latest attempt (the one with the highest attempt
number), so a node never submitted has none of them. As with ``axis.`` terms, ``!=`` does not match
a missing value (use ``not label.scenario=rm`` for "anything but rm, including no label").
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import status as st
from .nodestore import read_spec
from .paths import PathError, resolve
from .registry import ancestors, descendants, rows
from .tsv import read_tsv

Pair = tuple["str | None", str]
OPERATORS = ("<=", ">=", "!=", "=", "<", ">")
KEYWORDS = ("and", "or", "not")


class SelectionError(ValueError):
    """A malformed selection expression or a term that cannot be evaluated."""


@dataclass(frozen=True)
class Selection:
    pairs: frozenset

    def node_ids(self) -> list[str]:
        return sorted({n for _, n in self.pairs})

    def study_ids(self) -> list[str]:
        return sorted({s for s, _ in self.pairs if s is not None})


# --- parsing ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Term:
    field: str
    op: str
    value: str


@dataclass(frozen=True)
class Not:
    operand: Any


@dataclass(frozen=True)
class And:
    operands: tuple


@dataclass(frozen=True)
class Or:
    operands: tuple


class _Parser:
    def __init__(self, text: str):
        self.text = text
        self.pos = 0

    def error(self, message: str) -> SelectionError:
        return SelectionError(f"{message} at position {self.pos} of {self.text!r}")

    def skip(self) -> None:
        while self.pos < len(self.text) and self.text[self.pos].isspace():
            self.pos += 1

    def peek_word(self) -> str | None:
        """The keyword at the cursor (``and``/``or``/``not`` followed by a boundary), if any."""
        self.skip()
        for word in KEYWORDS:
            end = self.pos + len(word)
            if self.text[self.pos:end].lower() == word and (end == len(self.text) or self.text[end] in " \t\n("):
                rest = self.text[end:].lstrip()
                if rest.startswith(OPERATORS) and word != "not":
                    continue  # a field named like a keyword; not a keyword here
                return word
        return None

    def parse(self):
        node = self.or_expr()
        self.skip()
        if self.pos != len(self.text):
            raise self.error("unexpected text")
        return node

    def or_expr(self):
        items = [self.and_expr()]
        while self.peek_word() == "or":
            self.pos += 2
            items.append(self.and_expr())
        return items[0] if len(items) == 1 else Or(tuple(items))

    def and_expr(self):
        items = [self.not_expr()]
        while self.peek_word() == "and":
            self.pos += 3
            items.append(self.not_expr())
        return items[0] if len(items) == 1 else And(tuple(items))

    def not_expr(self):
        if self.peek_word() == "not":
            self.pos += 3
            return Not(self.not_expr())
        return self.atom()

    def atom(self):
        self.skip()
        if self.pos >= len(self.text):
            raise self.error("the expression ends where a term was expected")
        if self.text[self.pos] == "(":
            self.pos += 1
            node = self.or_expr()
            self.skip()
            if self.pos >= len(self.text) or self.text[self.pos] != ")":
                raise self.error("missing ')'")
            self.pos += 1
            return node
        return self.term()

    def term(self) -> Term:
        start, depth = self.pos, 0
        while self.pos < len(self.text):
            c = self.text[self.pos]
            if c == "[":
                depth += 1
            elif c == "]":
                depth -= 1
            elif depth <= 0 and (c.isspace() or c in "()=!<>"):
                break
            self.pos += 1
        field = self.text[start:self.pos]
        self.skip()
        op = next((o for o in OPERATORS if self.text.startswith(o, self.pos)), None)
        if not field or op is None:
            raise self.error(f"expected '<field> <op> <value>' (got {field!r})")
        self.pos += len(op)
        self.skip()
        return Term(field, op, self.value())

    def value(self) -> str:
        if self.pos < len(self.text) and self.text[self.pos] in "\"'":
            quote = self.text[self.pos]
            end = self.text.find(quote, self.pos + 1)
            if end < 0:
                raise self.error("unterminated quoted value")
            value = self.text[self.pos + 1:end]
            self.pos = end + 1
            return json.dumps(value)  # a quoted value is always text
        start = self.pos
        while self.pos < len(self.text) and not self.text[self.pos].isspace() and self.text[self.pos] != ")":
            self.pos += 1
        if start == self.pos:
            raise self.error("missing value")
        return self.text[start:self.pos]


def parse_expression(text: str):
    if not text or not text.strip():
        raise SelectionError("empty selection expression")
    return _Parser(text).parse()


# --- evaluation ---------------------------------------------------------------------------


def _coerce(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text


def _number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def compare(actual: Any, op: str, wanted_text: str) -> bool:
    """``actual <op> wanted`` where the wanted value is read as JSON or text."""
    wanted = _coerce(wanted_text)
    if op in ("=", "!="):
        equal = actual == wanted or (not isinstance(actual, (list, dict)) and str(actual) == str(wanted))
        if _number(actual) and _number(wanted):
            equal = actual == wanted
        return equal if op == "=" else not equal
    if not (_number(actual) and _number(wanted)):
        return False
    return {"<": actual < wanted, "<=": actual <= wanted, ">": actual > wanted, ">=": actual >= wanted}[op]


class _Context:
    def __init__(self, conn: sqlite3.Connection, nodes_dir: str | Path | None, plans_dir: str | Path | None = None,
                 labels: dict[str, dict[str, list[Any]]] | None = None):
        self.conn = conn
        self.nodes_dir = nodes_dir
        self.plans_dir = plans_dir
        self.labels = labels or {}
        self._latest: dict[str, dict[str, Any]] | None = None
        self._plan_tables: dict[tuple[str, str], Any] = {}
        self.nodes = {r["id"]: r for r in rows(conn, "SELECT id, kind, status FROM nodes")}
        self.studies = {}
        for r in rows(
            conn,
            "SELECT s.study_id, s.sheet_id, s.collection_path, s.axis_values_json, s.replicates_json, h.name AS sheet_name "
            "FROM studies s JOIN sheets h ON h.sheet_id = s.sheet_id",
        ):
            r["axes"] = json.loads(r.pop("axis_values_json"))
            r["replicates"] = json.loads(r.pop("replicates_json"))
            self.studies[r["study_id"]] = r
        self.universe: list[Pair] = []
        used = set()
        for r in rows(conn, "SELECT DISTINCT study_id, node_id FROM study_nodes ORDER BY study_id, node_id"):
            self.universe.append((r["study_id"], r["node_id"]))
            used.add(r["node_id"])
        self.universe += [(None, n) for n in sorted(set(self.nodes) - used)]
        self._specs: dict[str, Any] = {}

    def latest_attempt(self, node_id: str) -> dict[str, Any] | None:
        """The node's attempt with the highest attempt number (``attempt_id``, ``plan_id``, ``group_id``)."""
        if self._latest is None:
            self._latest = {}
            for r in rows(self.conn, "SELECT node_id, attempt_id, plan_id, group_id, attempt FROM attempts ORDER BY attempt"):
                self._latest[r["node_id"]] = r
        return self._latest.get(node_id)

    def _plan_table(self, plan_id: str, name: str, key: str) -> dict[str, dict[str, str]]:
        """``{key: row}`` of a plan's TSV file; empty when there is no plans directory or no such file."""
        if (plan_id, name) not in self._plan_tables:
            table: dict[str, dict[str, str]] = {}
            path = Path(self.plans_dir) / plan_id / name if self.plans_dir is not None else None
            if path is not None and path.exists():
                table = {r[key]: r for r in read_tsv(path) if r.get(key)}
            self._plan_tables[(plan_id, name)] = table
        return self._plan_tables[(plan_id, name)]

    def plan_of(self, node_id: str) -> list[Any]:
        found = self.latest_attempt(node_id)
        return [found["plan_id"]] if found and found["plan_id"] else []

    def wave_of(self, node_id: str) -> list[Any]:
        found = self.latest_attempt(node_id)
        if not found or not found["plan_id"]:
            return []
        row = self._plan_table(found["plan_id"], "groups.tsv", "node_id").get(node_id)
        return [int(row["wave"])] if row and str(row.get("wave", "")).lstrip("-").isdigit() else []

    def verdict_of(self, node_id: str) -> list[Any]:
        found = self.latest_attempt(node_id)
        if not found or not found["plan_id"]:
            return []
        row = self._plan_table(found["plan_id"], "resource_assessment.tsv", "attempt_id").get(found["attempt_id"])
        return [row["verdict"]] if row and row.get("verdict") else []

    def node_by_prefix(self, text: str) -> str:
        found = [n for n in self.nodes if n.startswith(text)]
        if text in self.nodes:
            return text
        if len(found) != 1:
            raise SelectionError(f"{text!r} matches {len(found)} nodes; need exactly one")
        return found[0]

    def spec(self, node_id: str) -> Any:
        if node_id not in self._specs:
            if self.nodes_dir is None:
                raise SelectionError("params.* terms need the project's nodes directory")
            try:
                self._specs[node_id] = read_spec(self.nodes_dir, node_id)
            except (OSError, ValueError):
                self._specs[node_id] = None
        return self._specs[node_id]


def _text_value(text: str) -> str:
    value = _coerce(text)
    return value if isinstance(value, str) else text


def _predicate(term: Term, ctx: _Context) -> Callable[[Pair], bool]:
    f, op, raw = term.field, term.op, term.value
    if f in ("kind", "status", "sheet", "set", "node", "study", "descendants-of", "ancestors-of", "plan", "verdict") \
            and op not in ("=", "!="):
        raise SelectionError(f"{f} supports only = and != (got {op})")
    negate = op == "!="
    if f == "kind":
        want = _text_value(raw)
        base = lambda p: ctx.nodes[p[1]]["kind"] == want
    elif f == "status":
        want = _text_value(raw)
        if want not in st.GROUPS and want not in st.NODE_STATUSES:
            raise SelectionError(f"unknown status or status group {want!r}")
        base = lambda p: st.matches(ctx.nodes[p[1]]["status"], want)
    elif f == "node":
        want = _text_value(raw)
        base = lambda p: p[1].startswith(want)
    elif f == "study":
        want = _text_value(raw)
        base = lambda p: p[0] is not None and p[0].startswith(want)
    elif f == "sheet":
        want = _text_value(raw)

        def base(p: Pair) -> bool:
            study = ctx.studies.get(p[0])
            return study is not None and (study["sheet_name"] == want or study["sheet_id"].startswith(want))
    elif f == "set":
        want = _text_value(raw).strip("/")

        def base(p: Pair) -> bool:
            study = ctx.studies.get(p[0])
            if study is None:
                return False
            path = study["collection_path"]
            return want == "" or path == want or path.startswith(want + "/")
    elif f in ("plan", "wave", "verdict") or f.startswith("label."):
        return _valued_predicate(f, op, raw, ctx)
    elif f in ("descendants-of", "ancestors-of"):
        anchor = ctx.node_by_prefix(_text_value(raw))
        members = set(descendants(ctx.conn, anchor) if f == "descendants-of" else ancestors(ctx.conn, anchor))
        base = lambda p: p[1] in members
    elif f.startswith(("axis.", "replicate.", "params.")):
        head, _, key = f.partition(".")
        if not key:
            raise SelectionError(f"{f!r} needs a name after the dot")

        def base(p: Pair) -> bool:
            if head == "params":
                actual_source = ctx.spec(p[1])
                if actual_source is None:
                    return False
                try:
                    return compare(resolve(actual_source, key), "=" if negate else op, raw)
                except PathError:
                    return False
            study = ctx.studies.get(p[0])
            if study is None:
                return False
            mapping = study["axes"] if head == "axis" else study["replicates"]
            return key in mapping and compare(mapping[key], "=" if negate else op, raw)

        if negate:
            # != on a missing value does not match (the value is unknown), unlike not(=).
            return lambda p, b=base: _present(p, head, key, ctx) and not b(p)
        return base
    else:
        raise SelectionError(f"unknown selection field {f!r}")
    return (lambda p, b=base: not b(p)) if negate else base


def _plan_matches(actual: Any, wanted_text: str) -> bool:
    """A plan id equals the wanted text, or its trailing number equals a wanted bare number."""
    wanted = _coerce(wanted_text)
    if _number(wanted):
        tail = str(actual).rsplit("_", 1)[-1]
        return tail.isdigit() and int(tail) == wanted
    return str(actual) == _text_value(wanted_text)


def _valued_predicate(f: str, op: str, raw: str, ctx: _Context) -> Callable[[Pair], bool]:
    """``label.<name>``, ``plan``, ``wave`` and ``verdict``: terms about a list of values (maybe empty).

    The term matches if any value satisfies it; ``!=`` matches only where there is a value and none
    equals the wanted one.
    """
    if f == "plan":
        values = lambda p: ctx.plan_of(p[1])  # noqa: E731
        test = lambda v, o: _plan_matches(v, raw)  # noqa: E731
    elif f == "wave":
        values = lambda p: ctx.wave_of(p[1])  # noqa: E731
        test = lambda v, o: compare(v, o, raw)  # noqa: E731
    elif f == "verdict":
        values = lambda p: ctx.verdict_of(p[1])  # noqa: E731
        test = lambda v, o: compare(v, o, raw)  # noqa: E731
    else:
        name = f.partition(".")[2]
        if not name:
            raise SelectionError(f"{f!r} needs a name after the dot")
        values = lambda p: ctx.labels.get(p[0], {}).get(name, []) if p[0] is not None else []  # noqa: E731
        test = lambda v, o: compare(v, o, raw)  # noqa: E731
    if op == "!=":
        return lambda p: bool(values(p)) and not any(test(v, "=") for v in values(p))
    return lambda p: any(test(v, op) for v in values(p))


def _present(p: Pair, head: str, key: str, ctx: _Context) -> bool:
    if head == "params":
        source = ctx.spec(p[1])
        if source is None:
            return False
        try:
            resolve(source, key)
            return True
        except PathError:
            return False
    study = ctx.studies.get(p[0])
    if study is None:
        return False
    return key in (study["axes"] if head == "axis" else study["replicates"])


def _evaluate(node: Any, ctx: _Context) -> frozenset:
    if isinstance(node, Term):
        pred = _predicate(node, ctx)
        return frozenset(p for p in ctx.universe if pred(p))
    if isinstance(node, Not):
        return frozenset(ctx.universe) - _evaluate(node.operand, ctx)
    if isinstance(node, And):
        result = _evaluate(node.operands[0], ctx)
        for operand in node.operands[1:]:
            result &= _evaluate(operand, ctx)
        return result
    result = frozenset()
    for operand in node.operands:
        result |= _evaluate(operand, ctx)
    return result


def select(conn: sqlite3.Connection, expression: str | None = None, nodes_dir: str | Path | None = None,
           sheet: str | None = None, *, plans_dir: str | Path | None = None,
           labels: dict[str, dict[str, list[Any]]] | None = None) -> Selection:
    """Evaluate a selection against the registry; ``sheet`` restricts to one sheet (name or id prefix).

    No expression and no sheet selects everything. ``plans_dir`` is needed for ``wave`` and
    ``verdict`` terms (without it they match nothing); ``labels`` is ``{study_id: {name: [values]}}``
    as :func:`simmgr.sidecars.resolve_labels` gives it, for ``label.`` terms.
    """
    ctx = _Context(conn, nodes_dir, plans_dir, labels)
    result = frozenset(ctx.universe)
    if sheet is not None:
        result &= _evaluate(Term("sheet", "=", json.dumps(sheet)), ctx)
    if expression is not None and expression.strip():
        result &= _evaluate(parse_expression(expression), ctx)
    return Selection(result)


def select_nodes(conn: sqlite3.Connection, expression: str | None = None, nodes_dir: str | Path | None = None,
                 sheet: str | None = None, **context: Any) -> list[str]:
    return select(conn, expression, nodes_dir, sheet, **context).node_ids()
