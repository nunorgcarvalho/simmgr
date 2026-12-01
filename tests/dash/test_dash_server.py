"""The server: every response validates, the token guards every route, logs stay inside the project,
Slurm is asked on a timer whatever the number of page loads, and the overlay shows uncollected states."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from pathlib import Path

import pytest

from simmgr import status as st
from simmgr.dash.projects import Projects
from simmgr.dash.server import create_app
from simmgr.dash.slurmwatch import SlurmWatch

import synthetic
from crawl import crawl
from dash_client import Client

TOKEN = "test-token"


def tree_digest(root: Path) -> dict[str, tuple]:
    return {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture()
def synth(tmp_path: Path):
    return synthetic.build(tmp_path / "proj", n_pops=3, traits_per_pop=2, measures_per_trait=2, seed=3)


def test_full_crawl_validates_and_writes_nothing(synth) -> None:
    before = tree_digest(Path(synth["root"]))
    projects = Projects.from_roots([synth["root"]], live=False)
    result = crawl(Client(create_app(projects, token=TOKEN), TOKEN))
    assert result["errors"] == [] and result["invalid"] == []
    assert result["counts"]["proj"]["nodes"] == synth["nodes"]
    assert result["requests"] > 100
    assert tree_digest(Path(synth["root"])) == before


def test_no_route_answers_without_the_token(synth) -> None:
    projects = Projects.from_roots([synth["root"]], live=False)
    app = create_app(projects, token=TOKEN)
    node = next(iter(synth["status"]))
    paths = []
    for route in app.routes:
        path = getattr(route, "path", "")
        paths.append(path.replace("{pid}", "proj").replace("{nid}", node).replace("{sid}", "x")
                     .replace("{aid}", "x").replace("{plan_id}", "plan_001"))
    assert "/api/p/proj/tree" in paths and "/api/refresh" in paths
    client = Client(app)
    for path in paths + ["/", "/index.html", "/docs", "/openapi.json", "/api/nonexistent"]:
        r = client.get(path, token=False)
        assert r["status"] == 401, path
        assert client.get(path, {"token": "wrong"}, token=False)["status"] == 401, path
    ok = client.get("/api/projects", {"token": TOKEN}, token=False)
    assert ok["status"] == 200 and "simmgr_dash_token" in ok["headers"].get("set-cookie", "")
    assert client.get("/api/projects", headers={"Cookie": f"simmgr_dash_token={TOKEN}"}, token=False)["status"] == 200
    assert client.get("/api/projects", headers={"Authorization": f"Bearer {TOKEN}"}, token=False)["status"] == 200


def test_logs_outside_the_project_are_refused(synth, tmp_path: Path) -> None:
    root = Path(synth["root"])
    outside = tmp_path / "secret.txt"
    outside.write_text("not for the dashboard\n")
    with sqlite3.connect(synth["db"]) as conn:  # the test plays a corrupted registry and a planted symlink
        a1, a2 = [r[0] for r in conn.execute(
            "SELECT attempt_id FROM attempts WHERE slurm_job_id IS NOT NULL ORDER BY attempt_id LIMIT 2")]
        conn.execute("UPDATE attempts SET attempt_log_path = ? WHERE attempt_id = ?", (str(outside), a1))
        row = conn.execute("SELECT plan_id, array_id, slurm_job_id, slurm_array_task_id FROM attempts WHERE attempt_id = ?",
                           (a2,)).fetchone()
    err = root / "logs" / "slurm" / f"{row[0]}_{row[1]}.{row[2]}_{row[3]}.err"
    err.unlink()
    err.symlink_to(outside)
    client = Client(create_app(Projects.from_roots([synth["root"]], live=False), token=TOKEN), TOKEN)
    r = client.get("/api/p/proj/log", {"attempt": a1, "stream": "group"})
    assert r["status"] == 403 and r["json"]["error"]["code"] == "refused"
    r = client.get("/api/p/proj/log", {"attempt": a2, "stream": "err"})
    assert r["status"] == 403
    assert client.get("/api/p/proj/log", {"attempt": a2, "stream": "../../etc/passwd"})["status"] == 400
    assert client.get("/api/p/proj/log", {"attempt": "nope", "stream": "out"})["status"] == 404
    attempt = client.get(f"/api/p/proj/attempt/{a2}")["json"]
    assert {s["stream"]: s["available"] for s in attempt["streams"]}["err"] is False
    good = client.get("/api/p/proj/log", {"attempt": a2, "stream": "out", "tail": 1})
    assert good["status"] == 200 and good["json"]["lines"] == ["line two"]


def test_errors_and_conditional_responses(synth) -> None:
    client = Client(create_app(Projects.from_roots([synth["root"]], live=False), token=TOKEN), TOKEN)
    assert client.get("/api/p/nope/summary")["status"] == 404
    assert client.get("/api/p/proj/node/ffffffffffffffff")["status"] == 404
    assert client.get("/api/p/proj/tree", {"by": "kind", "where": "kind=measure and"})["status"] == 400
    assert client.get("/api/p/proj/tree", {"by": "bogus"})["status"] == 400
    assert client.get("/api/p/proj/tree", {"by": "kind", "path": "not json"})["status"] == 400
    first = client.get("/api/p/proj/summary")
    etag = first["headers"]["etag"]
    again = client.get("/api/p/proj/summary", headers={"If-None-Match": etag})
    assert again["status"] == 304 and again["body"] == b""
    changed = client.get("/api/changed")["json"]
    assert changed["changed"] == [] and set(changed["fingerprints"]) == {"proj"}
    since = json.dumps(changed["fingerprints"])
    assert client.get("/api/changed", {"since": since})["json"]["changed"] == []
    assert client.get("/api/changed", {"since": json.dumps({"proj": "old"})})["json"]["changed"] == ["proj"]
    tree = client.get("/api/p/proj/tree", {"hierarchy": "By submission"})["json"]
    assert tree["unit"] == "attempt" and tree["by"] == ["plan", "wave", "array", "group"]


# --- Slurm: a fake squeue/sacct/sshare on the path, a fake clock ------------------------------------------


def fake_slurm(bin_dir: Path, log: Path, squeue_lines: list[str]) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name, out in (("squeue", "\n".join(squeue_lines)), ("sacct", ""), ("sshare", "acct|me|1|0.5|10|0.1|0.42")):
        script = bin_dir / name
        script.write_text(f"#!/bin/sh\necho \"{name} $*\" >> {log}\ncat <<'EOF'\n{out}\nEOF\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)


def test_ten_page_loads_in_a_minute_ask_slurm_at_most_twice(synth, tmp_path: Path, monkeypatch) -> None:
    with sqlite3.connect(synth["db"]) as conn:
        jobs = sorted({r[0] for r in conn.execute("SELECT DISTINCT slurm_job_id FROM attempts WHERE status IN ('running', 'submitted')")})
        tasks = conn.execute("SELECT slurm_job_id, slurm_array_task_id, status FROM attempts WHERE status IN ('running', 'submitted')").fetchall()
    lines = [f"{j}_{t}|{j}{t}|{j}|{t}|simmgr_plan_001_array_001|{'RUNNING' if s == 'running' else 'PENDING'}|None|1:00|30:00|n1|N/A|2026-12-01T13:00:00"
             for j, t, s in tasks]
    log = tmp_path / "slurm_calls.log"
    fake_slurm(tmp_path / "bin", log, lines)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    clock = [1000.0]
    slurm = SlurmWatch(user="me", clock=lambda: clock[0])
    projects = Projects.from_roots([synth["root"]], slurm=slurm, live=True)
    client = Client(create_app(projects, token=TOKEN), TOKEN)
    for i in range(10):  # one load every 6 s: the project page asks for its summary and its tree
        for path in ("/api/p/proj/summary", "/api/p/proj/tree"):
            assert client.get(path)["status"] == 200
        clock[0] += 6.0
    calls = log.read_text().splitlines()
    squeue = [c for c in calls if c.startswith("squeue")]
    assert len(squeue) <= 2, calls
    assert all(c.startswith(("squeue -u me -h -r", "sacct -j", "sshare")) for c in calls)
    assert len(calls) <= 2, calls  # nothing left the queue, so no sacct; the project page needs no fairshare
    assert jobs  # the synthetic project has active jobs to ask about
    # the list of projects also shows fairshare: one sshare more, once per ten minutes
    for i in range(10):
        assert client.get("/api/projects")["status"] == 200
        clock[0] += 6.0
    calls = log.read_text().splitlines()
    assert sum(c.startswith("sshare") for c in calls) == 1
    assert sum(c.startswith("squeue") for c in calls) <= 4
    # a forced refresh runs the due queries, and not again within ten seconds
    ran = client.get("/api/refresh")["json"]
    assert "squeue" in ran["ran"]
    assert client.get("/api/refresh")["json"]["ran"] == []


def test_the_overlay_shows_uncollected_states(synth, tmp_path: Path, monkeypatch) -> None:
    root = Path(synth["root"])
    with sqlite3.connect(synth["db"]) as conn:
        row = conn.execute("SELECT attempt_id, node_id, plan_id, group_id, slurm_job_id, slurm_array_task_id FROM attempts "
                           "WHERE status = 'submitted' ORDER BY attempt_id LIMIT 1").fetchone()
    aid, node, plan, group, job, task = row
    with (root / "logs" / "groups" / f"{plan}_{group}.jsonl").open("a") as handle:  # the task started meanwhile
        handle.write(json.dumps({"event": "group_node_started", "attempt_id": aid, "node_id": node,
                                 "timestamp": synthetic.NOW}) + "\n")
    log = tmp_path / "calls.log"
    fake_slurm(tmp_path / "bin", log, [f"{job}_{task}|{job}9|{job}|{task}|simmgr_{plan}_array_001|RUNNING|None|1:00|30:00|n1|N/A|N/A"])
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    before = tree_digest(root)
    projects = Projects.from_roots([synth["root"]], slurm=SlurmWatch(user="me"), live=True)
    client = Client(create_app(projects, token=TOKEN), TOKEN)
    panel = client.get(f"/api/p/proj/node/{node}")["json"]
    assert panel["node"]["status"] == st.RUNNING and panel["node"]["live"] is True
    assert "not yet collected" in panel["node"]["live_note"]
    assert panel["live_as_of"] is not None
    leaves = client.get("/api/p/proj/tree", {"by": "kind,status.exact", "path": json.dumps([synth["kind"][node], "running"])})["json"]
    assert any(leaf["node"] == node and leaf["live"] for leaf in leaves["leaves"])
    with sqlite3.connect(synth["db"]) as conn:
        assert conn.execute("SELECT status FROM attempts WHERE attempt_id = ?", (aid,)).fetchone()[0] == st.SUBMITTED
    assert tree_digest(root) == before
