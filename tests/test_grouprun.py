from __future__ import annotations

from pathlib import Path

import pytest

from simmgr.artifacts import is_complete
from simmgr.grouprun import order_nodes, run_group
from simmgr.logging_utils import read_jsonl
from simmgr.noderun import BLOCKED, BUILT, FAILED, SKIPPED, run_node
from simmgr.nodestore import read_node

from store_helpers import add, handle, lines


@pytest.fixture()
def nodes(tmp_path: Path) -> Path:
    return tmp_path / "nodes"


def graph(nodes: Path, log: Path, n_cohorts: int = 2, per_cohort: int = 3, **pop_extra):
    """One population, ``n_cohorts`` cohorts that each load it, ``per_cohort`` estimates that each load their cohort."""
    pop = add(nodes, "pop", {"log": str(log), **pop_extra})
    cohorts = [add(nodes, "cohort", {"log": str(log), "i": i, "use_load": True}, {"pop": pop.id}) for i in range(n_cohorts)]
    ests = [add(nodes, "est", {"log": str(log), "j": j, "use_load": True}, {"cohort": c.id}) for c in cohorts for j in range(per_cohort)]
    return pop, cohorts, ests


def test_order_puts_parents_first_and_groups_by_main_parent(nodes: Path, tmp_path: Path) -> None:
    pop, cohorts, ests = graph(nodes, tmp_path / "log")
    shuffled = [ests[0], ests[3], ests[1], cohorts[1], ests[4], pop, ests[2], cohorts[0], ests[5]]
    ordered = order_nodes([read_node(nodes, n.id) for n in shuffled])
    ids = [n.id for n in ordered]
    assert ids[0] == pop.id and set(ids[1:3]) == {c.id for c in cohorts}
    parents = [read_node(nodes, i).inputs["cohort"] for i in ids[3:]]
    assert parents == sorted(parents) and parents[:3] == [parents[0]] * 3, "estimates of one cohort are adjacent"


def test_a_group_builds_everything_and_a_second_run_skips_everything(nodes: Path, tmp_path: Path) -> None:
    log = tmp_path / "log"
    pop, cohorts, ests = graph(nodes, log)
    ids = [e.id for e in ests] + [c.id for c in cohorts] + [pop.id]
    result = run_group(nodes, ids, handle(), group_log=tmp_path / "group.jsonl")
    assert result.ok and result.counts() == {BUILT: 9}
    assert all(is_complete(nodes, i, "full") for i in ids)
    runs = [l for l in lines(log) if l.startswith("run:")]
    assert len(runs) == 9
    again = run_group(nodes, ids, handle())
    assert again.counts() == {SKIPPED: 9} and len([l for l in lines(log) if l.startswith("run:")]) == 9
    events = [e["event"] for e in read_jsonl(tmp_path / "group.jsonl")]
    assert events[0] == "group_started" and events[-1] == "group_finished" and events.count("group_node_finished") == 9


def test_parents_are_loaded_once_per_group_with_affinity(nodes: Path, tmp_path: Path) -> None:
    pop, cohorts, ests = graph(nodes, tmp_path / "log")
    ids = [pop.id] + [c.id for c in cohorts] + [e.id for e in ests]
    result = run_group(nodes, ids, handle(), cache_size=1)
    # the two cohorts load the population (1 load, 1 hit); the six estimates load their cohort: 2 loads, 4 hits
    assert (result.cache_loads, result.cache_hits) == (3, 5)


def test_without_a_cache_every_node_loads_its_parent(nodes: Path, tmp_path: Path) -> None:
    pop, cohorts, ests = graph(nodes, tmp_path / "log")
    ids = [pop.id] + [c.id for c in cohorts] + [e.id for e in ests]
    result = run_group(nodes, ids, handle(), cache_size=0)
    assert (result.cache_loads, result.cache_hits) == (8, 0)


def test_a_failed_node_blocks_only_its_descendants(nodes: Path, tmp_path: Path) -> None:
    log = tmp_path / "log"
    bad_pop = add(nodes, "pop", {"log": str(log), "fail": True})
    bad_cohort = add(nodes, "cohort", {"log": str(log)}, {"pop": bad_pop.id})
    good_pop = add(nodes, "pop", {"log": str(log), "other": 1})
    good_cohort = add(nodes, "cohort", {"log": str(log)}, {"pop": good_pop.id})
    result = run_group(nodes, [bad_cohort.id, bad_pop.id, good_cohort.id, good_pop.id], handle())
    by_id = {o.node_id: o.outcome for o in result.outcomes}
    assert by_id == {bad_pop.id: FAILED, bad_cohort.id: BLOCKED, good_pop.id: BUILT, good_cohort.id: BUILT}
    assert not result.ok


def test_duplicate_ids_run_once_and_partial_progress_resumes(nodes: Path, tmp_path: Path) -> None:
    log = tmp_path / "log"
    pop, cohorts, _ = graph(nodes, log, n_cohorts=1, per_cohort=0)
    run_node(nodes, pop.id, handle())
    result = run_group(nodes, [cohorts[0].id, pop.id, pop.id, cohorts[0].id], handle())
    assert result.counts() == {SKIPPED: 1, BUILT: 1}


def test_each_built_node_records_its_own_peak_memory(nodes: Path, tmp_path: Path) -> None:
    pop, cohorts, ests = graph(nodes, tmp_path / "log", n_cohorts=1, per_cohort=1)
    ids = [pop.id, cohorts[0].id, ests[0].id]
    run_group(nodes, ids, handle(), group_log=tmp_path / "group.jsonl")
    finished = [e for e in read_jsonl(tmp_path / "group.jsonl") if e["event"] == "group_node_finished"]
    assert len(finished) == 3 and all(e["peak_rss_gb"] > 0 and isinstance(e["peak_rss_reset"], bool) for e in finished)
    run_group(nodes, ids, handle(), group_log=tmp_path / "again.jsonl")  # skipped nodes ran nothing: no figure
    assert all("peak_rss_gb" not in e for e in read_jsonl(tmp_path / "again.jsonl") if e["event"] == "group_node_finished")
