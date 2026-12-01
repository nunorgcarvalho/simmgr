from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from simmgr import registry as reg
from simmgr.artifacts import is_complete
from simmgr.claims import try_claim
from simmgr.init_project import init_project
from simmgr.nodestore import claim_path, node_dir, store_nodes

from store_helpers import add, lines

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def project(tmp_path: Path):
    root = tmp_path / "proj"
    init_project(root)
    return root


def simmgr(*args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": f"{ROOT}:{ROOT / 'tests'}"}
    return subprocess.run([sys.executable, "-m", "simmgr.cli", *args], capture_output=True, text=True, env=env)


def register(project: Path, *nodes) -> None:
    db = project / "registry" / "simmgr.sqlite"
    reg.initialize(db)
    with reg.connect(db) as conn:
        store_nodes(conn, project / "nodes", "counting_tool:tool", nodes)


def test_run_node_exit_codes_and_registry_tool_lookup(project: Path, tmp_path: Path) -> None:
    log = tmp_path / "log"
    cfg = str(project / "project_config.yaml")
    pop = add(project / "nodes", "pop", {"log": str(log)})
    cohort = add(project / "nodes", "cohort", {"log": str(log)}, {"pop": pop.id})
    register(project, pop, cohort)

    blocked = simmgr("run-node", "--project-config", cfg, "--node", cohort.id)
    assert blocked.returncode == 3 and json.loads(blocked.stdout)["outcome"] == "blocked"

    built = simmgr("run-node", "--project-config", cfg, "--node", pop.id)  # tool from the registry
    assert built.returncode == 0 and json.loads(built.stdout)["outcome"] == "built", built.stderr
    skipped = simmgr("run-node", "--project-config", cfg, "--node", pop.id)
    assert skipped.returncode == 0 and json.loads(skipped.stdout)["outcome"] == "skipped"
    assert len(lines(log)) == 1

    forced = simmgr("run-node", "--project-config", cfg, "--node", pop.id, "--force")
    assert forced.returncode == 0 and json.loads(forced.stdout)["outcome"] == "built" and len(lines(log)) == 2

    held = try_claim(claim_path(project / "nodes", cohort.id))
    busy = simmgr("run-node", "--project-config", cfg, "--node", cohort.id, "--tool", "counting_tool:tool")
    assert busy.returncode == 75 and json.loads(busy.stdout)["outcome"] == "claimed"
    held.release()
    assert simmgr("run-node", "--project-config", cfg, "--node", cohort.id).returncode == 0
    assert is_complete(project / "nodes", cohort.id, "full")


def test_run_node_failure_exit_code_and_unregistered_node(project: Path, tmp_path: Path) -> None:
    cfg = str(project / "project_config.yaml")
    bad = add(project / "nodes", "pop", {"fail": True})
    register(project, bad)
    result = simmgr("run-node", "--project-config", cfg, "--node", bad.id)
    assert result.returncode == 1 and json.loads(result.stdout)["status"] == "failed_simulator_error"
    stray = add(project / "nodes", "pop", {"stray": 1})
    missing = simmgr("run-node", "--project-config", cfg, "--node", stray.id)
    assert missing.returncode != 0 and "not in the registry" in missing.stderr


def test_run_node_group_subcommand(project: Path, tmp_path: Path) -> None:
    log = tmp_path / "log"
    cfg = str(project / "project_config.yaml")
    pop = add(project / "nodes", "pop", {"log": str(log)})
    cohort = add(project / "nodes", "cohort", {"log": str(log), "use_load": True}, {"pop": pop.id})
    register(project, pop, cohort)
    ids = project / "ids.txt"
    ids.write_text(f"{cohort.id}\n{pop.id}\n")
    result = simmgr("run-node-group", "--project-config", cfg, "--nodes-file", str(ids), "--group-log", str(tmp_path / "g.jsonl"))
    assert result.returncode == 0, result.stderr
    assert [json.loads(l)["outcome"] for l in result.stdout.splitlines()] == ["built", "built"]
    assert json.loads(result.stderr.strip().splitlines()[-1])["counts"] == {"built": 2}
    assert (tmp_path / "g.jsonl").exists()
    none = simmgr("run-node-group", "--project-config", cfg)
    assert none.returncode != 0


def test_two_cli_processes_build_one_node_once(project: Path, tmp_path: Path) -> None:
    log = tmp_path / "log"
    cfg = str(project / "project_config.yaml")
    pop = add(project / "nodes", "pop", {"log": str(log), "sleep": 1.0})
    register(project, pop)
    env = {**os.environ, "PYTHONPATH": f"{ROOT}:{ROOT / 'tests'}"}
    cmd = [sys.executable, "-m", "simmgr.cli", "run-node", "--project-config", cfg, "--node", pop.id]
    procs = [subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True, env=env) for _ in range(4)]
    outs = [json.loads(p.communicate()[0])["outcome"] for p in procs]
    assert outs.count("built") == 1 and set(outs) <= {"built", "claimed", "skipped"}
    assert len(lines(log)) == 1
