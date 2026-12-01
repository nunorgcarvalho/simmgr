"""``dry_run_collect``: the updates a real ``collect`` makes, found without writing anything.

One synthetic project with attempts in every interesting state (finished, started, ended by Slurm in
several ways, lost, reconciled, built outside the scheduler, with orphan claims and new children).
The dry run is made first, on a registry whose bytes and whose project tree are then compared; a real
collect follows with the same evidence and its registry changes must be the dry run's updates.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path

import pytest

from simmgr import registry as reg
from simmgr import status as st
from simmgr.claims import OWNER_FILE
from simmgr.collect import collect, dry_run_collect
from simmgr.nodestore import claim_path
from simmgr.noderun import run_node
from simmgr.scheduler import make_plan, read_plan, submit_plan
from simmgr.sidecars import Problem  # noqa: F401  (imported to make sure the package imports cleanly)

from store_helpers import add, handle
from test_scheduler import config_of, project, register, three_levels  # noqa: F401

DB = "registry/simmgr.sqlite"
INTERVAL = 30.0


def tree_digest(root: Path) -> dict[str, str]:
    """Every file and directory under ``root`` with a hash of its bytes (directories: their kind)."""
    out = {}
    for path in sorted(root.rglob("*")):
        rel = str(path.relative_to(root))
        out[rel] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ("dir" if path.is_dir() else "other")
    return out


def table(project: Path, name: str, key: str, drop: tuple[str, ...] = ("updated_at",)) -> dict[str, dict]:
    with reg.connect(project / DB) as conn:
        return {r[key]: {c: v for c, v in dict(r).items() if c not in drop} for r in conn.execute(f"SELECT * FROM {name}")}


def changes(before: dict[str, dict], after: dict[str, dict], key: str) -> dict[str, dict]:
    out = {}
    for k in after:
        diff = {c: (before[k][c], v) for c, v in after[k].items() if c != key and before[k][c] != v}
        if diff:
            out[k] = diff
    return out


def group_log(project: Path, attempt: dict, *events: dict) -> None:
    path = project / "logs" / "groups" / f"{attempt['plan_id']}_{attempt['group_id']}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e) + "\n" for e in events))


@pytest.fixture()
def scenario(project: Path, tmp_path: Path, monkeypatch):
    """Returns (config, probe, find_job, names) with attempts in many states, evidence laid out, nothing collected."""
    (tmp_path / "fail_b").unlink(missing_ok=True)
    pops, cohorts, ests = three_levels(project, tmp_path, n_cohorts=2, n_est=1)
    (tmp_path / "fail_b").unlink(missing_ok=True)
    # children registered after the plan is made, so they have no attempt: they only change status
    extra = {"under_a": add(project / "nodes", "cohort", {"c": 90, "log": str(tmp_path / "runs")}, {"pop": pops["a"].id}),
             "under_b": add(project / "nodes", "cohort", {"c": 91, "log": str(tmp_path / "runs")}, {"pop": pops["b"].id})}
    monkeypatch.setenv("FAKE_SBATCH_RUN", "0")
    config = config_of(project)
    plan = make_plan(config, chain=True, one_node_per_group=True)
    assert submit_plan(config, plan.plan_id).ok
    register(project, *extra.values())
    rows = read_plan(plan.plan_dir)[2]  # node id -> group row (with attempt id)

    def attempt(node) -> dict:
        with reg.connect(project / DB) as conn:
            return dict(conn.execute("SELECT * FROM attempts WHERE node_id = ?", (node.id,)).fetchone())

    n = {"pop_a": pops["a"], "pop_b": pops["b"], "coh_a0": cohorts[("a", 0)], "coh_a1": cohorts[("a", 1)],
         "coh_b0": cohorts[("b", 0)], "coh_b1": cohorts[("b", 1)], "est_a0": ests[("a", 0, 0)], "est_a1": ests[("a", 1, 0)],
         "est_b0": ests[("b", 0, 0)], "est_b1": ests[("b", 1, 0)], **extra}
    a = {name: attempt(node) for name, node in n.items() if name not in extra}
    started = lambda x: {"event": "group_node_started", "attempt_id": x["attempt_id"], "timestamp": "2026-12-01T10:00:00"}  # noqa: E731

    group_log(project, a["pop_a"], started(a["pop_a"]),
              {"event": "group_node_finished", "attempt_id": a["pop_a"]["attempt_id"], "outcome": "built", "elapsed_seconds": 90.0,
               "timestamp": "2026-12-01T10:02:00"})
    group_log(project, a["pop_b"], started(a["pop_b"]))
    group_log(project, a["coh_a1"], started(a["coh_a1"]))
    group_log(project, a["coh_b1"], {"event": "group_node_started", "attempt_id": "some-other-attempt"})  # the log exists; this node never started
    # artifacts built by someone else: complete markers, attempts still submitted
    for name in ("pop_a", "coh_a0", "est_a0"):
        assert run_node(project / "nodes", n[name].id, handle()).outcome in ("built", "skipped")
    # a task that Slurm killed leaves its claim behind
    claim = claim_path(project / "nodes", n["pop_b"].id)
    claim.mkdir(parents=True)
    (claim / OWNER_FILE).write_text(json.dumps({"slurm_job_id": a["pop_b"]["slurm_job_id"], "slurm_array_task_id": a["pop_b"]["slurm_array_task_id"], "token": "t"}))
    with reg.connect(project / DB) as conn:  # a submission that stopped around sbatch, and a job Slurm forgot
        conn.execute("UPDATE attempts SET status = 'submitting', slurm_job_id = NULL, created_at = '2020-01-01T00:00:00+00:00' WHERE node_id = ?", (n["est_b1"].id,))
        conn.execute("UPDATE attempts SET submitted_at = '2020-01-01T00:00:00+00:00' WHERE node_id = ?", (n["est_b0"].id,))
        conn.commit()

    states = {
        a["pop_a"]["node_id"]: {"slurm_state": "COMPLETED", "max_rss_gb": 1.5, "elapsed_seconds": 120},
        a["pop_b"]["node_id"]: {"slurm_state": "OUT_OF_MEMORY", "max_rss_gb": 7.0, "elapsed_seconds": 200},
        a["coh_a1"]["node_id"]: {"slurm_state": "RUNNING"},
        a["coh_b0"]["node_id"]: {"slurm_state": "COMPLETED"},
        a["coh_b1"]["node_id"]: {"slurm_state": "TIMEOUT", "elapsed_seconds": 600},
        a["est_a1"]["node_id"]: {"slurm_state": "PENDING"},
    }
    probe = lambda attempt: states.get(attempt["node_id"], {})  # noqa: E731
    find_job = lambda name: ("4242", True)  # noqa: E731
    return config, probe, find_job, {name: node.id for name, node in n.items()}


def test_the_dry_run_equals_what_a_real_collect_then_does_and_writes_nothing(project: Path, scenario) -> None:
    config, probe, find_job, names = scenario
    attempts_before, nodes_before = table(project, "attempts", "attempt_id"), table(project, "nodes", "id")
    registry_bytes = (project / DB).read_bytes()
    files_before = tree_digest(project)

    dry = dry_run_collect(config, probe=probe, find_job=find_job, interval=INTERVAL)

    assert (project / DB).read_bytes() == registry_bytes  # byte-identical
    assert tree_digest(project) == files_before  # nothing else written, nothing removed (claims included)

    real_counts = collect(config, probe=probe, find_job=find_job, interval=INTERVAL)
    attempts_after, nodes_after = table(project, "attempts", "attempt_id"), table(project, "nodes", "id")
    assert dry.attempts == changes(attempts_before, attempts_after, "attempt_id")
    assert dry.nodes == changes(nodes_before, nodes_after, "id")
    assert dry.counts == real_counts
    assert not claim_path(project / "nodes", names["pop_b"]).exists()  # the real collect removed it; the dry run named it
    assert dry.claims_to_release == [names["pop_b"]]
    assert len(dry.plans_to_assess) == 1

    # the states the scenario was built to show
    def status_of(name: str) -> str | None:
        return dry.attempt_status(next(k for k, v in attempts_after.items() if v["node_id"] == names[name]))

    assert status_of("pop_a") == st.SUCCEEDED and status_of("coh_a0") == st.SUCCEEDED and status_of("est_a0") == st.SUCCEEDED
    assert status_of("pop_b") == st.FAILED_OOM and status_of("coh_a1") == st.RUNNING
    assert status_of("coh_b0") == st.FAILED_UNKNOWN and status_of("coh_b1") == st.NOT_STARTED
    assert status_of("est_a1") is None  # still submitted: nothing to change
    assert status_of("est_b0") == st.FAILED_UNKNOWN  # Slurm has no record of the job after a long time
    assert status_of("est_b1") == st.SUBMITTED  # reconciled: the job was found by name
    # statuses of nodes that have no attempt follow from their parents, as in a real collect
    assert dry.node_status(names["under_b"]) == st.BLOCKED and dry.node_status(names["under_a"]) == st.READY
    assert dry.counts["claims_released"] == 1
    pop_a = next(k for k, v in attempts_after.items() if v["node_id"] == names["pop_a"])
    assert dry.attempts[pop_a]["max_rss_gb"] == (None, 1.5) and dry.attempts[pop_a]["max_rss_source"] == (None, "slurm")


def test_a_second_dry_run_and_a_dry_run_after_collect_agree_with_the_registry(project: Path, scenario) -> None:
    config, probe, find_job, _ = scenario
    first = dry_run_collect(config, probe=probe, find_job=find_job, interval=INTERVAL)
    again = dry_run_collect(config, probe=probe, find_job=find_job, interval=INTERVAL)
    assert first == again  # no state of its own
    collect(config, probe=probe, find_job=find_job, interval=INTERVAL)
    after = dry_run_collect(config, probe=probe, find_job=find_job, interval=INTERVAL)
    assert after.attempts == {} and after.nodes == {} and after.claims_to_release == []  # nothing left to collect


def test_the_dry_run_works_on_a_project_that_cannot_be_written(project: Path, scenario) -> None:
    config, probe, find_job, _ = scenario
    expected = dry_run_collect(config, probe=probe, find_job=find_job, interval=INTERVAL)
    paths = [project, *project.rglob("*")]
    modes = {p: p.stat().st_mode for p in paths}
    try:
        for p in paths:
            p.chmod(modes[p] & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        if os.access(project / DB, os.W_OK):
            pytest.skip("the file system does not enforce read-only permissions here")
        assert dry_run_collect(config, probe=probe, find_job=find_job, interval=INTERVAL) == expected
    finally:
        for p in sorted(paths, key=lambda q: len(q.parts)):
            p.chmod(modes[p])


def test_connect_readonly_refuses_writes_and_does_not_create_a_registry(project: Path, tmp_path: Path) -> None:
    with reg.connect_readonly(project / DB) as conn:
        with pytest.raises(Exception, match="readonly|read-only|query_only"):
            conn.execute("UPDATE nodes SET status = 'ready'")
    with pytest.raises(FileNotFoundError):
        reg.connect_readonly(tmp_path / "nothing" / "simmgr.sqlite")
    assert not (tmp_path / "nothing").exists()
