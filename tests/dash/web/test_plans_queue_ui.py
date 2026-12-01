"""The Plans and Queue pages, driven in Chromium (D4's acceptance, design 10.1).

``acceptance_d4.mjs`` runs on the fixtures, and on live servers whose expected pages this module works out
independently from ``plan.json``, ``arrays.tsv`` and the registry:

- a synthetic project with a fake ``squeue``: the queue groups jobs by project and shows pending reasons;
- a synthetic project without Slurm: lanes, dependencies and task squares equal what the files say;
- the pilot project (read-only, ``--no-live``; skipped when absent): the same for each of its nine plans.

Needs Node and the ``playwright`` package (set PLAYWRIGHT_DIR); otherwise the tests are skipped.
"""

from __future__ import annotations

import csv
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import synthetic  # noqa: E402
from test_dash_plans import PILOT, attempts_by_group, fake_slurm, group_state  # noqa: E402


def _playwright_dir() -> str | None:
    for d in filter(None, [os.environ.get("PLAYWRIGHT_DIR"), str(HERE)]):
        if (Path(d) / "node_modules" / "playwright").is_dir():
            return d
    return None


needs_browser = pytest.mark.skipif(shutil.which("node") is None or _playwright_dir() is None,
                                   reason="needs node and the playwright package (set PLAYWRIGHT_DIR)")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """``python -m simmgr.dash serve`` on one project root, as a subprocess; ``url`` carries the token."""

    def __init__(self, root: Path, live: bool, path_prefix: Path | None = None):
        env = dict(os.environ)
        if path_prefix:
            env["PATH"] = f"{path_prefix}{os.pathsep}{env['PATH']}"
        argv = [sys.executable, "-m", "simmgr.dash", "serve", "--project", str(root), "--port", str(_free_port())]
        if not live:
            argv.append("--no-live")
        self.proc = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                     cwd=str(HERE.parents[2]))
        line = self.proc.stdout.readline()
        assert "http://" in line, line + (self.proc.stderr.read() if self.proc.poll() is not None else "")
        self.url = line.split("simmgr dashboard:")[1].strip()
        port = int(self.url.split("//")[1].split("/")[0].split(":")[1])
        for _ in range(100):  # the address is printed before the socket is listening
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)

    def get(self, route: str):
        base, _, query = self.url.partition("?")
        with urllib.request.urlopen(f"{base.rstrip('/')}{route}?{query}") as r:
            return json.load(r)

    def close(self) -> None:
        self.proc.terminate()
        self.proc.wait(timeout=10)


def expected_plans(root: Path, pid: str) -> dict:
    """What each plan page must show: from plan.json, arrays.tsv and the registry, not from the API."""
    by_group = attempts_by_group(root / "registry" / "simmgr.sqlite")
    plans, opened = {}, {}
    for plan_dir in sorted((root / "plans").glob("*/plan.json")):
        d = plan_dir.parent
        spec = json.loads(plan_dir.read_text())
        with (d / "arrays.tsv").open() as f:
            tasks: dict[str, list[dict]] = {}
            for row in csv.DictReader(f, delimiter="\t"):
                tasks.setdefault(row["array_id"], []).append(row)
        waves: dict[int, list[dict]] = {}
        for a in spec["arrays"]:
            rows = sorted(tasks.get(a["array_id"], []), key=lambda r: int(r["array_task_index"]))
            waves.setdefault(a["wave"], []).append({
                "id": a["array_id"], "deps": a.get("depends_on", []),
                "depJobs": [str(j) for j in a.get("depends_on_jobs", [])],
                "squares": [group_state(by_group.get((d.name, r["group_id"]), [])) for r in rows]})
        plans[d.name] = {"waves": [{"wave": w, "arrays": waves[w]} for w in sorted(waves)]}
        first = spec["arrays"][0]["array_id"]
        opened[d.name] = {"array": first, "rows": sum(len(by_group.get((d.name, r["group_id"]), []))
                                                      for r in tasks.get(first, []))}
    return {"project": pid, "plans": plans, "opened": opened}


def run_acceptance(tmp_path: Path, *extra: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PLAYWRIGHT_DIR=_playwright_dir(), PYTHON=sys.executable)
    return subprocess.run(["node", str(HERE / "acceptance_d4.mjs"), "--no-shots", "--out", str(tmp_path), *extra],
                          env=env, capture_output=True, text=True, timeout=600)


@needs_browser
def test_fixtures(tmp_path: Path) -> None:
    r = run_acceptance(tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr


@needs_browser
def test_synthetic_plans_on_a_live_server(tmp_path: Path) -> None:
    built = synthetic.build(tmp_path / "proj", n_pops=3, traits_per_pop=2, measures_per_trait=2, seed=3)
    server = Server(Path(built["root"]), live=False)
    try:
        expect = tmp_path / "expect.json"
        expect.write_text(json.dumps(expected_plans(Path(built["root"]), "proj")))
        r = run_acceptance(tmp_path, "--live", server.url, "--expect", str(expect))
    finally:
        server.close()
    assert r.returncode == 0, r.stdout + r.stderr


@needs_browser
def test_queue_on_a_fake_squeue(tmp_path: Path) -> None:
    built = synthetic.build(tmp_path / "proj", n_pops=3, traits_per_pop=2, measures_per_trait=2, seed=3)
    with sqlite3.connect(built["db"]) as conn:
        plan, job = conn.execute("SELECT plan_id, slurm_job_id FROM attempts WHERE status = 'submitted' "
                                 "AND slurm_job_id IS NOT NULL ORDER BY attempt_id LIMIT 1").fetchone()
    name = f"simmgr_{plan}_array_001"
    lines = [f"{job}_1|{job}1|{job}|1|{name}|PENDING|Dependency|0:00|30:00|n/a|2026-12-01T19:30:00|2026-12-01T18:00:00",
             f"{job}_2|{job}2|{job}|2|{name}|PENDING|Priority|0:00|30:00|n/a|N/A|2026-12-01T18:00:00",
             f"{job}_3|{job}3|{job}|3|{name}|RUNNING|None|2:00|30:00|node-1|N/A|2026-12-01T18:00:00",
             "9000001|9000001|9000001|N/A|interactive|RUNNING|None|1:00:00|12:00:00|node-2|N/A|2026-12-01T17:00:00"]
    fake_slurm(tmp_path / "bin", lines)
    server = Server(Path(built["root"]), live=True, path_prefix=tmp_path / "bin")
    try:
        expect = tmp_path / "expect.json"
        expect.write_text(json.dumps({"project": "proj", "plans": {}, "queue": {
            "project": "proj", "groups": [["proj", True], ["", False]], "reasons": ["Dependency", "Priority"],
            "jobs": [3, 1], "running": 2}}))
        r = run_acceptance(tmp_path, "--live", server.url, "--expect", str(expect))
    finally:
        server.close()
    assert r.returncode == 0, r.stdout + r.stderr


@needs_browser
@pytest.mark.skipif(not (PILOT / "registry" / "simmgr.sqlite").is_file(), reason="the pilot project is not on this machine")
def test_pilot_plans(tmp_path: Path) -> None:
    server = Server(PILOT, live=False)
    try:
        pid = server.get("/api/projects")["projects"][0]["id"]
        expect = tmp_path / "expect.json"
        data = expected_plans(PILOT, pid)
        assert len(data["plans"]) >= 9
        expect.write_text(json.dumps(data))
        r = run_acceptance(tmp_path, "--live", server.url, "--expect", str(expect))
    finally:
        server.close()
    assert r.returncode == 0, r.stdout + r.stderr
