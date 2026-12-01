"""The tree: units grouped by an ordered list of dimensions, with the same roll-ups at every level.

The unit is the pair (study, node) (design 2.1) or, for the "By submission" lens, the pair
(study, attempt). A level's numbers count *distinct* nodes (or attempts) inside the group, so a
parent can count fewer than the sum of its children; ``shared`` on a row is how many of its units
also appear under a sibling. A dimension may give a unit several values (a label that is a list),
and the unit then appears under each.

:func:`level` answers one request of ``/api/p/{pid}/tree``: the row of ``path`` itself (``here``),
its children grouped by the next dimension, or, past the last dimension, the units themselves.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Callable, Iterable

from .facts import STATE_ORDER, STATES, counts_of, elapsed_so_far, empty_counts, rss_trusted, state_of
from .problems import select_command
from .where import Evaluator

if TYPE_CHECKING:
    from .facts import View

SQUARES_MAX = 60
DEFAULT_LIMIT = 500
MAX_LIMIT = 5000
VALUES_MAX = 200

PRESETS = [
    {"name": "By design", "by": ["sheet", "set", "study", "kind"], "unit": "node", "builtin": True},
    {"name": "By submission", "by": ["plan", "wave", "array", "group"], "unit": "attempt", "builtin": True},
    {"name": "By kind", "by": ["kind", "status.exact"], "unit": "node", "builtin": True},
]

ROW_SORTS = ("key", "label", "total", *STATES, "live", "studies", "shared", "elapsed_seconds", "allocated_cpu_hours",
             "used_cpu_hours", "peak_rss_gb", "last_change", "problems")


class TreeError(ValueError):
    """A request the tree cannot answer (an unknown dimension or sort, a bad path)."""


def key_id(value: Any) -> str:
    """A string that identifies a key value by type and value (fast for the common scalars)."""
    kind = type(value)
    if kind is str:
        return "s" + value
    if value is None:
        return "n"
    if kind is int:
        return "i" + str(value)
    if kind is bool:
        return "b" + str(value)
    return "j" + json.dumps(value, sort_keys=True)


def _scalar(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return json.dumps(value, sort_keys=True)


def natural(value: Any) -> tuple:
    """Sort order of keys: numbers, then booleans, then text, then none."""
    if value is None:
        return (3, 0, "")
    if isinstance(value, bool):
        return (1, int(value), "")
    if isinstance(value, (int, float)):
        return (0, value, "")
    return (2, 0, str(value))


def dimension_names(view: "View") -> list[str]:
    """Every dimension this project has values for (the chips and the filter box)."""
    facts = view.facts
    depth = max((s["set"].strip("/").count("/") + 1 for s in facts.studies.values() if s["set"]), default=0)
    axes = sorted({k for s in facts.studies.values() for k in s["axes"]})
    reps = sorted({k for s in facts.studies.values() for k in s["replicates"]})
    return (["sheet", "set", *[f"set.{i}" for i in range(1, depth + 1)], "study"]
            + [f"axis.{a}" for a in axes] + [f"replicate.{r}" for r in reps]
            + [f"label.{n}" for n in facts.label_names]
            + ["kind", "tool", "tool_version", "status", "status.exact", "plan", "wave", "array", "group", "verdict"])


def family(name: str) -> str:
    head = name.split(".", 1)[0]
    return {"sheet": "sheet", "set": "set", "study": "study", "axis": "axis", "replicate": "replicate",
            "label": "label", "status": "status", "plan": "packing", "wave": "packing", "array": "packing",
            "group": "packing", "verdict": "verdict"}.get(head, "node")


def dimension_function(view: "View", name: str, unit: str) -> Callable[[tuple], list[Any]]:
    """The values of dimension ``name`` for a unit: ``(study, node, role)`` or ``(study, attempt id)``."""
    facts = view.facts
    if unit == "attempt":
        node_of = lambda u: facts.attempts[u[1]]["node_id"]
        attempt_of = lambda u: view.attempt(u[1])
    else:
        node_of = lambda u: u[1]
        attempt_of = lambda u: view.last_attempt(u[1])
    study_of = lambda u: facts.studies.get(u[0]) if u[0] is not None else None

    def from_study(get: Callable[[dict], Any]) -> Callable[[tuple], list[Any]]:
        def f(u: tuple) -> list[Any]:
            s = study_of(u)
            return [None if s is None else _scalar(get(s))]
        return f

    if name == "sheet":
        return from_study(lambda s: s["sheet_name"] or s["sheet_id"])
    if name == "set":
        return from_study(lambda s: s["set"])
    if name.startswith("set."):
        try:
            index = int(name[4:]) - 1
        except ValueError:
            raise TreeError(f"unknown dimension {name!r}") from None
        if index < 0:
            raise TreeError(f"unknown dimension {name!r}")
        return from_study(lambda s: (s["set"].split("/") + [None] * (index + 1))[index] if s["set"] else None)
    if name == "study":
        return lambda u: [u[0]]
    if name.startswith("axis."):
        key = name[5:]
        return from_study(lambda s: s["axes"].get(key))
    if name.startswith("replicate."):
        key = name[10:]
        return from_study(lambda s: s["replicates"].get(key))
    if name.startswith("label."):
        key = name[6:]

        def labels(u: tuple) -> list[Any]:
            s = study_of(u)
            found = s["labels"].get(key) if s else None
            return [_scalar(v) for v in found] if found else [None]
        return labels
    if name in ("kind", "tool"):
        return lambda u: [facts.nodes[node_of(u)][name]]
    if name == "tool_version":
        return lambda u: [view.tool_version(node_of(u))]
    if name == "status":
        if unit == "attempt":
            return lambda u: [state_of(view.attempt(u[1])["status"])]
        return lambda u: [view.state(u[1])]
    if name == "status.exact":
        if unit == "attempt":
            return lambda u: [view.attempt(u[1])["status"]]
        return lambda u: [view.status(u[1])]
    if name in ("plan", "array", "group"):
        column = {"plan": "plan_id", "array": "array_id", "group": "group_id"}[name]

        def packing(u: tuple) -> list[Any]:
            a = attempt_of(u)
            return [None if a is None else a[column]]
        return packing
    if name == "wave":
        return lambda u: [None if attempt_of(u) is None else facts.wave(attempt_of(u))]
    if name == "verdict":
        return lambda u: [None if attempt_of(u) is None else facts.verdict(attempt_of(u)["attempt_id"])]
    raise TreeError(f"unknown dimension {name!r}")


def units(view: "View", unit: str, where: str | None, evaluator: Evaluator) -> list[tuple]:
    """The units a filter selects: pairs for ``node``; (study, attempt) for ``attempt``."""
    pairs = evaluator.select(where)
    if unit == "node":
        return pairs
    out = []
    for study, node, _ in pairs:
        for aid in view.facts.node_attempts.get(node, ()):
            out.append((study, aid))
    return out


class Rollup:
    """The numbers of one row over a set of units."""

    def __init__(self, view: "View", unit: str):
        self.view = view
        self.unit = unit
        self.stats = view.node_stats() if unit == "node" else None

    def row(self, members: list[tuple]) -> dict[str, Any]:
        view = self.view
        studies = {u[0] for u in members}
        studies.discard(None)
        counts = empty_counts()
        elapsed = alloc = used = 0.0
        peak = None
        last = None
        problems = live = 0
        if self.unit == "node":
            ids = {u[1] for u in members}
            table = view.node_table()
            for n in ids:
                state, e, a, u, p, l, problem, is_live = table[n]
                counts[state] += 1
                elapsed += e
                alloc += a
                used += u
                if p is not None and (peak is None or p > peak):
                    peak = p
                if l is not None and (last is None or l > last):
                    last = l
                problems += problem
                live += is_live
            ordered = sorted(ids) if len(ids) <= SQUARES_MAX else None
            states = [table[n][0] for n in ordered] if ordered is not None else None
        else:
            ids = {u[1] for u in members}
            ordered = sorted(ids) if len(ids) <= SQUARES_MAX else None
            by_id = {}
            for aid in ids:
                a = view.attempt(aid)
                state = state_of(a["status"])
                by_id[aid] = state
                counts[state] += 1
                cpus = a["allocated_cpus"] or 1
                seconds = elapsed_so_far(a)
                elapsed += seconds
                used += seconds * cpus / 3600.0
                alloc += (a["allocated_time_minutes"] or 0) * cpus / 60.0
                if rss_trusted(a) and (peak is None or a["max_rss_gb"] > peak):
                    peak = a["max_rss_gb"]
                for stamp in (a["ended_at"], a["started_at"], a["submitted_at"]):
                    if stamp and (last is None or stamp > last):
                        last = stamp
                problems += state == "failed"
                live += a["_live"]
            states = [by_id[a] for a in ordered] if ordered is not None else None
        counts["total"] = len(ids)
        return {"ids": ids, "ordered": ordered, "counts": counts, "states": states, "live": live,
                "studies": len(studies), "elapsed_seconds": round(elapsed, 3), "allocated_cpu_hours": round(alloc, 4),
                "used_cpu_hours": round(used, 6), "peak_rss_gb": peak, "last_change": last, "problems": problems}


def _parse_sort(sort: str | None) -> tuple[str, bool]:
    sort = sort or "key"
    desc = sort.startswith("-")
    column = sort.lstrip("-")
    if column not in ROW_SORTS:
        raise TreeError(f"unknown sort {sort!r}; one of {', '.join(ROW_SORTS)} with an optional '-'")
    return column, desc


def _row_sort_key(column: str) -> Callable[[dict], Any]:
    if column == "key":
        return lambda r: natural(r["key"])
    if column == "label":
        return lambda r: r["label"]
    if column in STATES or column == "total":
        return lambda r: (r["counts"][column], natural(r["key"]))
    return lambda r: ((r[column] is not None), r[column] if r[column] is not None else 0, natural(r["key"]))


def label_of(value: Any) -> str:
    return "(none)" if value is None else str(value)


def level(view: "View", *, by: list[str], unit: str = "node", where: str | None = None, path: list[Any] | None = None,
          sort: str | None = None, offset: int = 0, limit: int = DEFAULT_LIMIT, config_path: str = "",
          link_templates: dict[str, str] | None = None, evaluator: Evaluator | None = None,
          unit_cache: dict | None = None) -> dict[str, Any]:
    """One level of the tree (the body of the tree response, without the freshness fields)."""
    path = list(path or [])
    if unit not in ("node", "attempt"):
        raise TreeError(f"unit must be node or attempt (got {unit!r})")
    if not by:
        raise TreeError("by needs at least one dimension")
    if len(path) > len(by):
        raise TreeError(f"path has {len(path)} keys for {len(by)} levels")
    limit = max(1, min(int(limit), MAX_LIMIT))
    offset = max(0, int(offset))
    column, desc = _parse_sort(sort)
    functions = [dimension_function(view, d, unit) for d in by]
    evaluator = evaluator or Evaluator(view)
    cache_key = (unit, where or "")
    if unit_cache is not None and cache_key in unit_cache:
        members = unit_cache[cache_key]
    else:
        members = units(view, unit, where, evaluator)
        if unit_cache is not None:
            unit_cache[cache_key] = members
    for fn, key in zip(functions, path):
        want = key_id(key)
        members = [u for u in members if any(key_id(v) == want for v in fn(u))]
    rollup = Rollup(view, unit)
    here_numbers = rollup.row(members)
    depth = len(path)
    here = {"key": path[-1] if path else None, "dimension": by[depth - 1] if depth else None,
            "label": label_of(path[-1]) if path else "all", "counts": here_numbers["counts"],
            "live": here_numbers["live"], "studies": here_numbers["studies"], "problems": here_numbers["problems"]}
    children: list[dict[str, Any]] = []
    leaves = None
    leaves_total = 0
    if depth < len(by):
        dimension = by[depth]
        fn = functions[depth]
        groups: dict[str, tuple[Any, list[tuple]]] = {}
        for u in members:
            for v in fn(u):
                k = key_id(v)
                if k not in groups:
                    groups[k] = (v, [])
                groups[k][1].append(u)
        seen_in: dict[str, int] = {}
        numbers = {}
        for k, (_, group) in groups.items():
            numbers[k] = rollup.row(group)
            for i in numbers[k]["ids"]:
                seen_in[i] = seen_in.get(i, 0) + 1
        template = (link_templates or {}).get(dimension)
        for k, (value, group) in groups.items():
            n = numbers[k]
            squares = n["states"] if len(n["ids"]) <= SQUARES_MAX else None
            children.append({
                "key": value, "dimension": dimension, "label": label_of(value), "counts": n["counts"],
                "live": n["live"], "studies": n["studies"], "shared": sum(1 for i in n["ids"] if seen_in[i] > 1),
                "elapsed_seconds": n["elapsed_seconds"], "allocated_cpu_hours": n["allocated_cpu_hours"],
                "used_cpu_hours": n["used_cpu_hours"], "peak_rss_gb": n["peak_rss_gb"], "last_change": n["last_change"],
                "problems": n["problems"], "has_children": True,
                "squares": squares,
                "href": template.replace("{value}", str(value)) if template and value is not None else None,
            })
        children.sort(key=_row_sort_key(column), reverse=desc)
        children_total = len(children)
        children = children[offset:offset + limit]
    else:
        children_total = 0
        if unit == "node":
            ordered = sorted(members, key=lambda u: (u[0] or "", u[1]))
            leaves_total = len(ordered)
            leaves = [leaf_row(view, u) for u in ordered[offset:offset + limit]]
        else:
            ids = sorted({u[1] for u in members})
            leaves_total = len(ids)
            leaves = [view.attempt_row(a) for a in ids[offset:offset + limit]]
    expression, missing = path_expression(by, path, where)
    note = None
    if missing:
        note = "not expressible on the command line: " + ", ".join(missing)
    return {"by": by, "unit": unit, "where": where, "path": path, "sort": sort or "key", "offset": offset, "limit": limit,
            "here": here, "children": children, "children_total": children_total, "leaves": leaves,
            "leaves_total": leaves_total,
            "command": {"label": "This selection on the command line",
                        "command": select_command(config_path, expression), "note": note}}


def facets(view: "View", node: str, study: str | None = None) -> list[list[Any]]:
    """What tells a node apart from its kind's other nodes: its study's labels and replicate indices,
    as ``[dimension, value]`` (``["label.draw", "founders"]``, ``["replicate.population", 0]``). With no
    study given, the values shared by every study that uses the node."""
    facts = view.facts
    studies = [study] if study is not None else facts.node_studies.get(node, [])
    found: dict[str, Any] | None = None
    for sid in studies:
        s = facts.studies.get(sid)
        if s is None:
            continue
        mine = {f"label.{k}": (v[0] if len(v) == 1 else None) for k, v in s["labels"].items()}
        mine.update({f"replicate.{k}": v for k, v in (s["replicates"] or {}).items()})
        mine = {k: v for k, v in mine.items() if v is not None and not isinstance(v, (list, dict))}
        found = mine if found is None else {k: v for k, v in found.items() if mine.get(k) == v}
    return [[k, v] for k, v in sorted((found or {}).items())]


def leaf_row(view: "View", u: tuple) -> dict[str, Any]:
    study, node, role = u
    info = view.facts.nodes[node]
    stats = view.node_stats()[node]
    latest = view.latest_attempt(node)
    return {"study": study, "node": node, "kind": info["kind"], "role": role, "status": view.status(node),
            "state": view.state(node), "live": view.live(node), "live_note": view.live_note(node),
            "attempts": len(view.facts.node_attempts.get(node, ())),
            "latest_attempt": view.attempt_row(latest["attempt_id"]) if latest else None,
            "elapsed_seconds": stats["elapsed_seconds"], "peak_rss_gb": stats["peak_rss_gb"],
            "peak_rss_source": stats["peak_rss_source"], "last_change": stats["last_change"], "problem": stats["problem"],
            "facets": facets(view, node, study)}


_STATE_TERMS = {"done": "status=succeeded", "running": "status=running", "queued": "(status=submitted or status=submitting)",
                "pending": "(status=waiting or status=ready)", "blocked": "status=blocked", "failed": "status=failed"}
_DIRECT = ("sheet", "set", "study", "kind", "plan", "wave", "verdict")


def _value_text(value: Any) -> str:
    if isinstance(value, str):
        if value == "" or any(c.isspace() or c in "()\"'" for c in value):
            return '"' + value.replace('"', "") + '"'
        return value
    return json.dumps(value)


def path_expression(by: list[str], path: list[Any], where: str | None) -> tuple[str | None, list[str]]:
    """The ``--where`` expression for a filter and an opened path, and the levels it cannot say."""
    terms = [f"({where})"] if where and where.strip() else []
    missing = []
    for dimension, value in zip(by, path):
        if value is None:
            missing.append(f"{dimension}=(none)")
            continue
        if dimension == "status":
            terms.append(_STATE_TERMS.get(value, f"status={value}"))
        elif dimension == "status.exact":
            terms.append(f"status={value}")
        elif dimension in _DIRECT or dimension.startswith(("axis.", "replicate.", "label.")):
            terms.append(f"{dimension}={_value_text(value)}")
        else:
            missing.append(f"{dimension}={value}")
    if len(terms) == 1 and where:
        return where, missing
    return (" and ".join(terms) if terms else None), missing


def dimensions(view: "View", hierarchies: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """The dimensions with their values and counts (distinct units, unit node) for the chips."""
    from .where import FIELDS

    out = []
    pairs = view.facts.pairs
    for name in dimension_names(view):
        fn = dimension_function(view, name, "node")
        groups: dict[str, list] = {}
        for u in pairs:
            for v in fn(u):
                k = key_id(v)
                if k not in groups:
                    groups[k] = [v, set()]
                groups[k][1].add(u[1])
        values = sorted(({"value": v, "count": len(ids)} for v, ids in groups.values()), key=lambda r: natural(r["value"]))
        filterable = name in _DIRECT or name == "status.exact" or name.startswith(("axis.", "replicate.", "label."))
        out.append({"name": name, "family": family(name), "units": ["node", "attempt"], "filterable": filterable,
                    "values": values[:VALUES_MAX], "values_truncated": len(values) > VALUES_MAX})
    return {"dimensions": out, "presets": list(hierarchies), "filter_fields": list(FIELDS)}
