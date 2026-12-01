"""The plans and queue routes behind the Plans and Queue pages (design 4.2, 4.3, D4's acceptance).

On a synthetic project: an array opened to its groups agrees with the plan's task squares and with the
registry; on the pilot (read-only, skipped when it is absent): every plan shows its arrays in the waves and
with the dependencies of ``plan.json``, and task squares agree with the registry's attempt statuses; with a
fake ``squeue``, the queue groups jobs by project and plan and shows pending reasons.
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from pathlib import Path

import pytest

from simmgr.dash import validate
from simmgr.dash.projects import Projects
from simmgr.dash.server import create_app
from simmgr.dash.slurmwatch import SlurmWatch

import synthetic
from dash_client import Client

TOKEN = "test-token"
PILOT = Path("/n/scratch/users/n/nur479/psgw_pilot/project")
PRECEDENCE = ("failed", "running", "queued", "blocked", "pending", "done")


def group_state(statuses: list[str]) -> str:
    """The state of one array task from its node attempts' statuses, written out independently of the data layer."""
    def one(s: str) -> str:
        if s == "succeeded":
            return "done"
        if s == "running":
            return "running"
        if s in ("submitted", "submitting"):
            return "queued"
        if s.startswith("failed") or s in ("not_started_due_to_group_failure", "submission_failed"):
            return "failed"
        if s in ("blocked", "blocked_by_parent"):
            return "blocked"
        return "pending"
    states = {one(s) for s in statuses}
    return next((s for s in PRECEDENCE if s in states), "pending")


def read_only(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db}?mode=ro", uri=True)


def attempts_by_group(db: Path) -> dict[tuple[str, str], list[str]]:
    out: dict[tuple[str, str], list[str]] = {}
    with read_only(db) as conn:
        for plan, group, status in conn.execute("SELECT plan_id, group_id, status FROM attempts WHERE plan_id IS NOT NULL"):
            out.setdefault((plan, group), []).append(status)
    return out


def check_plans(client: Client, pid: str, root: Path) -> int:
    """Every plan's lanes against plan.json and the registry; returns the number of arrays checked."""
    by_group = attempts_by_group(root / "registry" / "simmgr.sqlite")
    listed = client.get(f"/api/p/{pid}/plans")["json"]["plans"]
    plan_dirs = sorted(p.parent for p in (root / "plans").glob("*/plan.json"))
    assert {p["plan_id"] for p in listed} == {d.name for d in plan_dirs}
    checked = 0
    for plan_dir in plan_dirs:
        spec = json.loads((plan_dir / "plan.json").read_text())
        body = client.get(f"/api/p/{pid}/plan/{plan_dir.name}")["json"]
        assert validate.errors("plan", body) == []
        want_waves: dict[int, list[dict]] = {}
        for a in spec["arrays"]:
            want_waves.setdefault(a["wave"], []).append(a)
        assert [w["wave"] for w in body["waves"]] == sorted(want_waves), plan_dir.name
        for w in body["waves"]:
            assert [a["array_id"] for a in w["arrays"]] == [a["array_id"] for a in want_waves[w["wave"]]]
            for shown, want in zip(w["arrays"], want_waves[w["wave"]]):
                assert shown["depends_on"] == want.get("depends_on", []), (plan_dir.name, want["array_id"])
                assert shown["depends_on_jobs"] == [str(j) for j in want.get("depends_on_jobs", [])]
                assert shown["request"] == {"time_minutes": want["time_minutes"], "ram_gb": want["ram_gb"], "cpus": want["cpus"]}
                assert shown["tasks"] == want["tasks"] == len(shown["task_states"])
                # task squares agree with the registry's attempt statuses
                for task in shown["task_states"]:
                    expect = group_state(by_group.get((plan_dir.name, task["group_id"]), []))
                    assert task["state"] == expect, (plan_dir.name, shown["array_id"], task["group_id"])
                    assert task["nodes"] == len(by_group.get((plan_dir.name, task["group_id"]), []))
                # and the array opened to its groups says the same, attempt by attempt
                opened = client.get(f"/api/p/{pid}/plan/{plan_dir.name}/array/{shown['array_id']}")["json"]
                assert validate.errors("plan_array", opened) == []
                assert [g["index"] for g in opened["groups"]] == [t["index"] for t in shown["task_states"]]
                assert [g["state"] for g in opened["groups"]] == [t["state"] for t in shown["task_states"]]
                for g in opened["groups"]:
                    assert sorted(a["status"] for a in g["attempts"]) == sorted(by_group.get((plan_dir.name, g["group_id"]), []))
                checked += 1
    return checked


@pytest.fixture()
def synth(tmp_path: Path):
    return synthetic.build(tmp_path / "proj", n_pops=3, traits_per_pop=2, measures_per_trait=2, seed=3)


def test_arrays_open_to_their_groups_on_a_synthetic_project(synth) -> None:
    root = Path(synth["root"])
    client = Client(create_app(Projects.from_roots([root], live=False), token=TOKEN), TOKEN)
    assert check_plans(client, "proj", root) >= 1
    missing = client.get("/api/p/proj/plan/plan_001/array/array_999")
    assert missing["status"] == 404 and missing["json"]["error"]["code"]
    assert client.get("/api/p/proj/plan/plan_999/array/array_001")["status"] == 404


@pytest.mark.skipif(not (PILOT / "registry" / "simmgr.sqlite").is_file(), reason="the pilot project is not on this machine")
def test_pilot_plans_show_arrays_in_waves_with_their_dependencies() -> None:
    projects = Projects.from_roots([PILOT], live=False)
    client = Client(create_app(projects, token=TOKEN), TOKEN)
    pid = client.get("/api/projects")["json"]["projects"][0]["id"]
    assert check_plans(client, pid, PILOT) >= 9


def fake_slurm(bin_dir: Path, squeue_lines: list[str]) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name, out in (("squeue", "\n".join(squeue_lines)), ("sacct", ""), ("sshare", "acct|me|1|0.5|10|0.1|0.42")):
        script = bin_dir / name
        script.write_text(f"#!/bin/sh\ncat <<'EOF'\n{out}\nEOF\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)


def test_the_queue_groups_jobs_by_project_and_shows_pending_reasons(synth, tmp_path: Path, monkeypatch) -> None:
    with sqlite3.connect(synth["db"]) as conn:
        plan, job = conn.execute("SELECT plan_id, slurm_job_id FROM attempts WHERE status = 'submitted' AND slurm_job_id IS NOT NULL "
                                 "ORDER BY attempt_id LIMIT 1").fetchone()
    name = f"simmgr_{plan}_array_001"
    lines = [f"{job}_1|{job}1|{job}|1|{name}|PENDING|Dependency|0:00|30:00|n/a|2026-12-01T19:30:00|2026-12-01T18:00:00",
             f"{job}_2|{job}2|{job}|2|{name}|PENDING|Priority|0:00|30:00|n/a|N/A|2026-12-01T18:00:00",
             f"{job}_3|{job}3|{job}|3|{name}|RUNNING|None|2:00|30:00|node-1|N/A|2026-12-01T18:00:00",
             "9000001|9000001|9000001|N/A|interactive|RUNNING|None|1:00:00|12:00:00|node-2|N/A|2026-12-01T17:00:00"]
    fake_slurm(tmp_path / "bin", lines)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    client = Client(create_app(Projects.from_roots([synth["root"]], slurm=SlurmWatch(user="me"), live=True), token=TOKEN), TOKEN)
    q = client.get("/api/queue")["json"]
    assert validate.errors("queue", q) == []
    mine, other = q["groups"][0], q["groups"][-1]
    assert mine["project"] == "proj" and not mine["closed"]
    assert other["project"] is None and other["closed"] and other["title"] == "other jobs"
    jobs = [j for p in mine["plans"] for a in p["arrays"] for j in a["jobs"]]
    assert {(j["state"], j["reason"]) for j in jobs} >= {("PENDING", "Dependency"), ("PENDING", "Priority"), ("RUNNING", None)}
    assert [j["start_estimate"] is not None for j in jobs if j["reason"] == "Dependency"] == [True]
    assert [j["name"] for p in other["plans"] for a in p["arrays"] for j in a["jobs"]] == ["interactive"]
    assert q["totals"] == {"running": 2, "pending": 2}
