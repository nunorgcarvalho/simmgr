"""Per-node peak memory (reading /proc), Slurm's sampling interval, and what collect trusts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from simmgr import memory
from simmgr import status as st
from simmgr.collect import collect
from simmgr.slurm import parse_accounting_interval, sacct_memory_trusted

from test_collect_retry import attempt_row, submitted, write_group_log
from test_scheduler import config_of, project, three_levels  # noqa: F401


def test_peak_is_read_from_vmhwm_and_the_reset_writes_clear_refs(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "status").write_text("Name:\tx\nVmPeak:\t 9999999 kB\nVmHWM:\t 2097152 kB\nVmRSS:\t 100 kB\n")
    assert memory.peak_rss_gb(proc) == 2.0
    assert memory.reset_peak(proc) is True and (proc / "clear_refs").read_text() == "5"
    assert memory.peak_rss_gb(tmp_path / "missing") is None and memory.reset_peak(tmp_path / "missing" / "x") is False
    (proc / "status").write_text("Name:\tx\n")
    assert memory.peak_rss_gb(proc) is None


def test_the_real_proc_gives_a_peak_that_follows_allocation() -> None:
    assert memory.reset_peak()
    base = memory.peak_rss_gb()
    block = bytearray(200 * 1024 * 1024)
    block[::4096] = b"x" * len(block[::4096])  # touch the pages
    assert memory.peak_rss_gb() >= base + 0.15
    del block
    assert memory.reset_peak() and memory.peak_rss_gb() < base + 0.15


@pytest.mark.parametrize("text, expected", [
    ("JobAcctGatherFrequency  = task=30\n", 30.0), ("JobAcctGatherFrequency=15\n", 15.0),
    ("JobAcctGatherFrequency  = task=10,energy=60,network=0\n", 10.0), ("Other = 1\n", None),
    ("JobAcctGatherFrequency = task=0\n", None)])
def test_accounting_interval_is_parsed_from_scontrol(text, expected) -> None:
    assert parse_accounting_interval(text) == expected


def test_sacct_memory_is_trusted_from_twice_the_interval() -> None:
    assert not sacct_memory_trusted(None, 30) and not sacct_memory_trusted(59, 30)
    assert sacct_memory_trusted(60, 30) and sacct_memory_trusted(600, 30) and not sacct_memory_trusted(10)


def _finish(project, plan, rows, **extra):
    write_group_log(project, plan.plan_id, next(iter(rows.values()))["group_id"],
                    *({"event": "group_node_finished", "attempt_id": r["attempt_id"], "outcome": "built",
                       "elapsed_seconds": 5.0, **extra.get(r["node_id"], {})} for r in rows.values()))


def test_collect_prefers_the_workers_figure_and_distrusts_sacct_for_short_tasks(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    (tmp_path / "fail_b").unlink()
    config, plan, rows = submitted(project, tmp_path, monkeypatch, one_node_per_group=True)
    a, b = rows[pops["a"].id], rows[pops["b"].id]
    for r, extra in ((a, {"peak_rss_gb": 0.75, "peak_rss_reset": True}), (b, {})):
        write_group_log(project, plan.plan_id, r["group_id"],
                        {"event": "group_node_finished", "attempt_id": r["attempt_id"], "outcome": "built", "elapsed_seconds": 5.0, **extra})
    short = {"slurm_state": "COMPLETED", "max_rss_gb": 0.0004, "elapsed_seconds": 5}  # the sampler missed the task
    collect(config, probe=lambda x: short, interval=30)
    row = attempt_row(project, pops["a"].id)
    assert (row["max_rss_gb"], row["max_rss_source"]) == (0.75, "worker")
    row = attempt_row(project, pops["b"].id)  # no worker figure and sacct cannot be trusted
    assert row["max_rss_gb"] is None and row["status"] == st.SUCCEEDED


def test_sacct_still_serves_old_logs_when_the_task_ran_long_enough(project: Path, tmp_path: Path, monkeypatch) -> None:
    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    (tmp_path / "fail_b").unlink()
    config, plan, rows = submitted(project, tmp_path, monkeypatch, one_node_per_group=True)
    for r in rows.values():
        write_group_log(project, plan.plan_id, r["group_id"],
                        {"event": "group_node_finished", "attempt_id": r["attempt_id"], "outcome": "built", "elapsed_seconds": 90.0})
    collect(config, probe=lambda x: {"slurm_state": "COMPLETED", "max_rss_gb": 2.5, "elapsed_seconds": 90}, interval=30)
    row = attempt_row(project, pops["a"].id)
    assert (row["max_rss_gb"], row["max_rss_source"]) == (2.5, "slurm")


def test_a_group_is_assessed_against_its_own_allocation_and_members_carry_no_allocation(project: Path, tmp_path: Path, monkeypatch) -> None:
    from simmgr.tsv import read_tsv

    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    (tmp_path / "fail_b").unlink()
    config, plan, rows = submitted(project, tmp_path, monkeypatch)  # both populations in one task
    assert len({r["group_id"] for r in rows.values()}) == 1
    a, b = rows[pops["a"].id], rows[pops["b"].id]
    _finish(project, plan, rows, **{a["node_id"]: {"elapsed_seconds": 120.0, "peak_rss_gb": 1.5},
                                    b["node_id"]: {"elapsed_seconds": 60.0, "peak_rss_gb": 3.9}})
    collect(config, probe=lambda x: {"slurm_state": "COMPLETED", "max_rss_gb": 0.001, "elapsed_seconds": 200}, interval=30)
    table = read_tsv(plan.plan_dir / "resource_assessment.tsv")
    group = [r for r in table if r["row_type"] == "group"]
    assert len(group) == 1 and group[0]["kind"] == "group" and group[0]["group_size"] == "2"
    g = group[0]
    alloc_t, alloc_r = float(g["allocated_time_minutes"]), float(g["allocated_ram_gb"])
    assert g["node_id"] == a["group_id"] and abs(float(g["observed_time_minutes"]) - 3.0) < 1e-3
    assert float(g["observed_max_rss_gb"]) == 3.9 and g["max_rss_source"] == "worker"
    assert abs(float(g["time_vs_allocation"]) - 3.0 / alloc_t) < 1e-3 and abs(float(g["ram_vs_allocation"]) - 3.9 / alloc_r) < 1e-3
    assert g["verdict"] == ("ram_tight" if 3.9 / alloc_r > 0.9 else "ok" if 3.9 / alloc_r >= 0.25 else "over_allocated")
    members = {r["node_id"]: r for r in table if r["row_type"] == "node"}
    assert set(members) == {a["node_id"], b["node_id"]}
    for r in members.values():
        assert r["allocated_time_minutes"] == "" and r["allocated_ram_gb"] == "" and r["verdict"] == "in_group"
        assert r["group_id"] == g["group_id"] and r["group_size"] == "2"
    assert float(members[a["node_id"]]["observed_max_rss_gb"]) == 1.5 and members[b["node_id"]]["max_rss_source"] == "worker"


def test_group_members_without_their_own_figure_get_the_group_peak_as_an_upper_bound(project: Path, tmp_path: Path, monkeypatch) -> None:
    from simmgr.tsv import read_tsv

    pops, *_ = three_levels(project, tmp_path, n_cohorts=0, n_est=0)
    (tmp_path / "fail_b").unlink()
    config, plan, rows = submitted(project, tmp_path, monkeypatch)
    _finish(project, plan, rows)
    collect(config, probe=lambda x: {"slurm_state": "COMPLETED", "max_rss_gb": 2.0, "elapsed_seconds": 200}, interval=30)
    for n in "ab":
        row = attempt_row(project, pops[n].id)
        assert (row["max_rss_gb"], row["max_rss_source"]) == (2.0, "group_peak")
    g = next(r for r in read_tsv(plan.plan_dir / "resource_assessment.tsv") if r["row_type"] == "group")
    assert g["observed_max_rss_gb"] == "2.0000" and g["max_rss_source"] == "group_peak"


# --- tool versions ----------------------------------------------------------------------------


def _built_project(project: Path, tmp_path: Path):
    from simmgr.scheduler import make_plan, submit_plan
    from test_scheduler import no_slurm

    pops, cohorts, ests = three_levels(project, tmp_path, n_cohorts=1, n_est=1)
    (tmp_path / "fail_b").unlink()
    config = config_of(project)
    plan = make_plan(config, chain=True)
    submit_plan(config, plan.plan_id)
    collect(config, probe=no_slurm)
    return config, pops, cohorts, ests


def test_the_plan_lists_done_nodes_built_by_another_tool_version_and_can_rebuild_them(project: Path, tmp_path: Path, monkeypatch, capsys) -> None:
    import counting_tool
    from simmgr.frontier import Selection
    from simmgr.scheduler import make_plan
    from simmgr.scheduler_cli import _report_plan

    config, pops, cohorts, ests = _built_project(project, tmp_path)
    marker_versions = {json.loads(p.read_text())["tool_version"] for p in (project / "nodes").glob("*/artifact/artifact.json")}
    assert marker_versions == {"counting-1"}
    same = make_plan(config, chain=True)
    assert same.empty and same.other_versions == {}

    monkeypatch.setattr(counting_tool.CountingTool, "version", "counting-2")
    listed = make_plan(config, chain=True)
    assert listed.empty  # reported, not rebuilt
    assert len(listed.other_versions) == 2 + 2 + 2 and set(listed.other_versions.values()) == {("counting-1", "counting-2")}
    only = make_plan(config, Selection(kinds=("est",)), chain=True)
    assert set(only.other_versions) == {n.id for n in ests.values()} | {n.id for n in cohorts.values()} | {n.id for n in pops.values()}

    _report_plan(listed)
    report = json.loads(capsys.readouterr().out)
    assert report["other_version_nodes"]["count"] == 6 and report["other_version_nodes"]["versions"] == {"counting-1 -> counting-2": 6}

    again = make_plan(config, chain=True, rebuild_other_versions=True)
    assert not again.empty and set(again.frontier.planned) == set(listed.other_versions) and set(again.frontier.forced) == set(listed.other_versions)
    assert json.loads((again.plan_dir / "plan.json").read_text())["flags"]["rebuild_other_versions"] is True


def test_markers_without_a_version_differ_and_a_tool_without_one_is_never_compared(project: Path, tmp_path: Path, monkeypatch) -> None:
    import counting_tool
    from simmgr.scheduler import make_plan

    config, pops, *_ = _built_project(project, tmp_path)
    marker = project / "nodes" / pops["a"].id / "artifact" / "artifact.json"
    data = json.loads(marker.read_text())
    data["tool_version"] = None
    marker.write_text(json.dumps(data))
    assert make_plan(config, chain=True).other_versions == {pops["a"].id: (None, "counting-1")}
    monkeypatch.delattr(counting_tool.CountingTool, "version")
    assert make_plan(config, chain=True).other_versions == {}
