"""Packing planned nodes into groups and Slurm arrays (integration design, section 6.4).

Pure functions over :class:`Item` records; nothing here reads the registry or the disk.

Groups (one group = one array task = the nodes one process runs in sequence)
    * A kind declared ``packing: one_per_job`` gets one group per node. This is the supported
      way to run heavy estimators on one population or sample in parallel, one Slurm job each.
    * Every other node is bucketed by ``(wave, tool, ram, cpus)``. Inside a bucket, nodes are
      ordered by ``(main parent, id)`` so siblings are adjacent (affinity: the group runner's
      cache of loaded parents then loads a shared parent once), and a group is filled until the
      sum of its members' needed minutes (prediction times the safety multiplier) would exceed
      the job time limit, or until ``max_nodes_per_group`` members.
    * A group's time is that sum, rounded up on the time ladder and capped at the limit. A node
      whose own need exceeds the limit runs alone, capped (its prediction row says so).

Arrays (one ``sbatch --array``)
    Groups of one wave with identical ``(time, ram, cpus)`` and identical dependencies form an
    array, split at ``max_array_size``.

Dependencies (chaining)
    An array depends (``afterany``) on every array that holds a parent of one of its members,
    and on the Slurm jobs of members' parents that were already in flight when planning.
    ``afterany`` and not ``afterok``: a failed parent must not hold back unrelated nodes in the
    same array; each node checks its own parents' completion markers when it starts and ends
    ``blocked`` if one is missing.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Sequence

from .resources import round_time_minutes


@dataclass(frozen=True)
class Item:
    node_id: str
    kind: str
    tool: str
    wave: int
    main_parent: str
    one_per_job: bool
    predicted_minutes: float
    need_minutes: float
    ram_gb: int
    cpus: int
    force: bool = False


@dataclass
class Group:
    group_id: str
    wave: int
    tool: str
    items: list[Item]
    time_minutes: int
    ram_gb: int
    cpus: int

    @property
    def node_ids(self) -> list[str]:
        return [i.node_id for i in self.items]


@dataclass
class Array:
    array_id: str
    wave: int
    time_minutes: int
    ram_gb: int
    cpus: int
    groups: list[Group]
    depends_on: list[str] = field(default_factory=list)  # array ids in the same plan
    depends_on_jobs: list[str] = field(default_factory=list)  # Slurm job ids outside the plan


def pack_groups(
    items: Sequence[Item],
    max_minutes: int,
    min_minutes: int = 5,
    max_nodes_per_group: int | None = None,
) -> list[Group]:
    """Groups in a deterministic order: by wave, then one-per-job nodes, then buckets."""
    if max_nodes_per_group is not None and max_nodes_per_group < 1:
        raise ValueError("max_nodes_per_group must be at least 1")
    singles = sorted((i for i in items if i.one_per_job), key=lambda i: (i.wave, i.tool, i.main_parent, i.node_id))
    buckets: dict[tuple, list[Item]] = defaultdict(list)
    for item in items:
        if not item.one_per_job:
            buckets[(item.wave, item.tool, item.ram_gb, item.cpus)].append(item)

    chunks: list[list[Item]] = [[i] for i in singles]
    for key in sorted(buckets):
        members = sorted(buckets[key], key=lambda i: (i.main_parent, i.node_id))
        current: list[Item] = []
        used = 0.0
        for item in members:
            full = max_nodes_per_group is not None and len(current) >= max_nodes_per_group
            if current and (used + item.need_minutes > max_minutes or full):
                chunks.append(current)
                current, used = [], 0.0
            current.append(item)
            used += item.need_minutes
        if current:
            chunks.append(current)

    chunks.sort(key=lambda c: (c[0].wave, not c[0].one_per_job, c[0].tool, c[0].ram_gb, c[0].cpus, c[0].main_parent, c[0].node_id))
    groups = []
    for number, chunk in enumerate(chunks, start=1):
        need = sum(i.need_minutes for i in chunk)
        time = min(round_time_minutes(need, min_minutes), int(max_minutes))
        groups.append(
            Group(f"group_{number:05d}", chunk[0].wave, chunk[0].tool, list(chunk), time, chunk[0].ram_gb, chunk[0].cpus)
        )
    return groups


def pack_arrays(
    groups: Sequence[Group],
    max_array_size: int = 1000,
    parents: Mapping[str, Iterable[str]] | None = None,
    external_jobs: Mapping[str, Iterable[str]] | None = None,
) -> list[Array]:
    """Arrays of one wave with identical ``(time, ram, cpus)`` and identical dependencies.

    When ``parents`` (and optionally ``external_jobs``) are given, a group's dependency set is the
    set of earlier arrays holding a parent of one of its nodes plus the in-flight Slurm jobs of
    those parents, and it is part of the bucket key: a group that waits on a late parent never
    holds back groups that do not. Waves are processed in ascending order, so a parent's array
    exists when its children are bucketed. Without ``parents`` only the resources split arrays.
    """
    if max_array_size < 1:
        raise ValueError("max_array_size must be at least 1")
    external_jobs = external_jobs or {}
    by_wave: dict[int, list[Group]] = defaultdict(list)
    for group in groups:
        by_wave[group.wave].append(group)
    arrays: list[Array] = []
    array_of: dict[str, str] = {}
    for wave in sorted(by_wave):
        buckets: dict[tuple, list[Group]] = defaultdict(list)
        for group in by_wave[wave]:
            dep_arrays: set[str] = set()
            dep_jobs: set[str] = set()
            if parents is not None:
                for node in group.node_ids:
                    dep_arrays.update(array_of[p] for p in parents.get(node, ()) if p in array_of)
                    dep_jobs.update(j for j in external_jobs.get(node, ()) if j)
            buckets[(group.time_minutes, group.ram_gb, group.cpus, tuple(sorted(dep_arrays)), tuple(sorted(dep_jobs)))].append(group)
        for key in sorted(buckets):
            members = buckets[key]
            for start in range(0, len(members), max_array_size):
                array = Array(f"array_{len(arrays) + 1:03d}", wave, key[0], key[1], key[2], list(members[start : start + max_array_size]))
                arrays.append(array)
                for g in array.groups:
                    for node in g.node_ids:
                        array_of[node] = array.array_id
    return arrays


def link_arrays(
    arrays: Sequence[Array],
    parents: Mapping[str, Iterable[str]],
    external_jobs: Mapping[str, Iterable[str]] | None = None,
) -> None:
    """Fill ``depends_on`` and ``depends_on_jobs`` (see the module docstring), in place."""
    array_of = {node: a.array_id for a in arrays for g in a.groups for node in g.node_ids}
    external_jobs = external_jobs or {}
    for array in arrays:
        deps: set[str] = set()
        jobs: set[str] = set()
        for group in array.groups:
            for node in group.node_ids:
                deps.update(array_of[p] for p in parents.get(node, ()) if p in array_of)
                jobs.update(j for j in external_jobs.get(node, ()) if j)
        deps.discard(array.array_id)
        array.depends_on = sorted(deps)
        array.depends_on_jobs = sorted(jobs)


def submission_order(arrays: Sequence[Array]) -> list[Array]:
    """Arrays ordered so that each comes after every array it depends on (waves ascending)."""
    by_id = {a.array_id: a for a in arrays}
    order: list[Array] = []
    placed: set[str] = set()
    for array in sorted(arrays, key=lambda a: (a.wave, a.array_id)):
        missing = [d for d in array.depends_on if d not in placed]
        if missing:
            raise ValueError(f"{array.array_id} depends on {missing}, which come later; waves are inconsistent")
        order.append(by_id[array.array_id])
        placed.add(array.array_id)
    return order
