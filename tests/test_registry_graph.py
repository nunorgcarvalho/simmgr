from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from simmgr import registry as reg
from simmgr.graph import plan_study
from simmgr.identity import make_node
from simmgr.nodestore import read_node, read_spec, spec_path, store_nodes
from simmgr.tool import ToolHandle

import fake_tool

STUDY = {"population": {"n": 50}, "cohorts": [{"name": "a"}, {"name": "b"}], "estimators": ["mean", "var"]}


@pytest.fixture()
def project(tmp_path: Path):
    db = tmp_path / "registry" / "simmgr.sqlite"
    reg.initialize(db)
    return db, tmp_path / "nodes"


def test_initialize_creates_the_schema_three_tables(project) -> None:
    db, _ = project
    with reg.connect(db) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
    assert {"nodes", "edges", "sheets", "studies", "study_nodes", "attempts", "plans", "registry_metadata"} <= tables
    assert not {"runs", "param_sets", "manifest_files", "manifest_runs"} & tables


def test_a_fake_tools_graph_is_stored_and_read_back(project) -> None:
    db, nodes_dir = project
    plan = plan_study(ToolHandle(fake_tool.tool), STUDY)
    with reg.connect(db) as conn:
        new = store_nodes(conn, nodes_dir, "faketool", plan.nodes)
        assert sorted(new) == sorted(n.id for n in plan.nodes)
        stored = {r["id"]: r for r in reg.list_nodes(conn)}
        for node in plan.nodes:
            record = reg.get_node_row(conn, node.id)
            assert (record["kind"], record["schema"], record["behavior"], record["tool"], record["digest"]) == (
                node.kind, node.schema, node.behavior, "faketool", node.digest)
            assert record["inputs"] == dict(node.inputs)
            # the spec file reproduces the node and its identity
            assert read_node(nodes_dir, node.id) == node
            assert read_spec(nodes_dir, node.id) == dict(node.spec)
        assert len(stored) == len(plan.nodes)
        pop = plan.by_local["pop"]
        assert set(reg.children(conn, pop)) == {plan.by_local["cohort:a"], plan.by_local["cohort:b"]}
        est = plan.by_local["estimate:a:mean"]
        assert reg.ancestors(conn, est) == [plan.by_local["cohort:a"], pop]
        assert len(reg.descendants(conn, pop)) == len(plan.nodes) - 1
        assert reg.descendants(conn, est) == []


def test_storing_the_same_graph_twice_adds_nothing_and_a_wider_study_adds_only_the_difference(project) -> None:
    db, nodes_dir = project
    tool = ToolHandle(fake_tool.tool)
    first = plan_study(tool, STUDY)
    wider = plan_study(tool, {**STUDY, "estimators": ["mean", "var", "median"]})
    with reg.connect(db) as conn:
        store_nodes(conn, nodes_dir, "faketool", first.nodes)
        assert store_nodes(conn, nodes_dir, "faketool", first.nodes) == []
        added = store_nodes(conn, nodes_dir, "faketool", wider.nodes)
        assert len(added) == 2
        assert conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == len(wider.nodes)


def test_identity_conflicts_are_refused(project) -> None:
    db, nodes_dir = project
    node = make_node("population", "faketool.population/1", 1, {"n": 1})
    with reg.connect(db) as conn:
        store_nodes(conn, nodes_dir, "faketool", [node])
        with pytest.raises(reg.IdentityConflict):
            store_nodes(conn, nodes_dir, "another_tool", [node])
        conn.execute("UPDATE nodes SET digest = ? WHERE id = ?", ("0" * 64, node.id))
        conn.commit()
        with pytest.raises(reg.IdentityConflict):
            store_nodes(conn, nodes_dir, "faketool", [node])


def test_a_child_cannot_precede_its_parent(project) -> None:
    db, nodes_dir = project
    plan = plan_study(ToolHandle(fake_tool.tool), STUDY)
    with reg.connect(db) as conn:
        with pytest.raises(KeyError, match="unregistered parent"):
            store_nodes(conn, nodes_dir, "faketool", list(reversed(plan.nodes)))
        assert conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == 0  # rolled back


def test_a_tampered_spec_file_is_detected(project) -> None:
    _, nodes_dir = project
    node = make_node("population", "faketool.population/1", 1, {"n": 1})
    from simmgr.nodestore import write_node

    write_node(nodes_dir, node)
    path = spec_path(nodes_dir, node.id)
    path.write_text(path.read_text().replace('"n": 1', '"n": 2'))
    with pytest.raises(ValueError, match="does not match"):
        read_node(nodes_dir, node.id)
    with pytest.raises(FileNotFoundError):
        read_node(nodes_dir, "f" * 16)


def test_readiness_blocking_and_success_propagate_down_the_graph(project) -> None:
    db, nodes_dir = project
    plan = plan_study(ToolHandle(fake_tool.tool), {**STUDY, "cohorts": [{"name": "a"}], "estimators": ["mean"]})
    pop, cohort, est = (plan.by_local[k] for k in ("pop", "cohort:a", "estimate:a:mean"))

    def status(conn, node_id):
        return reg.get_node_row(conn, node_id)["status"]

    def attempt(conn, node_id, number, state):
        conn.execute(
            "INSERT INTO attempts(attempt_id, node_id, attempt, status, created_at, updated_at) VALUES (?, ?, ?, ?, 'now', 'now')",
            (f"{node_id}_a{number}", node_id, number, state),
        )
        reg.refresh_statuses(conn, [node_id])

    with reg.connect(db) as conn:
        store_nodes(conn, nodes_dir, "faketool", plan.nodes)
        assert [status(conn, n) for n in (pop, cohort, est)] == ["ready", "waiting", "waiting"]
        attempt(conn, pop, 1, "submitted")
        assert [status(conn, n) for n in (pop, cohort, est)] == ["submitted", "waiting", "waiting"]
        attempt(conn, pop, 2, "failed_oom")
        assert [status(conn, n) for n in (pop, cohort, est)] == ["failed_oom", "blocked", "blocked"]
        attempt(conn, pop, 3, "succeeded")
        assert [status(conn, n) for n in (pop, cohort, est)] == ["succeeded", "ready", "waiting"]
        attempt(conn, cohort, 1, "succeeded")
        assert [status(conn, n) for n in (pop, cohort, est)] == ["succeeded", "succeeded", "ready"]
        row = reg.get_node_row(conn, pop)
        assert row["attempt_count"] == 3 and row["best_attempt_id"] == f"{pop}_a3"


def test_a_failed_parent_blocks_only_its_own_descendants(project) -> None:
    db, nodes_dir = project
    tool = ToolHandle(fake_tool.tool)
    one = plan_study(tool, {"population": {"n": 1}})
    two = plan_study(tool, {"population": {"n": 2}})
    with reg.connect(db) as conn:
        store_nodes(conn, nodes_dir, "faketool", one.nodes + two.nodes)
        conn.execute(
            "INSERT INTO attempts(attempt_id, node_id, attempt, status, created_at, updated_at) VALUES ('x', ?, 1, 'failed_timeout', 'n', 'n')",
            (one.by_local["pop"],),
        )
        reg.refresh_statuses(conn, [one.by_local["pop"]])
        status = {r["id"]: r["status"] for r in reg.list_nodes(conn)}
    assert {status[i] for i in (n.id for n in one.nodes if n.kind != "population")} == {"blocked"}
    assert {status[i] for i in (n.id for n in two.nodes if n.kind != "population")} == {"waiting"}
    assert status[two.by_local["pop"]] == "ready"


def test_sheets_studies_and_their_nodes(project) -> None:
    db, nodes_dir = project
    tool = ToolHandle(fake_tool.tool)
    plan_a, plan_b = plan_study(tool, STUDY), plan_study(tool, {**STUDY, "estimators": ["mean"]})
    with reg.connect(db) as conn:
        store_nodes(conn, nodes_dir, "faketool", plan_a.nodes)
        with reg.transaction(conn):
            assert reg.add_sheet(conn, "sheet1", "faketool", {"schema": "simmgr.sheet/1", "base": STUDY}, name="demo")
            assert not reg.add_sheet(conn, "sheet1", "faketool", {"schema": "simmgr.sheet/1", "base": STUDY})
            for study_id, collection, plan in (("s1", "am/small", plan_a), ("s2", "am/large", plan_b)):
                assert reg.add_study(conn, study_id, "sheet1", collection, {"n": 5}, {"population": 1},
                                     plan.spec_digest, plan.by_local)
        study = reg.get_study(conn, "s1")
        assert (study["collection_path"], study["axis_values"], study["replicates"]) == ("am/small", {"n": 5}, {"population": 1})
        assert study["nodes"] == dict(plan_a.by_local)
        shared = set(reg.study_node_ids(conn, "s1").values()) & set(reg.study_node_ids(conn, "s2").values())
        assert plan_a.by_local["pop"] in shared
        with pytest.raises(sqlite3.IntegrityError):  # a study cannot use an unregistered node
            reg.add_study(conn, "s3", "sheet1", "x", {}, {}, "d", {"ghost": "e" * 16})
