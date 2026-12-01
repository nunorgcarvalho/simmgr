"""The ready frontier and its waves (integration design, section 6.4).

The scheduler works on a *closure*: the selected nodes plus every ancestor they need. Each
node of the closure is classified once, parents first, into one of

``done``         its artifact is complete (recorded in the registry or its marker is on disk),
                 unless it is forced
``in_flight``    it has an active attempt (submitted or running); its Slurm job ids are known
``planned``      it can be scheduled, in wave ``w``
``unavailable``  it cannot be scheduled now, with a reason: ``failed``, ``blocked`` (a parent
                 failed or is blocked), ``claimed`` (a live process holds its claim),
                 ``active`` (an attempt without a Slurm job, e.g. a local run), or ``waiting``
                 (a parent is not done and chaining is off)

Wave rule: a node whose parents are all done is in wave 0. With chaining, a node whose parents
are done, in flight or planned is in wave ``1 + max(parent waves)``, counting a done or in-flight
parent as wave ``-1``; its array then depends on the arrays of its planned parents
(``afterany``) and on the Slurm jobs of its in-flight parents. Without chaining only wave 0 is
planned and everything above it is ``waiting``. A failed parent makes its descendants
``blocked`` and nothing else: other branches of the graph are planned as usual.

The frontier is read-only: it reads the registry and the node directories and writes nothing.
"""

from __future__ import annotations

import sqlite3
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Collection, Iterable, Mapping, Sequence

from . import status as st
from .artifacts import is_complete
from .claims import DEFAULT_STALE_AFTER, is_stale
from .nodestore import claim_path

DONE, IN_FLIGHT, PLANNED, UNAVAILABLE = "done", "in_flight", "planned", "unavailable"


@dataclass(frozen=True)
class GraphNode:
    """What the scheduler needs to know about one registered node."""

    id: str
    kind: str
    tool: str
    status: str
    inputs: Mapping[str, str]
    recorded_complete: bool = False
    active_jobs: tuple[str, ...] = ()  # Slurm job ids of active attempts ("" for an attempt without one)

    @property
    def main_parent(self) -> str:
        return self.inputs[min(self.inputs)] if self.inputs else ""

    @property
    def parents(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.inputs[name] for name in sorted(self.inputs)))


@dataclass
class Graph:
    nodes: dict[str, GraphNode]
    children: dict[str, list[str]]

    def ancestors_and_self(self, ids: Iterable[str]) -> list[str]:
        return self._closure(ids, lambda n: self.nodes[n].parents)

    def descendants_and_self(self, ids: Iterable[str]) -> list[str]:
        return self._closure(ids, lambda n: self.children.get(n, ()))

    @staticmethod
    def _closure(ids: Iterable[str], step) -> list[str]:
        seen: dict[str, None] = {}
        queue = deque(ids)
        while queue:
            current = queue.popleft()
            if current in seen:
                continue
            seen[current] = None
            queue.extend(step(current))
        return list(seen)


def load_graph(conn: sqlite3.Connection) -> Graph:
    """The whole registered graph, with each node's active attempts, in memory."""
    inputs: dict[str, dict[str, str]] = {}
    children: dict[str, list[str]] = {}
    for r in conn.execute("SELECT child, input_name, parent FROM edges ORDER BY child, input_name"):
        inputs.setdefault(r["child"], {})[r["input_name"]] = r["parent"]
        children.setdefault(r["parent"], []).append(r["child"])
    active: dict[str, list[str]] = {}
    placeholders = ",".join("?" for _ in st.ACTIVE)
    for r in conn.execute(
        f"SELECT node_id, slurm_job_id FROM attempts WHERE status IN ({placeholders}) ORDER BY node_id, attempt",
        tuple(sorted(st.ACTIVE)),
    ):
        active.setdefault(r["node_id"], []).append(r["slurm_job_id"] or "")
    nodes = {
        r["id"]: GraphNode(
            id=r["id"],
            kind=r["kind"],
            tool=r["tool"],
            status=r["status"],
            inputs=inputs.get(r["id"], {}),
            recorded_complete=r["artifact_path"] is not None,
            active_jobs=tuple(active.get(r["id"], ())),
        )
        for r in conn.execute("SELECT id, kind, tool, status, artifact_path FROM nodes ORDER BY id")
    }
    return Graph(nodes, {k: sorted(set(v)) for k, v in children.items()})


# attempt statuses that can only come from the Slurm task ending (a node's own failure leaves
# the task running, so its job id says nothing about other nodes of the group)
SLURM_ENDED_STATUSES = (st.FAILED_TIMEOUT, st.FAILED_OOM, st.FAILED_NODE)


def ended_jobs(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    """``(slurm_job_id, array_task_id)`` of every attempt Slurm ended by timeout, OOM or node failure."""
    marks = ",".join("?" for _ in SLURM_ENDED_STATUSES)
    found = conn.execute(
        f"SELECT DISTINCT slurm_job_id, slurm_array_task_id FROM attempts WHERE slurm_job_id IS NOT NULL AND status IN ({marks})",
        SLURM_ENDED_STATUSES,
    )
    return {(str(r[0]), "" if r[1] is None else str(r[1])) for r in found}


@dataclass(frozen=True)
class Selection:
    """Which nodes to bring to completion (their ancestors are always included).

    Empty fields do not restrict. ``set_path`` matches a study's collection path or any path
    below it. A richer selection language (S6) can produce ``node_ids`` and pass them here.
    """

    node_ids: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    sheet: str | None = None
    set_path: str | None = None
    descendants_of: tuple[str, ...] = ()

    def describe(self) -> str:
        parts = []
        for name in ("node_ids", "kinds", "sheet", "set_path", "descendants_of"):
            value = getattr(self, name)
            if value:
                parts.append(f"{name}={','.join(value) if isinstance(value, tuple) else value}")
        return "; ".join(parts) or "all nodes"


def select(conn: sqlite3.Connection, graph: Graph, selection: Selection) -> list[str]:
    """The selected node ids (before adding ancestors), in id order."""
    chosen = set(graph.nodes)
    if selection.node_ids:
        unknown = [n for n in selection.node_ids if n not in graph.nodes]
        if unknown:
            raise KeyError(f"not registered: {', '.join(unknown)}")
        chosen &= set(selection.node_ids)
    if selection.descendants_of:
        unknown = [n for n in selection.descendants_of if n not in graph.nodes]
        if unknown:
            raise KeyError(f"not registered: {', '.join(unknown)}")
        chosen &= set(graph.descendants_and_self(selection.descendants_of))
    if selection.sheet or selection.set_path:
        clauses, params = [], []
        if selection.sheet:
            clauses.append("s.sheet_id = ?")
            params.append(selection.sheet)
        if selection.set_path:
            prefix = selection.set_path.rstrip("/") + "/"  # compared literally (LIKE would treat _ as a wildcard)
            clauses.append("(s.collection_path = ? OR substr(s.collection_path, 1, ?) = ?)")
            params += [selection.set_path.rstrip("/"), len(prefix), prefix]
        sql = "SELECT DISTINCT sn.node_id FROM study_nodes sn JOIN studies s USING(study_id) WHERE " + " AND ".join(clauses)
        chosen &= {r["node_id"] for r in conn.execute(sql, params)}
    if selection.kinds:
        chosen = {n for n in chosen if graph.nodes[n].kind in selection.kinds}
    return sorted(chosen)


@dataclass
class Frontier:
    """The classification of a closure. ``waves[w]`` lists planned ids in wave ``w``."""

    state: dict[str, str] = field(default_factory=dict)
    wave_of: dict[str, int] = field(default_factory=dict)
    reason: dict[str, str] = field(default_factory=dict)
    external_jobs: dict[str, tuple[str, ...]] = field(default_factory=dict)
    forced: frozenset[str] = frozenset()

    @property
    def waves(self) -> list[list[str]]:
        count = max(self.wave_of.values(), default=-1) + 1
        out: list[list[str]] = [[] for _ in range(count)]
        for node_id, wave in sorted(self.wave_of.items()):
            out[wave].append(node_id)
        return out

    @property
    def planned(self) -> list[str]:
        return [n for wave in self.waves for n in wave]

    def ids(self, state: str) -> list[str]:
        return sorted(n for n, s in self.state.items() if s == state)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for value in self.state.values():
            out[value] = out.get(value, 0) + 1
        return out


def compute_frontier(
    graph: Graph,
    targets: Sequence[str],
    nodes_dir: str | Path,
    *,
    chain: bool = False,
    depend_on_in_flight: bool = True,
    force: Iterable[str] = (),
    force_descendants: bool = False,
    retry_failed: bool = False,
    retry: Callable[[str, str], tuple[bool, str]] | None = None,
    stale_after: float = DEFAULT_STALE_AFTER,
    ended_jobs: Collection[tuple[str, str]] = (),
    held: Mapping[str, str] | None = None,
) -> Frontier:
    """Classify ``targets`` and their ancestors (see the module docstring).

    ``force`` names nodes to rebuild even though they are done (it does not reach their
    descendants unless ``force_descendants``, which also adds those descendants to the targets).
    ``retry_failed`` makes every node whose latest attempt failed schedulable again; ``retry``
    (``(node_id, status) -> (retry, reason)``, see :mod:`simmgr.retry`) decides node by node. ``depend_on_in_flight`` lets a node depend on the
    Slurm job of an in-flight parent (chaining on Slurm); a local run sets it to false.
    ``ended_jobs`` (see :func:`ended_jobs`) are Slurm tasks known to be over: a claim they own
    is stale at once, so a node whose job Slurm killed is not "claimed" until its heartbeat ages.
    ``held`` maps node ids to a reason (it starts with ``failed``) for nodes that must not be planned,
    for example after repeated non-runs (:func:`simmgr.retry.non_run_holds`); forcing overrides it.
    """
    held = held or {}
    forced = set(force)
    if force_descendants and forced:
        forced = set(graph.descendants_and_self(forced))
        targets = list(dict.fromkeys([*targets, *forced]))
    closure = graph.ancestors_and_self(targets)
    frontier = Frontier(forced=frozenset(forced))

    def classify(node_id: str) -> str:
        if node_id in frontier.state:
            return frontier.state[node_id]
        node = graph.nodes[node_id]
        verdict, reason, wave, jobs = _classify(node, node_id in forced)
        frontier.state[node_id] = verdict
        if reason:
            frontier.reason[node_id] = reason
        if verdict == PLANNED:
            frontier.wave_of[node_id] = wave
            if jobs:
                frontier.external_jobs[node_id] = jobs
        return verdict

    def _classify(node: GraphNode, is_forced: bool) -> tuple[str, str, int, tuple[str, ...]]:
        if not is_forced and (node.recorded_complete or node.status == st.SUCCEEDED or is_complete(nodes_dir, node.id, "size")):
            return DONE, "", -1, ()
        if node_id_held := (None if is_forced else held.get(node.id)):
            return UNAVAILABLE, node_id_held, -1, ()
        if node.active_jobs:
            if all(node.active_jobs):
                return IN_FLIGHT, "an attempt is submitted or running", -1, ()
            return UNAVAILABLE, "active: an attempt without a Slurm job (being submitted, or a local run) is running", -1, ()
        claim = claim_path(nodes_dir, node.id)
        if claim.exists() and not is_stale(claim, stale_after, ended_jobs):
            return UNAVAILABLE, "claimed: a live process holds the node's claim", -1, ()
        if node.status in st.FAILED and not (retry_failed or is_forced):
            again, why = retry(node.id, node.status) if retry else (False, "")
            if not again:
                return UNAVAILABLE, why or f"failed: latest attempt {node.status}", -1, ()
        wave, jobs = 0, set()
        for parent in node.parents:
            verdict = classify(parent)
            if verdict == UNAVAILABLE:
                why = frontier.reason[parent]
                if why.startswith(("failed", "blocked")):
                    return UNAVAILABLE, f"blocked: parent {parent} is {why.split(':', 1)[0]}", -1, ()
                return UNAVAILABLE, f"waiting: parent {parent} is {why.split(':', 1)[0]}", -1, ()
            if verdict == IN_FLIGHT:
                if not (chain and depend_on_in_flight):
                    return UNAVAILABLE, f"waiting: parent {parent} is in flight", -1, ()
                jobs.update(graph.nodes[parent].active_jobs)
            elif verdict == PLANNED:
                if not chain:
                    return UNAVAILABLE, f"waiting: parent {parent} is planned in this wave", -1, ()
                wave = max(wave, frontier.wave_of[parent] + 1)
        return PLANNED, "", wave, tuple(sorted(jobs))

    for node_id in closure:
        _visit_parents_first(node_id, graph, classify, frontier.state)
    return frontier


def _visit_parents_first(node_id: str, graph: Graph, classify, classified: Mapping[str, str]) -> None:
    """Classify parents before children without deep recursion on long chains."""
    stack = [(node_id, False)]
    while stack:
        current, expanded = stack.pop()
        if current in classified:
            continue
        if expanded:
            classify(current)
            continue
        stack.append((current, True))
        for parent in graph.nodes[current].parents:
            stack.append((parent, False))
