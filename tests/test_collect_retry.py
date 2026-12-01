"""Status collection (stderr, group timeouts, memory, assessment), retry rules and per-kind resource models.

The classification tests are the node-based ports of the old pipeline's ``test_workflow.py``
(group timeout keeps completed nodes and marks the rest unstarted; Slurm stderr OOM overrides a
SIGKILL terminal event). Slurm is faked through the collect probe.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from simmgr import registry as reg
from simmgr import status as st
from simmgr.collect import collect
from simmgr.frontier import Selection
from simmgr.resources import learn_resources_by_kind, predict_nodes
from simmgr.retry import RetryRules, RetryState
from simmgr.scheduler import make_plan, read_plan, run_until_done, submit_plan
from simmgr.slurm import classify_stderr, slurm_stderr_path
from simmgr.tsv import read_tsv

from test_scheduler import attempt_statuses, config_of, no_slurm, project, statuses, three_levels  # noqa: F401

DB = "registry/simmgr.sqlite"


def write_group_log(project: Path, plan_id: str, group_id: str, *events: dict) -> None:
    path = project / "logs" / "groups" / f"{plan_id}_{group_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e) + "\n" for e in events))


def submitted(project: Path, tmp_path: Path, monkeypatch, *, selection=Selection(), **plan_options):
    """Plan and submit with a fake sbatch that does not run the tasks; returns (config, plan, rows by node)."""
    monkeypatch.setenv("FAKE_SBATCH_RUN", "0")
    config = config_of(project)
    plan = make_plan(config, selection, **plan_options)
    submit_plan(config, plan.plan_id)
    return config, plan, read_plan(plan.plan_dir)[2]


def attempt_row(project: Path, node_id: str, n: int = -1) -> dict:
    with reg.connect(project / DB) as conn:
        found = [dict(r) for r in conn.execute("SELECT * FROM attempts WHERE node_id = ? ORDER BY attempt", (node_id,))]
    return found[n]


def set_attempts(project: Path, node_id: str, **columns) -> None:
    with reg.connect(project / DB) as conn:
        for key, value in columns.items():
            conn.execute(f"UPDATE attempts SET {key} = ? WHERE node_id = ?", (value, node_id))
        conn.commit()
        reg.refresh_statuses(conn, [node_id])
        conn.commit()


# --- stderr -----------------------------------------------------------------------------------


@pytest.mark.parametrize("text,expected", [
    ("slurmstepd: error: Detected 1 oom_kill event in StepId=1.batch", st.FAILED_OOM),
    ("MemoryError", st.FAILED_OOM),
    ("srun: error: Out of memory", st.FAILED_OOM),
    ("slurmstepd: error: *** JOB 7 ON host CANCELLED AT 2026-01-01 DUE TO TIME LIMIT ***", st.FAILED_TIMEOUT),
    ("slurmstepd: error: *** JOB 7 ON host CANCELLED AT 2026-01-01 DUE TO NODE FAILURE ***", st.FAILED_NODE),
    ("CANCELLED DUE TO PREEMPTION", st.FAILED_NODE),
    ("Traceback ... ValueError: bad spec for the room", None),  # "room" is not "oom"
    ("an ordinary warning, a timeout in a download retry", None),
])
def test_stderr_classes(text: str, expected) -> None:
    assert classify_stderr(text) == expected


def test_oom_takes_precedence_over_the_time_limit_message() -> None:
    assert classify_stderr("oom_kill event\nCANCELLED DUE TO TIME LIMIT") == st.FAILED_OOM


# --- classification, ported ---------------------------------------------------------------------


def test_group_timeout_keeps_completed_nodes_and_marks_the_rest_unstarted(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    (tmp_path / "fail_b").unlink()
    config, plan, rows = submitted(project, tmp_path, monkeypatch)
    assert {r["group_id"] for r in rows.values()} == {rows[pops["a"].id]["group_id"]}  # one group
    first = rows[pops["a"].id]
    write_group_log(
        project, plan.plan_id, first["group_id"],
        {"event": "group_node_started", "attempt_id": first["attempt_id"]},
        {"event": "group_node_finished", "attempt_id": first["attempt_id"], "outcome": "built", "elapsed_seconds": 12.0},
    )
    counts = collect(config, probe=lambda a: {"slurm_state": "TIMEOUT", "exit_code": 0, "elapsed_seconds": 3600})
    assert counts == {st.SUCCEEDED: 1, st.NOT_STARTED: 1}
    assert attempt_statuses(project, pops["b"].id) == [st.NOT_STARTED]


def test_slurm_stderr_oom_overrides_a_sigkill_terminal_event(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    (tmp_path / "fail_b").unlink()
    config, plan, rows = submitted(project, tmp_path, monkeypatch, one_node_per_group=True)
    node = pops["a"].id
    attempt = attempt_row(project, node)
    write_group_log(
        project, plan.plan_id, attempt["group_id"],
        {"event": "group_node_started", "attempt_id": attempt["attempt_id"]},
        {"event": "group_node_finished", "attempt_id": attempt["attempt_id"], "outcome": "failed",
         "status": st.FAILED_SIMULATOR_ERROR, "exit_code": -9, "elapsed_seconds": 5.0},
    )
    err = slurm_stderr_path(config, attempt)
    err.parent.mkdir(parents=True, exist_ok=True)
    err.write_text("slurmstepd: error: Detected 1 oom_kill event\n")
    assert collect(config, probe=no_slurm)[st.FAILED_OOM] == 1
    assert attempt_row(project, node)["status"] == st.FAILED_OOM
    assert "stderr" in attempt_row(project, node)["exit_reason"]


def test_group_stderr_is_not_blamed_on_a_node_that_failed_earlier_on_its_own(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    config, plan, rows = submitted(project, tmp_path, monkeypatch)
    a, b = rows[pops["a"].id], rows[pops["b"].id]
    first, second = sorted([a, b], key=lambda r: int(r["group_order"]))
    write_group_log(
        project, plan.plan_id, a["group_id"],
        {"event": "group_node_started", "attempt_id": first["attempt_id"]},
        {"event": "group_node_finished", "attempt_id": first["attempt_id"], "outcome": "failed",
         "status": st.FAILED_SIMULATOR_ERROR, "exit_code": 1},
        {"event": "group_node_started", "attempt_id": second["attempt_id"]},  # then the task ran out of memory
    )
    attempt = attempt_row(project, second["node_id"])
    err = slurm_stderr_path(config, attempt)
    err.parent.mkdir(parents=True, exist_ok=True)
    err.write_text("slurmstepd: error: Detected 1 oom_kill event\n")
    collect(config, probe=lambda a: {"slurm_state": "FAILED", "exit_code": 137})
    assert attempt_row(project, first["node_id"])["status"] == st.FAILED_SIMULATOR_ERROR
    assert attempt_row(project, second["node_id"])["status"] == st.FAILED_OOM  # generic FAILED, refined by stderr


def test_a_specific_sacct_class_wins_over_stderr(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    config, plan, rows = submitted(project, tmp_path, monkeypatch, one_node_per_group=True)
    attempt = attempt_row(project, pops["a"].id)
    write_group_log(project, plan.plan_id, attempt["group_id"], {"event": "group_node_started", "attempt_id": attempt["attempt_id"]})
    err = slurm_stderr_path(config, attempt)
    err.parent.mkdir(parents=True, exist_ok=True)
    err.write_text("oom_kill\n")
    collect(config, probe=lambda a: {"slurm_state": "TIMEOUT"})
    assert attempt_row(project, pops["a"].id)["status"] == st.FAILED_TIMEOUT


# --- memory and assessment ------------------------------------------------------------------------


def test_peak_memory_is_recorded_for_single_node_groups_and_backfilled(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    (tmp_path / "fail_b").unlink()
    config, plan, rows = submitted(project, tmp_path, monkeypatch, one_node_per_group=True)
    for r in rows.values():
        write_group_log(
            project, plan.plan_id, r["group_id"],
            {"event": "group_node_started", "attempt_id": r["attempt_id"]},
            {"event": "group_node_finished", "attempt_id": r["attempt_id"], "outcome": "built", "elapsed_seconds": 30.0},
        )
    lagging = {"slurm_state": "RUNNING", "max_rss_gb": None}  # sacct has not caught up when the log says done
    collect(config, probe=lambda a: lagging)
    assert attempt_row(project, pops["a"].id)["max_rss_gb"] is None
    ready = {"slurm_state": "COMPLETED", "max_rss_gb": 3.25, "elapsed_seconds": 120}
    assert collect(config, probe=lambda a: ready)["memory_backfilled"] == 2
    row = attempt_row(project, pops["a"].id)
    assert (row["max_rss_gb"], row["max_rss_source"]) == (3.25, "slurm")
    assert "memory_backfilled" not in collect(config, probe=lambda a: ready)  # not probed again

    # a task that ran several nodes has one peak for all of them: each member gets it as an upper bound
    config2, plan2, rows2 = submitted(project, tmp_path, monkeypatch, force=[pops["a"].id, pops["b"].id])
    assert len({r["group_id"] for r in rows2.values()}) == 1
    write_group_log(project, plan2.plan_id, next(iter(rows2.values()))["group_id"],
                    *({"event": "group_node_finished", "attempt_id": r["attempt_id"], "outcome": "built"} for r in rows2.values()))
    collect(config2, probe=lambda a: ready)
    assert attempt_row(project, pops["a"].id, 0)["max_rss_gb"] == 3.25  # the first plan's figure, untouched
    assert attempt_row(project, pops["a"].id, -1)["attempt_id"] != attempt_row(project, pops["a"].id, 0)["attempt_id"]
    last = attempt_row(project, pops["a"].id, -1)
    assert (last["max_rss_gb"], last["max_rss_source"]) == (3.25, "group_peak")


def test_resource_assessment_compares_predictions_with_observations(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    config, plan, rows = submitted(project, tmp_path, monkeypatch, one_node_per_group=True)
    ids = {n: attempt_row(project, pops[n].id) for n in "ab"}
    write_group_log(project, plan.plan_id, ids["a"]["group_id"],
                    {"event": "group_node_started", "attempt_id": ids["a"]["attempt_id"]},
                    {"event": "group_node_finished", "attempt_id": ids["a"]["attempt_id"], "outcome": "built", "elapsed_seconds": 60.0})
    write_group_log(project, plan.plan_id, ids["b"]["group_id"], {"event": "group_node_started", "attempt_id": ids["b"]["attempt_id"]})
    states = {ids["a"]["slurm_array_task_id"]: {"slurm_state": "COMPLETED", "max_rss_gb": 1.0, "elapsed_seconds": 120}, ids["b"]["slurm_array_task_id"]: {"slurm_state": "OUT_OF_MEMORY"}}
    collect(config, probe=lambda a: states[a["slurm_array_task_id"]])
    table = {r["node_id"]: r for r in read_tsv(plan.plan_dir / "resource_assessment.tsv")}
    assert table[pops["a"].id]["kind"] == "pop" and table[pops["a"].id]["observed_max_rss_gb"] == "1.0000"
    assert table[pops["a"].id]["verdict"] in {"ok", "over_allocated"}
    assert table[pops["b"].id]["verdict"] == "oom"
    assert table[pops["a"].id]["resource_model_id"] == "fallback"


# --- retry rules --------------------------------------------------------------------------------------


def rules(**kw) -> RetryRules:
    return RetryRules.from_config({"resources": {"max_ram_gb": 128, "max_job_time_minutes": 720}, **kw.pop("config", {})}, **kw)


def state(runs=1, **latest) -> RetryState:
    return RetryState(runs, latest)


def test_retry_rules_decisions() -> None:
    plain = rules()
    assert plain.decide(st.NOT_STARTED, state())[0] and plain.decide(st.FAILED_NODE, state())[0]  # automatic
    assert not plain.decide(st.FAILED_SIMULATOR_ERROR, state())[0]
    assert not plain.decide(st.FAILED_OOM, state())[0]
    assert rules(retry_failed=True).decide(st.FAILED_SIMULATOR_ERROR, state())[0]
    oom = rules(policy="oom")
    assert oom.decide(st.FAILED_OOM, state(allocated_ram_gb=8))[0]
    assert not oom.decide(st.FAILED_TIMEOUT, state(allocated_time_minutes=60))[0]
    assert rules(policy="auto").decide(st.FAILED_TIMEOUT, state(allocated_time_minutes=60))[0]
    assert rules(policy="auto").escalation == "auto" and oom.escalation == "oom" and plain.escalation is None


def test_retry_cap_and_ceiling() -> None:
    plain = rules()
    ok, why = plain.decide(st.NOT_STARTED, state(runs=3))
    assert not ok and "retry cap" in why
    assert rules(retry_failed=True).decide(st.FAILED_SIMULATOR_ERROR, state(runs=9))[0]  # a user's single --retry-failed
    assert not rules(retry_failed=True, cap_explicit=True).decide(st.FAILED_SIMULATOR_ERROR, state(runs=3))[0]  # an until-done loop
    assert rules(config={"retry": {"max_attempts": None}}).decide(st.NOT_STARTED, state(runs=50))[0]
    ok, why = rules(policy="oom").decide(st.FAILED_OOM, state(allocated_ram_gb=128))
    assert not ok and "memory ceiling" in why
    assert not rules(retry_failed=True).decide(st.FAILED_TIMEOUT, state(allocated_time_minutes=720))[0]
    assert rules(config={"retry": {"auto": [st.FAILED_OOM]}}).escalation == "oom"
    with pytest.raises(ValueError, match="non-failed"):
        rules(config={"retry": {"auto": [st.SUCCEEDED]}})


def test_not_started_nodes_come_back_by_themselves_but_other_failures_wait(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    (tmp_path / "fail_b").unlink()
    config, plan, rows = submitted(project, tmp_path, monkeypatch)
    first = rows[pops["a"].id]
    write_group_log(project, plan.plan_id, first["group_id"], {"event": "group_node_started", "attempt_id": first["attempt_id"]})
    collect(config, probe=lambda a: {"slurm_state": "OUT_OF_MEMORY"})
    assert statuses(project)[pops["a"].id] == st.FAILED_OOM and statuses(project)[pops["b"].id] == st.NOT_STARTED
    again = make_plan(config)
    assert again.frontier.planned == [pops["b"].id]  # no flag: the neighbor's failure was not this node's
    assert "failed_oom" in again.frontier.reason[pops["a"].id]

    # the OOM node is retried with its policy: more memory than the failed allocation
    allocated = attempt_row(project, pops["a"].id)["allocated_ram_gb"]
    oom = make_plan(config, retry_policy="oom")
    assert set(oom.frontier.planned) == {pops["a"].id, pops["b"].id}
    pred = {r["node_id"]: r for r in read_tsv(oom.plan_dir / "resource_predictions.tsv")}
    assert float(pred[pops["a"].id]["predicted_ram_gb"]) >= 2 * allocated and pred[pops["a"].id]["prediction_reason"].startswith("retry after OOM")
    assert float(pred[pops["b"].id]["predicted_ram_gb"]) < 2 * allocated


def test_the_attempt_cap_stops_automatic_retries_and_until_done_loops(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    config = config_of(project)
    config["retry"] = {"max_attempts": 2}
    monkeypatch.setenv("FAKE_SBATCH_RUN", "0")
    for _ in range(2):  # two attempts of pop a lost to node failures
        plan = make_plan(config, Selection(node_ids=(pops["a"].id,)))
        submit_plan(config, plan.plan_id)
        set_attempts(project, pops["a"].id, status=st.FAILED_NODE)
    assert not make_plan(config, Selection(node_ids=(pops["a"].id,)), retry_policy=None).frontier.planned
    explicit = make_plan(config, Selection(node_ids=(pops["a"].id,)), retry_failed=True)
    assert explicit.frontier.planned == [pops["a"].id]  # one explicit ask ignores the cap
    capped = make_plan(config, Selection(node_ids=(pops["a"].id,)), retry_failed=True, respect_attempt_cap=True)
    assert not capped.frontier.planned and "retry cap" in capped.frontier.reason[pops["a"].id]


def test_until_done_does_not_loop_on_a_deterministic_failure(project: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_SBATCH_RUN", "1")
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)  # pop b always fails
    config = config_of(project)
    loop = run_until_done(config, poll_seconds=0, probe=no_slurm, sleep=lambda s: None, max_rounds=20, retry_failed=True)
    assert len(attempt_statuses(project, pops["b"].id)) == 3  # the default cap
    assert loop.finished and attempt_statuses(project, pops["a"].id) == [st.SUCCEEDED]


# --- resource models per kind -----------------------------------------------------------------------


def seed_attempts(project: Path, node_ids: list[str], seconds: list[float]) -> None:
    with reg.connect(project / DB) as conn:
        for number, (node_id, secs) in enumerate(zip(node_ids, seconds), start=1):
            conn.execute(
                "INSERT INTO attempts(attempt_id, node_id, attempt, status, elapsed_seconds, allocated_ram_gb, max_rss_gb, max_rss_source, created_at, updated_at)"
                " VALUES (?, ?, 1, 'succeeded', ?, 8, ?, 'slurm', 'now', 'now')",
                (f"seed_{number}", node_id, secs, secs / 100.0),
            )
        conn.commit()


def test_one_model_per_kind_with_its_own_features(project: Path, tmp_path: Path) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path, n_cohorts=3, n_est=1)
    pop_ids = [p.id for p in pops.values()]
    cohort_ids = [c.id for c in cohorts.values()]
    seed_attempts(project, pop_ids + cohort_ids[:3], [100, 200, 10, 20, 40])
    cfg_path = project / "project_config.yaml"
    # per-kind feature options live in the project config
    cfg_path.write_text(cfg_path.read_text().replace(
        "resources:\n", 'resources:\n  kinds:\n    cohort:\n      model: {"numeric_parameters": ["c"]}\n', 1))
    learned = learn_resources_by_kind(cfg_path)
    assert set(learned) == {"pop", "cohort", "est"}
    assert learned["est"].startswith("skipped") and not learned["pop"].startswith("skipped")
    models = {k: json.loads(Path(v).read_text()) for k, v in learned.items() if not v.startswith("skipped")}
    assert models["pop"]["kind"] == "pop" and models["cohort"]["kind"] == "cohort"
    assert models["cohort"]["features"] == {"numeric_parameters": ["c"]} and models["cohort"]["feature_names"] == ["c"]
    assert models["pop"]["features"] == {}
    # each kind predicts from its own model; est has none and falls back
    items = [{"node_id": "x", "kind": k, "features": {"c": 1.0}} for k in ("pop", "cohort", "est")]
    config = config_of(project)
    by_kind = {p["kind"]: p["resource_model_id"] for p in predict_nodes(config, items)}
    assert by_kind["est"] == "fallback" and by_kind["pop"] != by_kind["cohort"] != "fallback"


# --- pilot fixes: orphaned claims, timeout scaling --------------------------------------------------------


def orphan_claim(project: Path, node_id: str, **owner) -> Path:
    """A claim left by a process on another host (its pid means nothing here) with a fresh heartbeat."""
    from simmgr.atomic_io import atomic_write_json
    from simmgr.nodestore import claim_path

    path = claim_path(project / "nodes", node_id)
    path.mkdir(parents=True)
    atomic_write_json(path / "owner.json", {"token": "t" * 32, "host": "another-host", "pid": 1, "started": "2026-01-01T00:00:00+00:00", **owner})
    (path / "heartbeat").write_text("x\n")
    return path


def test_collect_releases_the_claim_of_a_task_slurm_ended_and_the_retry_is_planned(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    (tmp_path / "fail_b").unlink()
    config, plan, rows = submitted(project, tmp_path, monkeypatch, selection=Selection(node_ids=(pops["a"].id,)))
    row = rows[pops["a"].id]
    mine = attempt_row(project, pops["a"].id)
    held = orphan_claim(project, pops["a"].id, slurm_job_id=mine["slurm_job_id"], slurm_array_task_id=mine["slurm_array_task_id"])
    write_group_log(project, plan.plan_id, row["group_id"], {"event": "group_node_started", "attempt_id": row["attempt_id"]})
    # the claim is fresh and its host is elsewhere: until Slurm says the job is over it is live
    assert collect(config, probe=lambda a: {"slurm_state": "RUNNING"}).get("claims_released") is None and held.exists()
    counts = collect(config, probe=lambda a: {"slurm_state": "TIMEOUT", "elapsed_seconds": 300})
    assert counts[st.FAILED_TIMEOUT] == 1 and counts["claims_released"] == 1 and not held.exists()
    retry = make_plan(config, Selection(node_ids=(pops["a"].id,)), retry_policy="timeout")
    assert retry.frontier.planned == [pops["a"].id]


def test_collect_leaves_a_claim_of_another_job_alone(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    (tmp_path / "fail_b").unlink()
    config, plan, rows = submitted(project, tmp_path, monkeypatch, selection=Selection(node_ids=(pops["a"].id,)))
    row = rows[pops["a"].id]
    write_group_log(project, plan.plan_id, row["group_id"], {"event": "group_node_started", "attempt_id": row["attempt_id"]})
    held = orphan_claim(project, pops["a"].id, slurm_job_id="999999", slurm_array_task_id="1")  # a later retry's job
    counts = collect(config, probe=lambda a: {"slurm_state": "OUT_OF_MEMORY"})
    assert "claims_released" not in counts and held.exists()


def test_the_frontier_treats_a_claim_of_an_ended_job_as_stale_without_collect(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    (tmp_path / "fail_b").unlink()
    config, plan, rows = submitted(project, tmp_path, monkeypatch, selection=Selection(node_ids=(pops["a"].id,)))
    mine = attempt_row(project, pops["a"].id)
    # the array job id may be the owner's SLURM_ARRAY_JOB_ID while SLURM_JOB_ID is the task's own id
    orphan_claim(project, pops["a"].id, slurm_job_id="123", slurm_array_job_id=mine["slurm_job_id"], slurm_array_task_id=mine["slurm_array_task_id"])
    set_attempts(project, pops["a"].id, status=st.FAILED_TIMEOUT)
    sel = Selection(node_ids=(pops["a"].id,))
    assert make_plan(config, sel, retry_policy="timeout").frontier.planned == [pops["a"].id]
    # a plain failure does not say the task ended (the task may still be running other nodes)
    set_attempts(project, pops["a"].id, status=st.FAILED_SIMULATOR_ERROR)
    again = make_plan(config, sel, retry_failed=True)
    assert not again.frontier.planned and again.frontier.reason[pops["a"].id].startswith("claimed")


def timeout_retry_plan(project: Path, tmp_path: Path, monkeypatch, allocated: int, **resources):
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    (tmp_path / "fail_b").unlink()
    config, plan, rows = submitted(project, tmp_path, monkeypatch, selection=Selection(node_ids=(pops["a"].id,)))
    config["resources"].update(resources)
    set_attempts(project, pops["a"].id, status=st.FAILED_TIMEOUT, allocated_time_minutes=allocated)
    retry = make_plan(config, Selection(node_ids=(pops["a"].id,)), retry_policy="timeout")
    pred = {r["node_id"]: r for r in read_tsv(retry.plan_dir / "resource_predictions.tsv")}[pops["a"].id]
    return retry, pred, pops["a"].id


def test_timeout_retry_scales_the_previous_time_by_the_multiplier_and_says_so(project: Path, tmp_path: Path, monkeypatch) -> None:
    retry, pred, node = timeout_retry_plan(project, tmp_path, monkeypatch, 100, timeout_retry_multiplier=3.0)
    assert float(pred["predicted_time_minutes"]) == 300 and int(pred["allocated_time_minutes"]) == 300  # no safety margin on top
    assert pred["prediction_reason"] == "retry after timeout: previous 100 min x 3 = 300 min"
    assert retry.retries == {node: pred["prediction_reason"]}
    from simmgr.scheduler_cli import _report_plan
    import io, contextlib, json
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        _report_plan(retry)
    assert json.loads(out.getvalue())["retries"]["reasons"] == {node: pred["prediction_reason"]}


def test_timeout_retry_is_capped_by_the_job_time_limit(project: Path, tmp_path: Path, monkeypatch) -> None:
    _, pred, _ = timeout_retry_plan(project, tmp_path, monkeypatch, 500, timeout_retry_multiplier=2.0, max_job_time_minutes=720)
    assert int(pred["allocated_time_minutes"]) == 720 and "time_capped" in pred["resource_limit_status"]
    assert "capped at max_job_time_minutes (720 min)" in pred["prediction_reason"]
