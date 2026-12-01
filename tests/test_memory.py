"""Per-node peak memory (reading /proc), Slurm's sampling interval, and what collect trusts."""

from __future__ import annotations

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
