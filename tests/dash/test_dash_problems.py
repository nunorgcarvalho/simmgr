"""The problems list (design 4.1): a synthetic project with one instance of every problem lists each with
its command, a past timeout that was retried is not a problem, and the dashboard writes nothing."""

from __future__ import annotations

import csv
import json
import os
import sqlite3
import time
from pathlib import Path

import pytest

from simmgr import status as st
from simmgr.dash.overview import problems_of
from simmgr.dash.projects import Projects
from simmgr.dash.problems import project_problems

import synthetic

OLD = "2026-12-01T10:00:00+00:00"
ATTEMPT_COLUMNS = ("attempt_id, node_id, attempt, status, plan_id, group_id, array_id, slurm_job_id, slurm_array_task_id, "
                   "allocated_time_minutes, allocated_ram_gb, allocated_cpus, created_at, submitted_at, started_at, "
                   "ended_at, elapsed_seconds, max_rss_gb, max_rss_source, exit_code, updated_at")


def plant(conn: sqlite3.Connection, node: str, statuses: list[str], ram: float = 4.0, minutes: int = 30,
          group: str = "gplant") -> None:
    """Give ``node`` exactly these attempts (oldest first) and make the last one its status."""
    conn.execute("DELETE FROM attempts WHERE node_id = ?", (node,))
    for k, status in enumerate(statuses, 1):
        ended = status not in (st.RUNNING, st.SUBMITTED)
        conn.execute(f"INSERT INTO attempts({ATTEMPT_COLUMNS}) VALUES ({','.join('?' * 21)})",
                     (f"{node}_a{k}", node, k, status, "plan_001", f"{group}_{node[:6]}", "array_001", "70000001", "1",
                      minutes, ram, 1, synthetic.NOW, synthetic.NOW, synthetic.NOW if status != st.SUBMITTED else None,
                      synthetic.NOW if ended else None, 60.0 if ended else None, 1.0 if ended else None,
                      "worker" if ended else None, 137 if status == st.FAILED_OOM else None, synthetic.NOW))
    conn.execute("UPDATE nodes SET status = ?, attempt_count = ? WHERE id = ?", (statuses[-1], len(statuses), node))


@pytest.fixture()
def planted(tmp_path: Path):
    info = synthetic.build(tmp_path / "proj", n_pops=4, traits_per_pop=3, measures_per_trait=3, seed=11)
    root = Path(info["root"])
    measures = sorted(n for n, k in info["kind"].items() if k == "measure")
    names = ["oom", "timeout", "at_ceiling", "tool_error", "exhausted", "blocked", "errors", "stale", "ended",
             "capped", "retried", "old_a", "old_b"]
    nodes = dict(zip(names, measures))
    with sqlite3.connect(info["db"]) as conn:
        # none of the synthetic project's own random failures, so each count below is exactly what is planted
        conn.execute("DELETE FROM attempts")
        conn.execute("UPDATE nodes SET status = 'ready', attempt_count = 0")
        plant(conn, nodes["oom"], [st.FAILED_OOM])
        plant(conn, nodes["timeout"], [st.FAILED_TIMEOUT])
        plant(conn, nodes["at_ceiling"], [st.FAILED_OOM], ram=128.0)
        plant(conn, nodes["tool_error"], [st.FAILED_SIMULATOR_ERROR])
        plant(conn, nodes["exhausted"], [st.FAILED_SIMULATOR_ERROR] * 3)
        plant(conn, nodes["retried"], [st.FAILED_TIMEOUT, st.SUBMITTED])  # a past timeout, retried and queued
        plant(conn, nodes["capped"], [st.SUBMITTED], minutes=720)
        plant(conn, nodes["stale"], [st.SUBMITTED])
        plant(conn, nodes["ended"], [st.SUBMITTED])
        conn.execute("UPDATE nodes SET status = ? WHERE id = ?", (st.BLOCKED, nodes["blocked"]))
        plant(conn, nodes["errors"], [st.SUCCEEDED])
        conn.execute("UPDATE nodes SET summary_json = ? WHERE id = ?", (json.dumps({"n_records": 5, "n_errors": 2}), nodes["errors"]))
        for key in ("old_a", "old_b"):
            plant(conn, nodes[key], [st.SUCCEEDED])
        conn.execute("UPDATE nodes SET updated_at = ? WHERE id IN (?, ?)", (OLD, nodes["old_a"], nodes["old_b"]))
        conn.execute("UPDATE nodes SET artifact_path = 'artifact' WHERE id IN (?, ?, ?)", (nodes["old_a"], nodes["old_b"], nodes["errors"]))
        conn.commit()
    # completion markers: the two old nodes were built by another version, the errors node by the current one
    for key, version in (("old_a", "0.9"), ("old_b", "0.9"), ("errors", "1.0")):
        marker = root / "nodes" / nodes[key] / "artifact" / "artifact.json"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({"schema": "simmgr.artifact/1", "node_id": nodes[key], "kind": "measure", "tool": "t",
                                      "tool_version": version, "files": {}, "created_at": synthetic.NOW, "summary": {}}))
    # a complete artifact for a node the registry still calls submitted: ended, not collected
    with sqlite3.connect(info["db"]) as conn:
        digest = conn.execute("SELECT digest FROM nodes WHERE id = ?", (nodes["ended"],)).fetchone()[0]
    ended = root / "nodes" / nodes["ended"] / "artifact"
    ended.mkdir(parents=True, exist_ok=True)
    (ended / "artifact.json").write_text(json.dumps({"schema": "simmgr.artifact/1", "node_id": nodes["ended"], "kind": "measure",
                                                     "tool": "t", "tool_version": "1.0", "digest": digest, "files": {},
                                                     "created_at": synthetic.NOW, "summary": {}}))
    # an old heartbeat
    claim = root / "nodes" / nodes["stale"] / "claim"
    claim.mkdir(parents=True, exist_ok=True)
    (claim / "owner.json").write_text(json.dumps({"host": "n1", "pid": 1}))
    (claim / "heartbeat").write_text("")
    long_ago = time.time() - 7200
    os.utime(claim / "heartbeat", (long_ago, long_ago))
    # the plan's flag: a request capped at the limit
    plan_dir = root / "plans" / "plan_001"
    path = plan_dir / "resource_assessment.tsv"
    rows = list(csv.DictReader(path.open(), delimiter="\t"))
    for row in rows:
        row["resource_limit_status"] = "ok"
    rows.append({"node_id": nodes["capped"], "kind": "measure", "attempt_id": f"{nodes['capped']}_a1", "status": "submitted",
                 "verdict": "unknown", "row_type": "node", "group_id": "gplant", "resource_limit_status": "time_capped"})
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]), delimiter="\t")
        writer.writeheader()
        writer.writerows(rows)
    (root / "logs" / "slurm" / "plan_001_array_001.70000001_1.err").write_text("noise\nTraceback (most recent call last):\nRuntimeError: bad draw\n")
    (root / "dashboard" / "labels" / "labels.jsonl").open("a").write("{not json\n")  # a sidecar problem
    return info, nodes


def by_code(rows: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(r["code"], []).append(r)
    return out


def test_one_instance_of_each_problem_lists_with_its_command(planted) -> None:
    info, nodes = planted
    projects = Projects.from_roots([info["root"]], live=True)
    project = projects.get("proj")
    view = project.view()
    queue = [{"state": "PENDING", "pending_minutes": 500, "reason": "Priority", "array_job_id": "1", "raw_id": "1"}]
    rows = project_problems(view, "proj", project.config_path, project.nodes_dir, queue, project.sidecars().problems,
                            config=project.config)
    codes = by_code(rows)
    assert {"oom", "timeout", "at_ceiling", "tool_error", "attempts_exhausted", "blocked", "finished_with_errors",
            "plan_partly_submitted", "stale_claim", "pending_long", "other_version",
            "time_capped", "sidecar_error"} <= set(codes), sorted(codes)
    one = lambda code: [r for r in codes[code]]
    # each failed node lands in exactly one row
    assert one("oom")[0]["nodes"] == [nodes["oom"]]
    assert one("timeout")[0]["nodes"] == [nodes["timeout"]]
    assert one("at_ceiling")[0]["nodes"] == [nodes["at_ceiling"]] and one("at_ceiling")[0]["command"] is None
    assert one("tool_error")[0]["nodes"] == [nodes["tool_error"]]
    assert one("attempts_exhausted")[0]["nodes"] == [nodes["exhausted"]]
    assert "RuntimeError: bad draw" in one("tool_error")[0]["evidence"]  # the last lines of the error file
    # a past timeout that was retried and is now queued is not a problem
    assert all(nodes["retried"] not in r["nodes"] for r in rows)
    assert one("blocked")[0]["nodes"] == [nodes["blocked"]]
    assert one("finished_with_errors")[0]["nodes"] == [nodes["errors"]]
    assert one("stale_claim")[0]["nodes"] == [nodes["stale"]]
    # an ended node not yet collected is not a problem: it is counted beside the registry's age
    assert "ended_not_collected" not in codes and all(nodes["ended"] not in r["nodes"] for r in rows)
    from simmgr.dash.problems import not_collected
    behind = not_collected(view, project.config_path)
    assert behind["count"] >= 1 and behind["command"]["command"].startswith("simmgr collect ")
    assert one("time_capped")[0]["nodes"] == [nodes["capped"]]
    assert sorted(one("other_version")[0]["nodes"]) == sorted([nodes["old_a"], nodes["old_b"]])
    assert one("pending_long")[0]["count"] == 1
    # the commands the design lists
    for code in ("oom", "timeout", "tool_error", "attempts_exhausted", "plan_partly_submitted", "stale_claim",
                 "other_version"):
        assert one(code)[0]["command"] and one(code)[0]["command"]["command"].startswith(("simmgr ", "cat ")), code
    assert "--retry-policy oom" in one("oom")[0]["command"]["command"]
    assert "--retry-policy timeout" in one("timeout")[0]["command"]["command"]
    assert "--rebuild-other-versions" in one("other_version")[0]["command"]["command"]
    for code in ("at_ceiling", "blocked", "time_capped", "finished_with_errors", "pending_long"):
        assert one(code)[0]["command"] is None, code
    # a row's --where selects exactly its nodes
    from simmgr.dash.where import Evaluator
    ev = Evaluator(view, project.nodes_dir)
    for code in ("oom", "timeout", "at_ceiling", "tool_error", "attempts_exhausted", "time_capped", "other_version"):
        row = one(code)[0]
        assert row["where"], code
        assert sorted({p[1] for p in ev.select(row["where"])}) == sorted(row["nodes"]), code


def test_problems_route_lists_them_and_nothing_is_written(planted) -> None:
    info, _ = planted
    root = Path(info["root"])
    before = {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(root.rglob("*")) if p.is_file()}
    project = Projects.from_roots([info["root"]], live=True).get("proj")
    rows = problems_of(project, project.view(), None)
    assert len(rows) >= 12
    after = {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(root.rglob("*")) if p.is_file()}
    assert before == after
