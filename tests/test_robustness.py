"""Robustness of the Slurm path (findings of the first real run): array buckets, atomic plan files,
tolerant logs, the retry cap, submission safety, arrays cancelled while pending, the controller
lock, SIGTERM in array tasks, and re-checking recorded parent artifacts."""

from __future__ import annotations

import json
import os
import signal
import socket
import stat
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from simmgr import registry as reg
from simmgr import status as st
from simmgr.collect import collect
from simmgr.config import configured_path
from simmgr.controller_lock import ControllerBusy, controller_lock, lock_path
from simmgr.frontier import Selection
from simmgr.logging_utils import read_jsonl, read_jsonl_counted
from simmgr.nodestore import artifact_dir, claim_path, node_dir
from simmgr.packing import Item, link_arrays, pack_arrays, pack_groups
from simmgr.resources import predict_nodes
from simmgr.retry import RetryRules, retry_states, non_run_holds
from simmgr.scheduler import make_plan, read_plan, submit_plan
from simmgr.slurm import SacctCache, expand_task_spec, parse_sacct_array, parse_squeue
from simmgr.tsv import read_tsv, write_tsv

from test_collect_retry import DB, attempt_row, set_attempts, submitted, write_group_log  # noqa: F401
from test_scheduler import attempt_statuses, config_of, no_slurm, project, statuses, three_levels  # noqa: F401


def item(node_id: str, wave: int = 0, parent: str = "", minutes: float = 10.0) -> Item:
    return Item(node_id, "k", "t", wave, parent, True, minutes, minutes, 4, 1)


# --- 5: arrays split by dependency set --------------------------------------------------------


def test_one_waiting_node_does_not_hold_back_the_rest_of_an_array() -> None:
    items = [item("a0", minutes=10), item("a1", minutes=100),  # two wave-0 arrays (different times)
             item("c0", 1, "a0"), item("c1", 1, "a1"), item("c2", 1, "a0"), item("c3", 1)]
    parents = {"c0": ["a0"], "c1": ["a1"], "c2": ["a0"]}
    external = {"c3": ["777"]}
    arrays = pack_arrays(pack_groups(items, 720), 1000, parents, external)
    link_arrays(arrays, parents, external)
    wave1 = {tuple(n for g in a.groups for n in g.node_ids): (a.depends_on, a.depends_on_jobs) for a in arrays if a.wave == 1}
    assert wave1 == {("c0", "c2"): (["array_001"], []), ("c1",): (["array_002"], []), ("c3",): ([], ["777"])}
    merged = pack_arrays(pack_groups(items, 720), 1000)  # without dependencies they are one array, as before
    assert len([a for a in merged if a.wave == 1]) == 1


# --- 10, 11: tolerant reads, atomic writes ---------------------------------------------------


def test_read_jsonl_skips_and_counts_unreadable_lines(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    path.write_text('{"a": 1}\nnot json at all\n\n{"b": 2}\n{"torn": \n[1, 2]\n')
    assert read_jsonl(path) == [{"a": 1}, {"b": 2}]
    rows, bad = read_jsonl_counted(path)
    assert len(rows) == 2 and bad == 3
    assert read_jsonl(tmp_path / "missing.jsonl") == []


def test_write_tsv_is_atomic(tmp_path: Path) -> None:
    path = tmp_path / "arrays.tsv"
    write_tsv(path, [{"x": 1}], ["x"])

    def rows():
        yield {"x": 2}
        raise RuntimeError("the writer died mid-file")

    with pytest.raises(RuntimeError):
        write_tsv(path, rows(), ["x"])
    assert read_tsv(path) == [{"x": "1"}]  # the old file is intact
    assert [p.name for p in tmp_path.iterdir()] == ["arrays.tsv"]  # and no temporary file is left


# --- 12, 14: retry cap and the node's own time -----------------------------------------------


def test_not_started_attempts_do_not_count_towards_the_cap(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    config = config_of(project)
    config["retry"] = {"max_attempts": 2}
    monkeypatch.setenv("FAKE_SBATCH_RUN", "0")
    for _ in range(3):  # three attempts that never started because a neighbor took the job down
        plan = make_plan(config, Selection(node_ids=(pops["a"].id,)))
        assert plan.frontier.planned == [pops["a"].id]  # never capped
        submit_plan(config, plan.plan_id)
        set_attempts(project, pops["a"].id, status=st.NOT_STARTED)
    with reg.connect(project / DB) as conn:
        assert retry_states(conn, [pops["a"].id])[pops["a"].id].runs == 0


def test_timeout_retry_starts_from_the_nodes_own_allocation(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    (tmp_path / "fail_b").unlink()
    config, plan, rows = submitted(project, tmp_path, monkeypatch, selection=Selection(kinds=("pop",)))
    assert rows[pops["a"].id]["group_id"] == rows[pops["b"].id]["group_id"]  # both nodes share one group
    own = {r["node_id"]: float(r["allocated_time_minutes"]) for r in read_tsv(plan.plan_dir / "resource_predictions.tsv")}[pops["b"].id]
    set_attempts(project, pops["b"].id, status=st.FAILED_TIMEOUT, allocated_time_minutes=720)  # the group's budget, used up
    with reg.connect(project / DB) as conn:
        state = retry_states(conn, [pops["b"].id], configured_path(config, "plans_dir"))[pops["b"].id]
    assert state.latest["own_time_minutes"] == own < 720
    rules = RetryRules.from_config(config, policy="timeout")
    assert rules.decide(st.FAILED_TIMEOUT, state)[0]  # not refused for the group's 720 minutes
    assert not rules.decide(st.FAILED_TIMEOUT, RetryState(1, {"allocated_time_minutes": 720}))[0]  # a node alone keeps the old rule
    retry = make_plan(config, Selection(node_ids=(pops["b"].id,)), retry_policy="timeout")
    pred = {r["node_id"]: r for r in read_tsv(retry.plan_dir / "resource_predictions.tsv")}[pops["b"].id]
    factor = float(config["resources"]["timeout_retry_multiplier"])
    assert f"previous {own:g} min" in pred["prediction_reason"] and float(pred["predicted_time_minutes"]) == own * factor


from simmgr.retry import RetryState  # noqa: E402


# --- 7: non-runs are capped, recorded parents are re-checked ---------------------------------


def test_consecutive_non_runs_hold_a_node_in_until_done_loops(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path, n_cohorts=1, n_est=0)
    config = config_of(project)
    cohort = cohorts[("a", 0)].id
    monkeypatch.setenv("FAKE_SBATCH_RUN", "0")
    submit_plan(config, make_plan(config, Selection(node_ids=(pops["a"].id,))).plan_id)
    set_attempts(project, pops["a"].id, status=st.SUCCEEDED)  # the parent is done, so the cohort is plannable
    for _ in range(2):
        plan = make_plan(config, Selection(node_ids=(cohort,)))
        assert plan.frontier.planned == [cohort]
        submit_plan(config, plan.plan_id)
        set_attempts(project, cohort, status=st.BLOCKED_BY_PARENT)
    assert attempt_statuses(project, cohort) == [st.BLOCKED_BY_PARENT] * 2
    with reg.connect(project / DB) as conn:
        assert cohort in non_run_holds(conn, 2) and cohort not in non_run_holds(conn, 3)
    free = make_plan(config, Selection(node_ids=(cohort,)))  # a plain plan is the user asking again
    assert cohort in free.frontier.planned
    held = make_plan(config, Selection(node_ids=(cohort,)), respect_attempt_cap=True)
    assert not held.frontier.planned and "non-runs" in held.frontier.reason[cohort]


def test_collect_unrecords_a_parent_whose_artifact_no_longer_verifies(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path, n_cohorts=1, n_est=0)
    (tmp_path / "fail_b").unlink()
    monkeypatch.setenv("FAKE_SBATCH_RUN", "1")
    config = config_of(project)
    plan = make_plan(config, Selection(kinds=("pop",)))
    submit_plan(config, plan.plan_id)
    collect(config, probe=no_slurm)
    assert statuses(project)[pops["a"].id] == st.SUCCEEDED
    (artifact_dir(project / "nodes", pops["a"].id) / "data.txt").write_text("truncated")  # size no longer matches
    counts = collect(config, probe=no_slurm)
    assert counts["artifacts_unrecorded"] == 1
    assert statuses(project)[pops["a"].id] == st.FAILED_VALIDATION and statuses(project)[pops["b"].id] == st.SUCCEEDED
    with reg.connect(project / DB) as conn:
        assert conn.execute("SELECT artifact_path FROM nodes WHERE id = ?", (pops["a"].id,)).fetchone()[0] is None
    assert statuses(project)[cohorts[("a", 0)].id] == st.BLOCKED
    assert pops["a"].id in make_plan(config, Selection(kinds=("pop",)), retry_failed=True).frontier.planned  # rebuilt on request
    assert collect(config, probe=no_slurm).get("artifacts_unrecorded") is None  # and not flagged again


# --- 8: submission safety ----------------------------------------------------------------------


def test_attempts_exist_as_submitting_when_sbatch_runs_and_a_rejected_sbatch_leaves_none(project: Path, tmp_path: Path, monkeypatch) -> None:
    three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    config = config_of(project)
    real = subprocess.run(["which", "sbatch"], capture_output=True, text=True).stdout.strip()
    spy = tmp_path / "spy" / "sbatch"
    spy.parent.mkdir()
    spy.write_text(f'''#!{sys.executable}
import os, sqlite3, subprocess, sys
db = sqlite3.connect({str(project / DB)!r})
seen = [tuple(r) for r in db.execute("SELECT status, slurm_job_id FROM attempts")]
open({str(tmp_path / "seen.txt")!r}, "a").write(repr(seen) + "\\n")
sys.exit(subprocess.call([{real!r}, *sys.argv[1:]]))
''')
    spy.chmod(spy.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{spy.parent}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_SBATCH_RUN", "0")
    plan = make_plan(config, Selection(kinds=("pop",)))
    submit_plan(config, plan.plan_id)
    assert (tmp_path / "seen.txt").read_text().strip() == "[('submitting', None), ('submitting', None)]"
    assert set(attempt_statuses(project, n) [0] for n in statuses(project)) == {st.SUBMITTED}

    (tmp_path / "sbatch_state" / "fail_on").write_text("2")  # the next sbatch call is refused
    for n in statuses(project):
        set_attempts(project, n, status=st.FAILED_UNKNOWN)
    again = make_plan(config, Selection(kinds=("pop",)), retry_failed=True)
    result = submit_plan(config, again.plan_id)
    assert result.failed_array and all(len(attempt_statuses(project, n)) == 1 for n in statuses(project))  # nothing recorded


def test_collect_reconciles_attempts_stuck_in_submitting(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    config, plan, rows = submitted(project, tmp_path, monkeypatch, selection=Selection(kinds=("pop",)))
    old = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()

    def stick(created: str) -> None:
        with reg.connect(project / DB) as conn:
            conn.execute("UPDATE attempts SET status = 'submitting', slurm_job_id = NULL, created_at = ?, submitted_at = NULL", (created,))
            conn.commit()

    stick(datetime.now(timezone.utc).isoformat())
    collect(config, probe=no_slurm, find_job=lambda name: pytest.fail("a young attempt may still be in sbatch"))
    assert set(attempt_statuses(project, pops["a"].id)) == {st.SUBMITTING}
    stick(old)
    names = []
    collect(config, probe=no_slurm, find_job=lambda name: (names.append(name) or (None, False)))
    assert set(attempt_statuses(project, pops["a"].id)) == {st.SUBMITTING}  # Slurm could not be asked: left alone
    collect(config, probe=no_slurm, find_job=lambda name: ("4242", True))
    assert names[0] == f"simmgr_{plan.plan_id}_array_001"
    assert attempt_row(project, pops["a"].id)["status"] == st.SUBMITTED and attempt_row(project, pops["a"].id)["slurm_job_id"] == "4242"
    stick(old)
    collect(config, probe=no_slurm, find_job=lambda name: (None, True))
    assert attempt_row(project, pops["a"].id)["status"] == st.SUBMISSION_FAILED
    assert make_plan(config, Selection(kinds=("pop",))).frontier.planned  # and it comes back by itself


def test_collect_asks_slurm_outside_write_transactions(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    config, plan, rows = submitted(project, tmp_path, monkeypatch, selection=Selection(node_ids=(pops["a"].id,)))
    with reg.connect(project / DB) as conn:  # an ended single-node attempt without a memory figure: backfill asks sacct
        conn.execute("UPDATE attempts SET status = 'failed_unknown', slurm_job_id = '9'")
        conn.commit()
    seen = []

    def probe(attempt):
        other = reg.connect(project / DB)  # a second connection can write only if nobody holds the write lock
        other.execute("PRAGMA busy_timeout = 0")
        try:
            other.execute("BEGIN IMMEDIATE")
            other.rollback()
            seen.append(True)
        except Exception:
            seen.append(False)
        finally:
            other.close()
        return {}

    collect(config, probe=probe)
    assert seen and all(seen)


# --- 9: arrays cancelled while pending -------------------------------------------------------


def test_task_ranges_and_pending_cancellations_are_expanded() -> None:
    assert expand_task_spec("[1-3,5]") == ["1", "2", "3", "5"] and expand_task_spec("[1-6%2]") == [str(i) for i in range(1, 7)]
    assert expand_task_spec("7") == ["7"] and expand_task_spec("[1-9:4]") == ["1", "5", "9"]
    out = parse_sacct_array(
        "61433685_1|61433686|COMPLETED|0:0|12|\n61433685_1.batch|61433686.batch|COMPLETED|0:0|12|2048K\n"
        "61433685_[2-4]|61433685_[2-4]|CANCELLED by 99|0:0|0|\n", "61433685")
    assert out["1"]["slurm_state"] == "COMPLETED" and out["1"]["max_rss_gb"] > 0
    assert {t: out[t]["slurm_state"] for t in ("2", "3", "4")} == {t: "CANCELLED by 99" for t in "234"}
    assert parse_squeue("61_2|PENDING\n61_[3-4]|PENDING\n", "61") .keys() == {"2", "3", "4"}


def fake_slurm(tmp_path: Path, monkeypatch, sacct_out: str = "", squeue_out: str = "") -> Path:
    bin_dir = tmp_path / "slurmbin"
    bin_dir.mkdir(exist_ok=True)
    counter = tmp_path / "slurm_calls.txt"
    for name, out in (("sacct", sacct_out), ("squeue", squeue_out)):
        script = bin_dir / name
        script.write_text(f"#!{sys.executable}\nimport sys\nopen({str(counter)!r}, 'a').write('{name} ' + ' '.join(sys.argv[1:]) + '\\n')\nsys.stdout.write({out!r})\n")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    return counter


def test_sacct_is_asked_once_per_array_job_and_squeue_covers_what_it_lacks(tmp_path: Path, monkeypatch) -> None:
    counter = fake_slurm(tmp_path, monkeypatch, sacct_out="55_[1-2]|55_[1-2]|CANCELLED by 1|0:0|0|\n", squeue_out="55_3|PENDING\n")
    probe = SacctCache()
    states = [probe({"slurm_job_id": "55", "slurm_array_task_id": t}).get("slurm_state") for t in ("1", "2", "3", "4")]
    assert states == ["CANCELLED by 1", "CANCELLED by 1", "PENDING", None]
    assert len([l for l in counter.read_text().splitlines() if l.startswith("sacct")]) == 1


def test_a_job_slurm_has_no_record_of_times_out_to_failed_unknown(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    config, plan, rows = submitted(project, tmp_path, monkeypatch, selection=Selection(kinds=("pop",)))
    collect(config, probe=no_slurm)
    assert attempt_row(project, pops["a"].id)["status"] == st.SUBMITTED  # young: still waiting
    collect(config, probe=lambda a: {"unavailable": True})
    old = (datetime.now(timezone.utc) - timedelta(minutes=45)).isoformat()
    with reg.connect(project / DB) as conn:
        conn.execute("UPDATE attempts SET submitted_at = ?", (old,))
        conn.commit()
    collect(config, probe=lambda a: {"unavailable": True})  # sacct could not be run: no verdict
    assert attempt_row(project, pops["a"].id)["status"] == st.SUBMITTED
    collect(config, probe=no_slurm)
    row = attempt_row(project, pops["a"].id)
    assert row["status"] == st.FAILED_UNKNOWN and "no Slurm record" in row["exit_reason"]


def test_an_array_cancelled_while_pending_is_classified(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    config, plan, rows = submitted(project, tmp_path, monkeypatch, selection=Selection(kinds=("pop",)))
    job = attempt_row(project, pops["a"].id)["slurm_job_id"]
    fake_slurm(tmp_path, monkeypatch, sacct_out=f"{job}_[1-5]|{job}_[1-5]|CANCELLED by 1|0:0|0|\n")
    collect(config)  # the default probe: sacct per array job
    assert attempt_row(project, pops["a"].id)["status"] == st.FAILED_UNKNOWN


# --- 8: one controller ------------------------------------------------------------------------


def test_controller_lock_is_exclusive_reentrant_and_breaks_a_dead_holders_lock(project: Path, tmp_path: Path) -> None:
    config = config_of(project)
    with controller_lock(config, "first") as path:
        assert path == lock_path(config) and path.is_dir()
        with controller_lock(config, "nested"):  # run --until-done calls collect and submit
            pass
        assert path.is_dir()
        code = ("import sys; from simmgr.config import load_project_config; from simmgr.controller_lock import controller_lock, ControllerBusy\n"
                "c = load_project_config(sys.argv[1])\n"
                "try:\n    controller_lock(c).__enter__()\nexcept ControllerBusy as e:\n    print(e); sys.exit(3)\n")
        other = subprocess.run([sys.executable, "-c", code, str(project / "project_config.yaml")], capture_output=True, text=True)
        assert other.returncode == 3 and "another simmgr controller" in other.stdout and "first" in other.stdout
    assert not lock_path(config).exists()

    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    lock_path(config).mkdir()
    (lock_path(config) / "owner.json").write_text(json.dumps({"host": socket.gethostname(), "pid": dead.pid, "command": "gone"}))
    with controller_lock(config, "second"):  # a dead holder on this host: taken over
        pass
    lock_path(config).mkdir()
    (lock_path(config) / "owner.json").write_text(json.dumps({"host": "another-host", "pid": 1, "command": "far away"}))
    with pytest.raises(ControllerBusy, match="far away"):  # cannot be checked from here: never broken
        with controller_lock(config):
            pass


def test_the_cli_refuses_a_second_controller_but_not_array_tasks(project: Path, tmp_path: Path) -> None:
    three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    cfg = str(project / "project_config.yaml")
    config = config_of(project)
    with controller_lock(config, "held"):
        busy = subprocess.run([sys.executable, "-m", "simmgr.cli", "plan", "--project-config", cfg], capture_output=True, text=True)
        assert busy.returncode == 3 and "another simmgr controller" in busy.stderr
        task = subprocess.run([sys.executable, "-m", "simmgr.cli", "run-plan-task", "--project-config", cfg, "--plan", "plan_009",
                               "--array", "array_001", "--index", "1"], capture_output=True, text=True)
        assert "controller" not in task.stderr  # it fails on the missing plan, not on the lock
    free = subprocess.run([sys.executable, "-m", "simmgr.cli", "plan", "--project-config", cfg], capture_output=True, text=True)
    assert free.returncode == 0 and not lock_path(config).exists()


# --- 13: SIGTERM -------------------------------------------------------------------------------


def test_sigterm_releases_the_claim_cleans_up_and_logs_the_node(project: Path, tmp_path: Path, monkeypatch) -> None:
    from store_helpers import add
    from test_scheduler import register

    node = add(project / "nodes", "pop", {"name": "slow", "sleep": 60})
    register(project, node)
    config, plan, rows = submitted(project, tmp_path, monkeypatch)
    row = rows[node.id]
    cfg = str(project / "project_config.yaml")
    task = subprocess.Popen([sys.executable, "-m", "simmgr.cli", "run-plan-task", "--project-config", cfg, "--plan", plan.plan_id,
                             "--array", "array_001", "--index", "1"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.time() + 30
        while time.time() < deadline and not any(p.name.startswith("work-") for p in node_dir(project / "nodes", node.id).glob("*")):
            time.sleep(0.1)
        assert claim_path(project / "nodes", node.id).exists()
        task.send_signal(signal.SIGTERM)
        assert task.wait(timeout=30) == 143
    finally:
        if task.poll() is None:
            task.kill()
    assert not claim_path(project / "nodes", node.id).exists()
    assert not any(p.name.startswith("work-") for p in node_dir(project / "nodes", node.id).glob("*"))
    events = read_jsonl(project / "logs" / "groups" / f"{plan.plan_id}_{row['group_id']}.jsonl")
    finished = [e for e in events if e["event"] == "group_node_finished"]
    assert len(finished) == 1 and finished[0]["status"] == st.FAILED_UNKNOWN and finished[0]["exit_code"] == -15
    assert events[-1]["event"] == "group_terminated"
    # collect names the cause from Slurm when it can
    counts = collect(config, probe=lambda a: {"slurm_state": "TIMEOUT", "elapsed_seconds": 60})
    assert attempt_row(project, node.id)["status"] == st.FAILED_TIMEOUT and counts[st.FAILED_TIMEOUT] == 1
