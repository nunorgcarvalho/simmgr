"""The scheduler: frontier and waves, packing, sbatch construction, chained submission with a
fake ``sbatch``, collection, the until-done loop and the local runner."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from simmgr import registry as reg
from simmgr import status as st
from simmgr.artifacts import is_complete
from simmgr.claims import try_claim
from simmgr.collect import collect
from simmgr.config import load_project_config
from simmgr.frontier import PLANNED, UNAVAILABLE, Selection, compute_frontier, load_graph, select
from simmgr.init_project import init_project
from simmgr.localrun import make_batches, run_local
from simmgr.nodestore import claim_path, store_nodes
from simmgr.packing import Item, link_arrays, pack_arrays, pack_groups
from simmgr.sbatch import parse_job_id, render_script, sbatch_argv
from simmgr.scheduler import StalePlan, make_plan, read_plan, run_until_done, submit_plan
from simmgr.tsv import read_tsv

from store_helpers import add, lines

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent

FAKE_SBATCH = '''#!{python}
"""Fake sbatch: records each call; with FAKE_SBATCH_RUN=1 runs every array task at once, in order."""
import json, os, subprocess, sys
from pathlib import Path
state = Path(os.environ["FAKE_SBATCH_DIR"])
state.mkdir(parents=True, exist_ok=True)
args = sys.argv[1:]
if (state / "fail_on").exists() and int((state / "fail_on").read_text()) == len(list(state.glob("call_*.json"))) + 1:
    print("sbatch: error: fake failure", file=sys.stderr)
    sys.exit(1)
wrap = args[args.index("--wrap") + 1]
tasks = int([a for a in args if a.startswith("--array=")][0].rsplit("-", 1)[1])
deps = [a.split(":", 1)[1].split(":") for a in args if a.startswith("--dependency=")]
issued = sorted(int(p.stem.split("_")[1]) for p in state.glob("call_*.json"))
job = 1000 + len(issued) + 1
for dep in (deps[0] if deps else []):
    assert int(dep) < job, "a dependency must name a job submitted earlier"
(state / f"call_{{job}}.json").write_text(json.dumps({{"argv": args, "deps": deps[0] if deps else []}}))
if os.environ.get("FAKE_SBATCH_RUN") == "1":
    for index in range(1, tasks + 1):
        env = dict(os.environ, SLURM_ARRAY_TASK_ID=str(index), SLURM_ARRAY_JOB_ID=str(job), SLURM_JOB_ID=f"{{job}}{{index}}")
        subprocess.run(["bash", "-c", wrap], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print(f"{{job}};cluster")
'''


@pytest.fixture()
def project(tmp_path: Path, monkeypatch):
    root = tmp_path / "proj"
    init_project(root)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sbatch = bin_dir / "sbatch"
    sbatch.write_text(FAKE_SBATCH.format(python=sys.executable))
    sbatch.chmod(sbatch.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_SBATCH_DIR", str(tmp_path / "sbatch_state"))
    monkeypatch.setenv("FAKE_SBATCH_RUN", "1")
    monkeypatch.setenv("PYTHONPATH", f"{ROOT}:{TESTS}")
    monkeypatch.setenv("COUNTING_LOG", str(tmp_path / "loads"))
    return root


def config_of(project: Path) -> dict:
    return load_project_config(project / "project_config.yaml")


def register(project: Path, *nodes) -> None:
    with reg.connect(project / "registry" / "simmgr.sqlite") as conn:
        store_nodes(conn, project / "nodes", "counting_tool:tool", nodes)


def three_levels(project: Path, tmp_path: Path, n_cohorts: int = 3, n_est: int = 2):
    """Two populations (b fails while ``tmp/fail_b`` exists), cohorts that load their population,
    and one-per-job estimates on each cohort."""
    nodes_dir = project / "nodes"
    log = str(tmp_path / "runs")
    (tmp_path / "fail_b").write_text("x")
    pops = {"a": add(nodes_dir, "pop", {"name": "a", "log": log}),
            "b": add(nodes_dir, "pop", {"name": "b", "log": log, "fail_file": str(tmp_path / "fail_b")})}
    cohorts, ests = {}, {}
    for p, pop in pops.items():
        for c in range(n_cohorts):
            cohorts[(p, c)] = add(nodes_dir, "cohort", {"c": c, "log": log, "use_load": True}, {"pop": pop.id})
            for e in range(n_est):
                ests[(p, c, e)] = add(nodes_dir, "est", {"e": e, "log": log}, {"cohort": cohorts[(p, c)].id})
    register(project, *pops.values(), *cohorts.values(), *ests.values())
    return pops, cohorts, ests


def statuses(project: Path) -> dict[str, str]:
    with reg.connect(project / "registry" / "simmgr.sqlite") as conn:
        return {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM nodes")}


def attempt_statuses(project: Path, node_id: str) -> list[str]:
    with reg.connect(project / "registry" / "simmgr.sqlite") as conn:
        return [r["status"] for r in conn.execute("SELECT status FROM attempts WHERE node_id = ? ORDER BY attempt", (node_id,))]


def sbatch_calls(tmp_path: Path) -> list[dict]:
    state = tmp_path / "sbatch_state"
    return [json.loads(p.read_text()) for p in sorted(state.glob("call_*.json"))]


def no_slurm(attempt):  # collect probe: Slurm knows nothing (the fake runs tasks synchronously)
    return {}


# --- frontier ---------------------------------------------------------------------------


def frontier_of(project: Path, **kw):
    with reg.connect(project / "registry" / "simmgr.sqlite") as conn:
        graph = load_graph(conn)
        targets = select(conn, graph, kw.pop("selection", Selection()))
    return graph, compute_frontier(graph, targets, project / "nodes", **kw)


def test_waves_without_and_with_chaining(project: Path, tmp_path: Path) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path)
    _, flat = frontier_of(project)
    assert sorted(flat.waves[0]) == sorted(p.id for p in pops.values()) and len(flat.waves) == 1
    assert all(flat.reason[c.id].startswith("waiting") for c in cohorts.values())
    _, chained = frontier_of(project, chain=True)
    assert [len(w) for w in chained.waves] == [2, 6, 12]
    assert chained.wave_of[ests[("a", 0, 0)].id] == 2


def test_selection_includes_ancestors_and_filters(project: Path, tmp_path: Path) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path)
    _, f = frontier_of(project, chain=True, selection=Selection(node_ids=(ests[("a", 1, 0)].id,)))
    assert f.planned == [pops["a"].id, cohorts[("a", 1)].id, ests[("a", 1, 0)].id]
    _, f = frontier_of(project, chain=True, selection=Selection(kinds=("cohort",)))
    assert len(f.planned) == 8  # six cohorts and their two populations, no estimates
    _, f = frontier_of(project, chain=True, selection=Selection(descendants_of=(cohorts[("b", 2)].id,)))
    assert set(f.planned) == {pops["b"].id, cohorts[("b", 2)].id, ests[("b", 2, 0)].id, ests[("b", 2, 1)].id}
    with pytest.raises(KeyError):
        frontier_of(project, selection=Selection(node_ids=("0" * 16,)))


def test_a_failed_parent_blocks_only_its_descendants(project: Path, tmp_path: Path) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path)
    config = config_of(project)
    result = run_local(config)
    assert result.outcomes[pops["b"].id]["outcome"] == "failed"
    status = statuses(project)
    assert status[pops["b"].id] == st.FAILED_SIMULATOR_ERROR
    for key, node in {**cohorts, **ests}.items():
        assert status[node.id] == (st.SUCCEEDED if key[0] == "a" else st.BLOCKED), key
    assert set(result.not_run) == {n.id for k, n in {**cohorts, **ests}.items() if k[0] == "b"}
    _, f = frontier_of(project, chain=True)
    assert f.planned == [] and f.reason[pops["b"].id].startswith("failed")
    assert f.reason[ests[("b", 0, 0)].id].startswith("blocked")
    _, f = frontier_of(project, chain=True, retry_failed=True)
    assert len(f.planned) == 1 + 3 + 6


def test_in_flight_parents_become_dependencies_and_claims_are_respected(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path)
    monkeypatch.setenv("FAKE_SBATCH_RUN", "0")  # submitted, never run
    config = config_of(project)
    plan = make_plan(config, Selection(kinds=("pop",)))
    assert submit_plan(config, plan.plan_id).ok
    jobs = {c["argv"][0] for c in sbatch_calls(tmp_path)}
    graph, f = frontier_of(project, chain=True)
    assert f.planned and all(f.wave_of[c.id] == 0 for c in cohorts.values())
    assert f.external_jobs[cohorts[("a", 0)].id] == ("1001",) and pops["a"].id not in f.wave_of
    _, f = frontier_of(project)  # without chaining, children of in-flight parents wait
    assert f.planned == [] and f.reason[cohorts[("a", 0)].id] == f"waiting: parent {pops['a'].id} is in flight"
    _, f = frontier_of(project, chain=True, depend_on_in_flight=False)  # the local runner
    assert f.planned == []
    assert jobs  # the plan was submitted

    other = add(project / "nodes", "pop", {"name": "c"})
    register(project, other)
    held = try_claim(claim_path(project / "nodes", other.id))
    _, f = frontier_of(project, selection=Selection(node_ids=(other.id,)))
    assert f.state[other.id] == UNAVAILABLE and f.reason[other.id].startswith("claimed")
    held.release()
    _, f = frontier_of(project, selection=Selection(node_ids=(other.id,)))
    assert f.state[other.id] == PLANNED


def test_force_rebuilds_the_node_and_only_cascades_on_request(project: Path, tmp_path: Path) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path, n_cohorts=1, n_est=1)
    (tmp_path / "fail_b").unlink()
    run_local(config_of(project))
    _, f = frontier_of(project, chain=True)
    assert f.planned == []
    _, f = frontier_of(project, chain=True, force=[pops["a"].id])
    assert f.planned == [pops["a"].id]
    _, f = frontier_of(project, chain=True, force=[pops["a"].id], force_descendants=True)
    assert f.planned == [pops["a"].id, cohorts[("a", 0)].id, ests[("a", 0, 0)].id]
    runs_before = len(lines(tmp_path / "runs"))
    result = run_local(config_of(project), force=[cohorts[("a", 0)].id])
    assert [o["outcome"] for o in result.outcomes.values()] == ["built"] and len(lines(tmp_path / "runs")) == runs_before + 1


# --- packing and sbatch ---------------------------------------------------------------------


def item(node: str, parent: str = "p", wave: int = 0, minutes: float = 10, single: bool = False, ram: int = 2) -> Item:
    return Item(node, "k", "t:tool", wave, parent, single, minutes, minutes * 1.25, ram, 1)


def test_groups_fill_to_the_time_limit_keep_siblings_together_and_split_heavy_kinds() -> None:
    items = [item(f"n{i:02d}", parent=f"p{i % 3}") for i in range(12)] + [item("h1", single=True), item("h2", single=True)]
    groups = pack_groups(items, max_minutes=50, min_minutes=5)
    singles = [g for g in groups if len(g.items) == 1 and g.items[0].node_id.startswith("h")]
    assert len(singles) == 2 and groups[0].items[0].node_id == "h1"  # one per job, listed first
    packed = [g for g in groups if g not in singles]
    assert [len(g.items) for g in packed] == [4, 4, 4]  # 4 x 12.5 = 50 minutes
    assert [i.main_parent for g in packed for i in g.items] == ["p0"] * 4 + ["p1"] * 4 + ["p2"] * 4
    assert {g.time_minutes for g in packed} == {50}  # 50 rounds up to 60 on the ladder, capped at the limit
    three = pack_groups(items[:12], 50, max_nodes_per_group=3)
    assert [len(g.items) for g in three] == [3, 3, 3, 3] and {g.time_minutes for g in three} == {45}  # 37.5 -> 45
    long = pack_groups([item("x", minutes=1000)], max_minutes=720)
    assert long[0].time_minutes == 720


def test_arrays_split_by_size_and_link_to_parent_arrays() -> None:
    items = [item(f"a{i}", wave=0, single=True) for i in range(5)] + [item("c0", wave=1, parent="a0", single=True), item("c1", wave=1, parent="a4", single=True)]
    groups = pack_groups(items, max_minutes=720)
    arrays = pack_arrays(groups, max_array_size=3)
    assert [(a.wave, len(a.groups)) for a in arrays] == [(0, 3), (0, 2), (1, 2)]
    link_arrays(arrays, {"c0": ["a0"], "c1": ["a4"]}, {"c1": ["777"]})
    assert arrays[2].depends_on == ["array_001", "array_002"] and arrays[2].depends_on_jobs == ["777"]
    assert arrays[0].depends_on == [] and arrays[0].depends_on_jobs == []


def test_one_sbatch_construction_for_submit_and_the_script(project: Path) -> None:
    config = config_of(project)
    arrays = pack_arrays(pack_groups([item("a", single=True), item("b", wave=1, parent="a", single=True)], 720))
    link_arrays(arrays, {"b": ["a"]})
    argv = sbatch_argv(config, "plan_009", arrays[1], ["123", "456"])
    assert "--dependency=afterany:123:456" in argv and "--parsable" in argv and "--array=1-1" in argv
    assert argv[argv.index("--wrap") + 1].endswith("--index $SLURM_ARRAY_TASK_ID")
    script = render_script(config, "plan_009", arrays)
    assert "JOB_ARRAY_001=$(sbatch" in script and "--dependency=afterany:${JOB_ARRAY_001}" in script
    assert parse_job_id("4242;cluster\n") == "4242" and parse_job_id("Submitted batch job 77\n") == "77"
    config["slurm"]["setup"] = "module load x"
    config["slurm"]["account"] = "lab"
    argv = sbatch_argv(config, "plan_009", arrays[0])
    assert "--account=lab" in argv and argv[-1].startswith("module load x && ")


# --- Slurm with a fake sbatch ---------------------------------------------------------------


def test_a_three_level_graph_runs_as_chained_arrays(project: Path, tmp_path: Path) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path)
    config = config_of(project)
    plan = make_plan(config, chain=True)
    assert [a.wave for a in plan.arrays] == [0, 1, 2]
    # light kinds share one group per wave (well under the time limit); estimates are one per job
    assert [len(a.groups) for a in plan.arrays] == [1, 1, 12]
    assert plan.arrays[1].depends_on == ["array_001"] and plan.arrays[2].depends_on == ["array_002"]
    (cohort_group,) = [g for g in plan.groups if g.wave == 1]
    parents = [i.main_parent for i in cohort_group.items]
    assert parents == sorted(parents) and len(set(parents)) == 2  # affinity: siblings adjacent
    plan_dir = plan.plan_dir
    for name in ("plan.json", "selected_nodes.tsv", "skipped_nodes.tsv", "resource_predictions.tsv", "groups.tsv", "arrays.tsv", "sbatch_commands.sh"):
        assert (plan_dir / name).exists(), name

    result = submit_plan(config, plan.plan_id)
    assert result.ok and result.attempts == 2 + 6 + 12
    calls = sbatch_calls(tmp_path)
    assert [c["deps"] for c in calls] == [[], ["1001"], ["1002"]]
    assert {r["status"] for r in read_tsv(plan_dir / "submission.tsv")} == {"submitted"}
    assert all(r["attempt_id"] for r in read_tsv(plan_dir / "groups.tsv"))

    counts = collect(config, probe=no_slurm)
    assert counts[st.SUCCEEDED] == 1 + 3 + 6 and counts[st.FAILED_SIMULATOR_ERROR] == 1
    assert counts[st.BLOCKED_BY_PARENT] == 3 + 6
    status = statuses(project)
    for key, node in {**cohorts, **ests}.items():
        assert status[node.id] == (st.SUCCEEDED if key[0] == "a" else st.BLOCKED), key
    assert attempt_statuses(project, ests[("b", 0, 0)].id) == [st.BLOCKED_BY_PARENT]
    loads = lines(tmp_path / "loads")
    assert loads.count(f"load:{pops['a'].id}") == 1  # three cohorts in one group load their population once

    # fix the failure and retry: the blocked descendants come back by themselves
    (tmp_path / "fail_b").unlink()
    again = make_plan(config, chain=True, retry_failed=True)
    assert len(again.frontier.planned) == 1 + 3 + 6
    submit_plan(config, again.plan_id)
    collect(config, probe=no_slurm)
    assert set(statuses(project).values()) == {st.SUCCEEDED}
    assert attempt_statuses(project, ests[("b", 0, 0)].id) == [st.BLOCKED_BY_PARENT, st.SUCCEEDED]
    assert make_plan(config, chain=True).empty


def test_until_done_without_chaining_takes_one_round_per_level(project: Path, tmp_path: Path) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path, n_cohorts=2, n_est=1)
    (tmp_path / "fail_b").unlink()
    loop = run_until_done(config_of(project), poll_seconds=0, probe=no_slurm, sleep=lambda s: None)
    assert loop.finished and len(loop.plans) == 3
    assert set(statuses(project).values()) == {st.SUCCEEDED}
    assert [c["deps"] for c in sbatch_calls(tmp_path)] == [[], [], []]


def test_submit_once_stale_plans_and_partial_submission(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path, n_cohorts=1, n_est=1)
    config = config_of(project)
    monkeypatch.setenv("FAKE_SBATCH_RUN", "0")
    first = make_plan(config, Selection(kinds=("pop",)))
    second = make_plan(config, Selection(kinds=("pop",)))
    submit_plan(config, first.plan_id)
    with pytest.raises(SystemExit, match="submitted once"):
        submit_plan(config, first.plan_id)
    with pytest.raises(StalePlan, match="active attempt"):
        submit_plan(config, second.plan_id)

    (tmp_path / "sbatch_state" / "fail_on").write_text("3")  # the third sbatch call fails
    chained = make_plan(config, chain=True)
    assert [a.wave for a in chained.arrays] == [0, 1]  # cohorts then estimates, after the in-flight pops
    assert chained.arrays[0].depends_on_jobs == ["1001"]
    result = submit_plan(config, chained.plan_id)
    assert not result.ok and result.failed_array == "array_002" and "fake failure" in result.error
    with reg.connect(project / "registry" / "simmgr.sqlite") as conn:
        plan_row = conn.execute("SELECT status FROM plans WHERE plan_id = ?", (chained.plan_id,)).fetchone()
        assert plan_row["status"] == st.PLAN_PARTIALLY_SUBMITTED
    assert attempt_statuses(project, ests[("a", 0, 0)].id) == []  # no attempt without a submission
    assert attempt_statuses(project, cohorts[("a", 0)].id) == [st.SUBMITTED]
    retry = make_plan(config, chain=True)
    assert set(retry.frontier.planned) == {e.id for e in ests.values()}


def test_collect_classifies_attempts_from_slurm_when_the_log_is_silent(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path, n_cohorts=2, n_est=0)
    (tmp_path / "fail_b").unlink()
    config = config_of(project)
    monkeypatch.setenv("FAKE_SBATCH_RUN", "0")
    plan = make_plan(config, chain=True, max_nodes_per_group=2)
    submit_plan(config, plan.plan_id)
    groups, arrays, rows = read_plan(plan.plan_dir)
    # simulate: population a ran out of time mid-build, so b (same group) never started; in b's
    # cohort group the first cohort ended blocked, then the job was cancelled
    log_a = rows[pops["a"].id]
    gl = project / "logs" / "groups"
    gl.mkdir(parents=True, exist_ok=True)
    (gl / f"{plan.plan_id}_{log_a['group_id']}.jsonl").write_text(json.dumps({"event": "group_node_started", "attempt_id": log_a["attempt_id"]}) + "\n")
    states = {"1001": "TIMEOUT", "1002": "PENDING"}
    counts = collect(config, probe=lambda a: {"slurm_state": states.get(a["slurm_job_id"], "")})
    assert attempt_statuses(project, pops["a"].id) == [st.FAILED_TIMEOUT]
    assert attempt_statuses(project, pops["b"].id) == [st.NOT_STARTED]
    assert attempt_statuses(project, cohorts[("a", 0)].id) == [st.SUBMITTED]  # its job is pending
    assert counts[st.FAILED_TIMEOUT] == 1

    cohort_b = [rows[c.id] for k, c in cohorts.items() if k[0] == "b"]
    group_b = cohort_b[0]["group_id"]
    assert {r["group_id"] for r in cohort_b} == {group_b}
    (gl / f"{plan.plan_id}_{group_b}.jsonl").write_text(
        json.dumps({"event": "group_node_started", "attempt_id": cohort_b[0]["attempt_id"]}) + "\n"
        + json.dumps({"event": "group_node_finished", "attempt_id": cohort_b[0]["attempt_id"], "outcome": "blocked"}) + "\n"
    )
    states["1002"] = "CANCELLED"
    collect(config, probe=lambda a: {"slurm_state": states.get(a["slurm_job_id"], "")})
    assert attempt_statuses(project, cohort_b[0]["node_id"]) == [st.BLOCKED_BY_PARENT]
    assert attempt_statuses(project, cohort_b[1]["node_id"]) == [st.NOT_STARTED]
    assert attempt_statuses(project, cohorts[("a", 0)].id) == [st.FAILED_UNKNOWN]  # no group log; Slurm says cancelled


def test_collect_records_artifacts_built_outside_the_scheduler(project: Path, tmp_path: Path) -> None:
    pop = add(project / "nodes", "pop", {"name": "solo"})
    register(project, pop)
    from simmgr.noderun import run_node
    from store_helpers import handle

    assert run_node(project / "nodes", pop.id, handle()).outcome == "built"
    assert statuses(project)[pop.id] == st.READY
    assert collect(config_of(project), probe=no_slurm)["artifacts_recorded"] == 1
    assert statuses(project)[pop.id] == st.SUCCEEDED and attempt_statuses(project, pop.id) == []


def test_a_claimed_node_is_recorded_as_a_non_run_and_planned_again(project: Path, tmp_path: Path, monkeypatch) -> None:
    pop = add(project / "nodes", "pop", {"name": "contested"})
    register(project, pop)
    config = config_of(project)
    monkeypatch.setenv("FAKE_SBATCH_RUN", "0")
    plan = make_plan(config)
    submit_plan(config, plan.plan_id)
    held = try_claim(claim_path(project / "nodes", pop.id))  # another process takes it before the task starts
    from simmgr.scheduler import run_plan_task

    assert run_plan_task(config, plan.plan_id, "array_001", 1) == 75
    held.release()
    collect(config, probe=no_slurm)
    assert attempt_statuses(project, pop.id) == [st.CLAIMED_ELSEWHERE] and statuses(project)[pop.id] == st.READY
    assert make_plan(config).frontier.planned == [pop.id]


# --- local ----------------------------------------------------------------------------------


def test_batches_split_siblings_over_the_workers() -> None:
    info = {f"c{i}": ("t", "p", False) for i in range(7)} | {"e0": ("t", "c0", True), "x": ("t", "q", False)}
    batches = make_batches(sorted(info), info, jobs=3)
    assert ("t", ["e0"]) in batches and ("t", ["x"]) in batches
    assert sorted(len(m) for _, m in batches if m[0].startswith("c")) == [1, 3, 3]
    assert max(len(m) for _, m in make_batches(sorted(info), info, jobs=1, batch_size=2)) == 2


@pytest.mark.parametrize("jobs", [1, 3])
def test_a_three_level_graph_runs_locally(project: Path, tmp_path: Path, jobs: int) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path)
    (tmp_path / "fail_b").unlink()
    result = run_local(config_of(project), jobs=jobs)
    assert result.ok and result.counts() == {"built": 2 + 6 + 12}
    assert set(statuses(project).values()) == {st.SUCCEEDED}
    assert all(is_complete(project / "nodes", n.id) for n in {**pops, **cohorts, **ests}.values())
    assert len(lines(tmp_path / "runs")) == 20
    loads = lines(tmp_path / "loads")
    assert loads.count(f"load:{pops['a'].id}") <= jobs  # one load per batch of siblings
    assert run_local(config_of(project)).plan_id is None  # nothing left


def test_cli_plan_submit_collect_and_run_local(project: Path, tmp_path: Path) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path, n_cohorts=1, n_est=1)
    cfg = str(project / "project_config.yaml")

    def simmgr(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "simmgr.cli", *args], capture_output=True, text=True)

    planned = simmgr("plan", "--project-config", cfg, "--chain", "--kind", "cohort")
    assert planned.returncode == 0, planned.stderr
    assert json.loads(planned.stdout)["waves"] == [2, 2]
    dry = simmgr("submit", "--project-config", cfg, "--dry-run")
    assert dry.returncode == 0 and dry.stdout.count("sbatch --parsable") == 2
    submitted = simmgr("submit", "--project-config", cfg)
    assert submitted.returncode == 0, submitted.stderr
    collected = simmgr("collect", "--project-config", cfg)
    assert json.loads(collected.stdout)[st.BLOCKED_BY_PARENT] == 1
    (tmp_path / "fail_b").unlink()
    local = simmgr("run", "--project-config", cfg, "--local", "--jobs", "2", "--retry-failed")
    assert local.returncode == 0, local.stderr
    assert json.loads(local.stdout)["counts"] == {"built": 1 + 1 + 2}
    assert set(statuses(project).values()) == {st.SUCCEEDED}


def test_forcing_a_node_on_slurm_rebuilds_it_and_leaves_its_descendants(project: Path, tmp_path: Path) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path, n_cohorts=1, n_est=1)
    (tmp_path / "fail_b").unlink()
    config = config_of(project)
    loop = run_until_done(config, chain=True, poll_seconds=0, probe=no_slurm, sleep=lambda s: None)
    assert loop.finished and len(loop.plans) == 1
    runs = len(lines(tmp_path / "runs"))
    forced = make_plan(config, chain=True, force=[pops["a"].id])
    assert forced.frontier.planned == [pops["a"].id]
    assert submit_plan(config, forced.plan_id).ok
    assert collect(config, probe=no_slurm)["artifacts_recorded"] == 1
    assert len(lines(tmp_path / "runs")) == runs + 1
    assert attempt_statuses(project, pops["a"].id) == [st.SUCCEEDED, st.SUCCEEDED]
    assert attempt_statuses(project, cohorts[("a", 0)].id) == [st.SUCCEEDED]  # not invalidated
    cascade = make_plan(config, chain=True, force=[pops["a"].id], force_descendants=True)
    assert [len(w) for w in cascade.frontier.waves] == [1, 1, 1]


def test_until_done_stops_when_only_blocked_work_is_left(project: Path, tmp_path: Path) -> None:
    pops, cohorts, ests = three_levels(project, tmp_path, n_cohorts=1, n_est=1)
    loop = run_until_done(config_of(project), chain=True, poll_seconds=0, probe=no_slurm, sleep=lambda s: None)
    assert loop.finished and loop.last_counts.get("unavailable") == 3  # population b failed; its cohort and estimate blocked
    assert statuses(project)[ests[("b", 0, 0)].id] == st.BLOCKED


def test_selection_by_sheet_and_set_path(tmp_path: Path) -> None:
    from dashboard_helpers import SHEET
    from simmgr.sheet import expand_sheet
    from simmgr.sheet_store import register_expansion

    root = tmp_path / "proj"
    init_project(root)
    sheet = {**SHEET, "sets": [{"name": "n_axis", "axes": [{"product": {"population.n": [100, 200]}}],
                                "sets": [{"name": "big_c", "override": {"cohorts[name=a].size": 50}}]},
                               {"name": "nXaxis", "override": {"population.n": 300}}]}
    expansion = expand_sheet(sheet)
    with reg.connect(root / "registry" / "simmgr.sqlite") as conn:
        register_expansion(conn, root / "nodes", root / "sheets", sheet, expansion)
        graph = load_graph(conn)
        everything = select(conn, graph, Selection(sheet=expansion.sheet_id))
        n_axis = select(conn, graph, Selection(set_path="n_axis"))
        big = select(conn, graph, Selection(set_path="n_axis/big_c", kinds=("cohort",)))
        assert len(everything) == len(expansion.nodes)
        paths = {s.collection_path for s in expansion.studies}
        assert paths == {"n_axis", "n_axis/big_c", "nXaxis"}
        n_axis_nodes = {n for s in expansion.studies if s.collection_path.startswith("n_axis") for n in s.nodes.values()}
        assert set(n_axis) == n_axis_nodes  # nXaxis is not matched by n_axis
        assert len(big) == 2 and {graph.nodes[n].kind for n in big} == {"cohort"}
        assert select(conn, graph, Selection(sheet="nope")) == []
