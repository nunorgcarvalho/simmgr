from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from simmgr import status as st
from simmgr.artifacts import is_complete, new_work_dir, read_marker
from simmgr.claims import try_claim, owner_info
from simmgr.nodestore import artifact_dir, claim_path, events_path, node_dir
from simmgr.noderun import BLOCKED, BUILT, CLAIMED, FAILED, SKIPPED, ParentCache, run_node
from simmgr.logging_utils import read_jsonl
from simmgr.tool import ToolError

from store_helpers import add, handle, lines, run_together


@pytest.fixture()
def nodes(tmp_path: Path) -> Path:
    return tmp_path / "nodes"


def chain(nodes: Path, log: Path, **extra):
    pop = add(nodes, "pop", {"log": str(log), **extra})
    cohort = add(nodes, "cohort", {"log": str(log)}, {"pop": pop.id})
    est = add(nodes, "est", {"log": str(log)}, {"cohort": cohort.id})
    return pop, cohort, est


def event_names(nodes: Path, node_id: str) -> list[str]:
    return [e["event"] for e in read_jsonl(events_path(nodes, node_id))]


def test_build_then_second_run_is_skipped(nodes: Path, tmp_path: Path) -> None:
    log = tmp_path / "log"
    node = add(nodes, "pop", {"log": str(log)})
    first = run_node(nodes, node.id, handle())
    assert first.outcome == BUILT and first.status == st.SUCCEEDED and first.ok
    assert is_complete(nodes, node.id)
    marker = read_marker(nodes, node.id)
    assert marker["summary"] == {"made": "pop", "n_inputs": 0}
    assert marker["tool"] == "counting" and marker["tool_version"] == "counting-1"
    assert marker["owner"]["pid"] == os.getpid() and marker["elapsed_seconds"] >= 0
    assert set(marker["files"]) == {"data.txt", "sub/more.txt"}
    second = run_node(nodes, node.id, handle())
    assert second.outcome == SKIPPED and second.ok and second.status == st.SUCCEEDED
    assert len(lines(log)) == 1, "the tool ran once"
    assert read_marker(nodes, node.id) == marker, "the artifact was not touched"
    assert not claim_path(nodes, node.id).exists()
    assert event_names(nodes, node.id) == ["claimed", "started", "working", "succeeded", "released", "skipped"]


def test_events_carry_the_tools_own_events_and_identity(nodes: Path, tmp_path: Path) -> None:
    node = add(nodes, "pop", {"log": str(tmp_path / "log")})
    run_node(nodes, node.id, handle())
    events = read_jsonl(events_path(nodes, node.id))
    working = next(e for e in events if e["event"] == "working")
    assert working["node_id"] == node.id and working["kind"] == "pop" and working["pid"] == os.getpid()
    assert all("timestamp" in e and "host" in e for e in events)


def test_a_node_with_a_missing_parent_is_blocked_and_leaves_nothing(nodes: Path, tmp_path: Path) -> None:
    log = tmp_path / "log"
    pop, cohort, _ = chain(nodes, log)
    outcome = run_node(nodes, cohort.id, handle())
    assert outcome.outcome == BLOCKED and not outcome.ok and outcome.status is None
    assert outcome.detail["missing_parents"] == {"pop": pop.id}
    assert lines(log) == []
    assert not claim_path(nodes, cohort.id).exists() and not artifact_dir(nodes, cohort.id).exists()
    assert event_names(nodes, cohort.id) == ["blocked"]


def test_a_chain_runs_parent_first_and_passes_artifacts(nodes: Path, tmp_path: Path) -> None:
    pop, cohort, est = chain(nodes, tmp_path / "log")
    for node in (pop, cohort, est):
        assert run_node(nodes, node.id, handle()).outcome == BUILT
    assert read_marker(nodes, est.id)["summary"]["n_inputs"] == 1
    assert (artifact_dir(nodes, est.id) / "data.txt").read_text() == "est:['cohort']\n"


def test_a_tool_failure_is_reported_and_leaves_no_artifact_claim_or_work_dir(nodes: Path, tmp_path: Path) -> None:
    node = add(nodes, "pop", {"log": str(tmp_path / "log"), "fail": True})
    outcome = run_node(nodes, node.id, handle())
    assert outcome.outcome == FAILED and outcome.status == st.FAILED_SIMULATOR_ERROR and not outcome.ok
    assert "failed on purpose" in outcome.reason
    assert not is_complete(nodes, node.id) and not artifact_dir(nodes, node.id).exists()
    assert not claim_path(nodes, node.id).exists() and not list(node_dir(nodes, node.id).glob("work-*"))
    failed = [e for e in read_jsonl(events_path(nodes, node.id)) if e["event"] == "failed"]
    assert failed[0]["status"] == st.FAILED_SIMULATOR_ERROR and "Traceback" in failed[0]["traceback"]
    # the node is free to be retried
    assert run_node(nodes, node.id, handle()).outcome == FAILED


def test_invalid_output_is_a_validation_failure(nodes: Path, tmp_path: Path) -> None:
    node = add(nodes, "pop", {"log": str(tmp_path / "log"), "bad": True})
    outcome = run_node(nodes, node.id, handle())
    assert outcome.outcome == FAILED and outcome.status == st.FAILED_VALIDATION and "reserved" in outcome.reason
    assert not artifact_dir(nodes, node.id).exists()


def test_an_undeclared_kind_is_an_error_not_an_outcome(nodes: Path) -> None:
    from simmgr.identity import make_node
    from simmgr.nodestore import write_node

    node = make_node("mystery", "x/1", 1, {})
    write_node(nodes, node)
    with pytest.raises(ToolError, match="no node kind"):
        run_node(nodes, node.id, handle())


def test_a_claimed_node_is_not_run(nodes: Path, tmp_path: Path) -> None:
    log = tmp_path / "log"
    node = add(nodes, "pop", {"log": str(log)})
    node_dir(nodes, node.id).mkdir(parents=True, exist_ok=True)
    held = try_claim(claim_path(nodes, node.id))
    outcome = run_node(nodes, node.id, handle())
    assert outcome.outcome == CLAIMED and not outcome.ok
    assert lines(log) == [] and not artifact_dir(nodes, node.id).exists()
    assert held.still_held(), "the other owner's claim is untouched"
    held.release()
    assert run_node(nodes, node.id, handle()).outcome == BUILT


def test_a_crashed_builder_is_taken_over(nodes: Path, tmp_path: Path) -> None:
    """A dead owner's claim and half-written work directory do not block the node."""
    log = tmp_path / "log"
    node = add(nodes, "pop", {"log": str(log)})
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    node_dir(nodes, node.id).mkdir(parents=True, exist_ok=True)
    crashed = try_claim(claim_path(nodes, node.id), owner={**owner_info(), "pid": dead.pid}, heartbeat_interval=3600)
    crashed._stop.set()
    work = new_work_dir(nodes, node.id, "deadbeef")
    (work / "data.txt").write_text("half")
    assert run_node(nodes, node.id, handle()).outcome == BUILT
    assert is_complete(nodes, node.id, "full") and not work.exists()


def test_a_damaged_artifact_is_rebuilt_but_an_intact_one_is_not(nodes: Path, tmp_path: Path) -> None:
    log = tmp_path / "log"
    node = add(nodes, "pop", {"log": str(log)})
    run_node(nodes, node.id, handle())
    (artifact_dir(nodes, node.id) / "data.txt").write_text("truncated?")
    assert not is_complete(nodes, node.id)
    assert run_node(nodes, node.id, handle()).outcome == BUILT
    assert is_complete(nodes, node.id, "full") and len(lines(log)) == 2


def test_force_rebuilds_a_complete_node(nodes: Path, tmp_path: Path) -> None:
    log = tmp_path / "log"
    node = add(nodes, "pop", {"log": str(log)})
    run_node(nodes, node.id, handle())
    first = read_marker(nodes, node.id)["created_at"]
    assert run_node(nodes, node.id, handle(), force=True).outcome == BUILT
    assert len(lines(log)) == 2 and is_complete(nodes, node.id, "full")
    assert not list(node_dir(nodes, node.id).glob("artifact.replaced-*"))
    assert read_marker(nodes, node.id)["created_at"] >= first


def test_a_lost_claim_discards_the_output(nodes: Path, tmp_path: Path) -> None:
    """If the claim was broken as stale during the build, the slow owner must not publish."""
    node = add(nodes, "pop", {"log": str(tmp_path / "log")})
    tool = handle()
    real_run = tool.tool.run

    def run_and_lose_claim(kind, spec, inputs, out, ctx):
        real_run(kind, spec, inputs, out, ctx)
        (claim_path(nodes, ctx.node_id) / "owner.json").write_text(json.dumps({"token": "someone-else"}))

    tool.tool = type("T", (), {"name": "counting", "kinds": tool.tool.kinds, "run": staticmethod(run_and_lose_claim)})()
    outcome = run_node(nodes, node.id, tool)
    assert outcome.outcome == CLAIMED and "claim lost" in outcome.reason
    assert not artifact_dir(nodes, node.id).exists() and not list(node_dir(nodes, node.id).glob("work-*"))
    assert "claim_lost" in event_names(nodes, node.id)


def test_the_loader_goes_through_the_cache(nodes: Path, tmp_path: Path) -> None:
    pop, cohort, _ = chain(nodes, tmp_path / "log")
    cohort = add(nodes, "cohort", {"log": str(tmp_path / "log"), "use_load": True}, {"pop": pop.id})
    run_node(nodes, pop.id, handle())
    cache = ParentCache(2)
    run_node(nodes, cohort.id, handle(), cache=cache)
    assert cache.loads == 1 and pop.id in cache
    assert "parent_loaded" in event_names(nodes, cohort.id)


def test_parent_cache_is_an_lru() -> None:
    from simmgr.tool import Artifact

    cache = ParentCache(2)
    tool = handle()
    arts = [Artifact(c * 16, "cohort", Path("."), {}) for c in "abc"]
    for a in arts[:2]:
        cache.get(tool, a)
    cache.get(tool, arts[0])  # a is now the most recent
    cache.get(tool, arts[2])  # evicts b
    assert (arts[0].node_id in cache, arts[1].node_id in cache, arts[2].node_id in cache) == (True, False, True)
    assert (cache.loads, cache.hits, len(cache)) == (3, 1, 2)
    off = ParentCache(0)
    off.get(tool, arts[0]), off.get(tool, arts[0])
    assert (off.loads, off.hits, len(off)) == (2, 0, 0)


def test_default_run_context_has_no_loader() -> None:
    from simmgr.tool import Artifact, RunContext

    with pytest.raises(ToolError, match="no loader"):
        RunContext("n", "k").load(Artifact("n", "k", Path("."), {}))


def _try_build(nodes: str, node_id: str):
    out = run_node(Path(nodes), node_id, handle())
    return out.outcome


def test_concurrent_processes_build_a_node_once(nodes: Path, tmp_path: Path) -> None:
    log = tmp_path / "log"
    node = add(nodes, "pop", {"log": str(log), "sleep": 0.6})
    outcomes = run_together(_try_build, (str(nodes), node.id), n=8)
    assert outcomes.count(BUILT) == 1, outcomes
    assert set(outcomes) <= {BUILT, CLAIMED, SKIPPED}
    assert len(lines(log)) == 1, "the tool ran exactly once across all processes"
    assert is_complete(nodes, node.id, "full") and not claim_path(nodes, node.id).exists()
    assert not list(node_dir(nodes, node.id).glob("work-*"))


def test_a_child_records_its_parents_content_so_a_changed_rebuild_shows_as_stale(nodes: Path, tmp_path: Path) -> None:
    from simmgr.artifacts import artifact_digest, stale_inputs
    from simmgr.atomic_io import atomic_write_json
    from simmgr.nodestore import marker_path

    pop, cohort, est = chain(nodes, tmp_path / "log")
    for node in (pop, cohort, est):
        assert run_node(nodes, node.id, handle()).outcome == BUILT
    assert read_marker(nodes, cohort.id)["inputs"] == {pop.id: artifact_digest(read_marker(nodes, pop.id))}
    assert read_marker(nodes, pop.id)["inputs"] == {}
    assert stale_inputs(nodes, cohort.id) == [] and stale_inputs(nodes, est.id) == []
    # a forced rebuild of a correct tool gives the same content: the child stays fresh
    assert run_node(nodes, pop.id, handle(), force=True).outcome == BUILT
    assert stale_inputs(nodes, cohort.id) == []
    # a rebuild that differs (here: the parent's recorded content changed) flags the direct child only
    marker = read_marker(nodes, pop.id)
    marker["files"]["data.txt"]["sha256"] = "0" * 64
    atomic_write_json(marker_path(nodes, pop.id), marker)
    assert stale_inputs(nodes, cohort.id) == [pop.id] and stale_inputs(nodes, est.id) == []
