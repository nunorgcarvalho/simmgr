from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from simmgr import registry as reg
from simmgr.cli import main
from simmgr.housekeeping import HousekeepingError, apply_gc, diff_sheet, find_baseline, plan_gc, sheet_lineages
from simmgr.init_project import init_project
from simmgr.noderun import run_node
from simmgr.results import export_results, read_records, result_rows
from simmgr.selection import SelectionError, parse_expression, select, select_nodes
from simmgr.sheet import expand_sheet
from simmgr.sheet_store import register_expansion
from simmgr.tool import ToolHandle

import fake_tool


class RecTool(fake_tool.FakeTool):
    """The fake tool whose estimate nodes write measurement records."""

    def kinds(self):
        kinds = super().kinds()
        kinds["cohort"] = {**kinds["cohort"], "replicate_path": "cohorts[name=a].key"}
        return kinds

    def complete(self, study):
        out = super().complete(study)
        out["cohorts"] = [{"key": 0, **c} for c in out["cohorts"]]
        return out

    def run(self, kind, spec, inputs, out, ctx):
        super().run(kind, spec, inputs, out, ctx)
        if kind == "estimate":
            line = {"schema": "psgs.measurement/1", "id": spec["estimator"], "value": 0.5, "se": 0.01}
            (Path(out) / "records.jsonl").write_text(json.dumps(line) + "\n" + json.dumps({**line, "id": "second"}) + "\n")


tool = RecTool()


def sheet(**extra) -> dict:
    return {"schema": "simmgr.sheet/1", "tool": "test_results:tool", "base": {"population": {"n": 50}, "cohorts": [{"name": "a"}], "estimators": ["mean"]}, **extra}


NESTED = sheet(
    sets=[
        {
            "name": "n_axis",
            "axes": [{"product": {"population.n": [100, 200]}}],
            "replicates": {"population": 2},
            "sets": [{"name": "big_cohort", "override": {"cohorts[name=a].size": 50}, "replicates": {"cohort": 2}}],
        }
    ]
)


class Project:
    def __init__(self, root: Path):
        init_project(root)
        self.root = root
        self.cfg = str(root / "project_config.yaml")
        self.nodes = root / "nodes"
        self.sheets = root / "sheets"
        self.db = root / "registry" / "simmgr.sqlite"
        reg.initialize(self.db)

    def conn(self):
        return reg.connect(self.db)

    def register(self, sh: dict, source: str | None = None, profile=None):
        exp = expand_sheet(sh, ToolHandle(RecTool()), profile=profile)
        with self.conn() as conn:
            register_expansion(conn, self.nodes, self.sheets, sh, exp, source_path=source)
        return exp

    def build(self, expansion):
        handle = ToolHandle(RecTool())
        for node in expansion.nodes:
            assert run_node(self.nodes, node.id, handle).ok

    def set_status(self, node_id: str, status: str):
        with self.conn() as conn:
            conn.execute(
                "INSERT INTO attempts(attempt_id, node_id, attempt, status, created_at, updated_at) VALUES (?, ?, 1, ?, 'now', 'now')",
                (f"a-{node_id}", node_id, status),
            )
            reg.refresh_statuses(conn, [node_id])
            conn.commit()


@pytest.fixture()
def proj(tmp_path: Path) -> Project:
    return Project(tmp_path / "proj")


@pytest.fixture()
def built(proj: Project):
    exp = proj.register(NESTED)
    proj.build(exp)
    return proj, exp


# --- selection ---------------------------------------------------------------------------


def test_set_selection_includes_nested_sets(built) -> None:
    proj, exp = built
    with proj.conn() as conn:
        outer = select(conn, "set=n_axis")
        inner = select(conn, "set=n_axis/big_cohort")
        none = select(conn, "set=n_ax")  # not a path prefix of a segment
    studies = {s.study_id: s.collection_path for s in exp.studies}
    assert set(outer.study_ids()) == set(studies)
    assert set(inner.study_ids()) == {i for i, c in studies.items() if c == "n_axis/big_cohort"}
    assert none.pairs == frozenset()


def test_kind_status_and_groups(built) -> None:
    proj, exp = built
    est = [n.id for n in exp.nodes if n.kind == "estimate"]
    proj.set_status(est[0], "failed_oom")
    proj.set_status(est[1], "succeeded")
    with proj.conn() as conn:
        assert select_nodes(conn, "kind=estimate and status=failed_oom") == [est[0]]
        assert select_nodes(conn, "status=failed") == [est[0]]
        assert select_nodes(conn, "kind=estimate and status=succeeded") == [est[1]]
        # estimates below a failed population-less node are not blocked here; the failed estimate is a leaf
        assert len(select_nodes(conn, "kind=estimate and not status=succeeded")) == len(est) - 1
        with pytest.raises(SelectionError):
            select(conn, "status=nonsense")


def test_axis_replicate_and_params_terms(built) -> None:
    proj, exp = built
    with proj.conn() as conn:
        big = select(conn, "axis.population.n >= 200 and kind=estimate", proj.nodes)
        studies = {s.study_id: s for s in exp.studies}
        assert big.study_ids() and all(studies[s].axis_values["population.n"] == 200 for s in big.study_ids())
        assert {s for s in select(conn, "replicate.cohort=1").study_ids()} == {
            i for i, s in studies.items() if s.replicates.get("cohort") == 1
        }
        # params look inside the node's complete spec
        sel = select_nodes(conn, "kind=population and params.n=100", proj.nodes)
        assert sel and all(n.spec["n"] == 100 for n in exp.nodes if n.id in sel)
        assert select_nodes(conn, "kind=cohort and params.size>=50", proj.nodes)
        assert select_nodes(conn, "kind=population and params.nonexistent=1", proj.nodes) == []
        with pytest.raises(SelectionError):
            select(conn, "params.n=1")  # needs the nodes directory


def test_closure_terms_boolean_algebra_and_quoting(built) -> None:
    proj, exp = built
    pop = next(n.id for n in exp.nodes if n.kind == "population")
    with proj.conn() as conn:
        below = set(select_nodes(conn, f"descendants-of={pop[:10]}"))
        assert below and pop not in below
        est = next(n for n in sorted(below) if conn.execute("SELECT kind FROM nodes WHERE id=?", (n,)).fetchone()[0] == "estimate")
        up = set(select_nodes(conn, f"ancestors-of={est}"))
        assert len(up) == 2 and pop in up
        either = select_nodes(conn, "(kind=population or kind=cohort) and not kind=population")
        assert set(either) == {n.id for n in exp.nodes if n.kind == "cohort"}
        assert select_nodes(conn, 'kind="estimate"') == select_nodes(conn, "kind = estimate")
        everything = select_nodes(conn)
        assert len(everything) == len(exp.nodes)
        by_name = select_nodes(conn, "sheet=" + exp.sheet_id[:6])
        assert by_name == everything


def test_parser_errors() -> None:
    for bad in ("", "kind", "kind=", "(kind=a", "kind=a and", "kind=a b", "kind=a)"):
        with pytest.raises(SelectionError):
            parse_expression(bad)


def test_ordering_on_text_does_not_match(built) -> None:
    proj, _ = built
    with proj.conn() as conn:
        with pytest.raises(SelectionError):
            select(conn, "kind>estimate")
        assert select(conn, "axis.population.n < 150").pairs  # numbers do compare
        assert select(conn, "axis.population.n != 100 and axis.population.n != 200").pairs == frozenset()


# --- export-results ------------------------------------------------------------------------


def test_export_rows_carry_collection_axes_replicates_and_node_ids(built, tmp_path: Path) -> None:
    proj, exp = built
    out = tmp_path / "results.jsonl"
    with proj.conn() as conn:
        counts = export_results(conn, proj.nodes, out)
    lines = [json.loads(line) for line in out.read_text().splitlines()]
    est_pairs = sum(1 for s in exp.studies)  # one estimate node per study
    assert counts["rows"] == len(lines) == 2 * est_pairs and counts["studies"] == len(exp.studies)
    assert counts["nodes_without_records"] > 0 and counts["nodes_without_artifact"] == 0
    studies = {s.study_id: s for s in exp.studies}
    for row in lines:
        s = studies[row["study_id"]]
        assert row["collection_path"] == s.collection_path
        assert row["axes"] == dict(s.axis_values) and row["replicates"] == dict(s.replicates)
        assert row["study_nodes"] == dict(sorted(s.nodes.items()))
        assert row["node_id"] == s.nodes[row["local_names"][0]] and row["node_kind"] == "estimate"
        assert set(row["parents"]) == {"cohort"} and row["record"]["schema"] == "psgs.measurement/1"
        assert Path(row["artifact"]).is_dir()
    assert lines == sorted(lines, key=lambda r: (r["collection_path"], r["study_id"], r["node_id"]))
    first = lines[0]
    assert set(first) >= {"sheet_id", "study_id", "collection_path", "axes", "replicates", "node_id", "study_nodes", "record"}


def test_export_filters_and_shared_nodes_give_a_row_per_study(built, tmp_path: Path) -> None:
    proj, exp = built
    with proj.conn() as conn:
        rows_, _ = result_rows(conn, proj.nodes, "set=n_axis/big_cohort")
        assert {r["collection_path"] for r in rows_} == {"n_axis/big_cohort"}
        rows_, _ = result_rows(conn, proj.nodes, "axis.population.n=100 and kind=estimate")
        assert rows_ and {r["axes"]["population.n"] for r in rows_} == {100}
        # a shared node yields one row per study using it: populations hold no records, so use a cohort tool kind
        rows_, stats = result_rows(conn, proj.nodes, "kind=population")
        assert rows_ == [] and stats["nodes_without_records"] == stats["nodes_selected"]
        rows_, _ = result_rows(conn, proj.nodes, None, sheet="nonexistent")
        assert rows_ == []


def test_export_skips_nodes_without_complete_artifacts(proj: Project, tmp_path: Path) -> None:
    exp = proj.register(NESTED)
    proj.build(exp)
    victim = next(n.id for n in exp.nodes if n.kind == "estimate")
    (proj.nodes / victim / "artifact" / "artifact.json").unlink()
    with proj.conn() as conn:
        rows_, stats = result_rows(conn, proj.nodes)
    assert stats["nodes_without_artifact"] == 1
    assert read_records(proj.nodes, victim) is None
    assert all(r["node_id"] != victim for r in rows_)


# --- diff-sheet ------------------------------------------------------------------------------


def edited(n_values) -> dict:
    return sheet(sets=[{"name": "n_axis", "axes": [{"product": {"population.n": n_values}}], "replicates": {"population": 2}}])


def test_diff_sheet_adds_keeps_and_orphans(proj: Project) -> None:
    old = proj.register(edited([100, 200]), source="s.yaml")
    new = expand_sheet(edited([100, 300]), ToolHandle(RecTool()))
    with proj.conn() as conn:
        baseline = find_baseline(conn, "s.yaml", None)
        assert baseline == old.sheet_id
        d = diff_sheet(conn, proj.nodes, new, baseline)
    # n=100 studies and nodes are kept; n=200 is orphaned; n=300 is added
    assert len(d["studies"]["kept"]) == 2 and len(d["studies"]["added"]) == 2 and len(d["studies"]["dropped"]) == 2
    old_ids = {n.id: n for n in old.nodes}
    new_ids = {n.id: n for n in new.nodes}
    assert set(d["nodes"]["kept"]) == set(old_ids) & set(new_ids)
    assert set(d["nodes"]["added"]) == set(new_ids) - set(old_ids)
    assert set(d["nodes"]["orphaned"]) == set(old_ids) - set(new_ids)
    assert d["nodes"]["orphaned_by_kind"] == {"cohort": 2, "estimate": 2, "population": 2}
    assert d["nodes"]["orphaned_with_artifact"] == 0


def test_diff_sheet_does_not_orphan_nodes_another_sheet_uses(proj: Project) -> None:
    other = proj.register(edited([200]), source="other.yaml")
    old = proj.register(edited([100, 200]), source="s.yaml")
    new = expand_sheet(edited([100]), ToolHandle(RecTool()))
    with proj.conn() as conn:
        d = diff_sheet(conn, proj.nodes, new, old.sheet_id)
    assert set(d["nodes"]["orphaned"]).isdisjoint({n.id for n in other.nodes})
    assert d["nodes"]["orphaned"] == []
    with proj.conn() as conn:
        assert find_baseline(conn, "nothing.yaml", None) is None
        with pytest.raises(HousekeepingError):
            find_baseline(conn, None, "zzzz")


# --- gc ------------------------------------------------------------------------------------------


def test_gc_default_is_a_dry_run_and_removes_only_orphans(proj: Project, capsys) -> None:
    old = proj.register(edited([100, 200]), source="s.yaml")
    proj.build(old)
    new = proj.register(edited([100]), source="s.yaml")
    with proj.conn() as conn:
        current, superseded = sheet_lineages(conn)
        assert current == [new.sheet_id] and superseded == [old.sheet_id]
        plan = plan_gc(conn, proj.nodes)
    orphan_ids = {o["node_id"] for o in plan.orphans}
    kept_ids = {n.id for n in new.nodes}
    assert orphan_ids == {n.id for n in old.nodes} - kept_ids and len(orphan_ids) == 6
    assert sum(o["complete"] for o in plan.orphans) == 6

    before = sorted(p.name for p in proj.nodes.iterdir())
    assert main(["gc", "--project-config", proj.cfg]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["dry_run"] is True and report["orphan_nodes"] == 6
    assert sorted(p.name for p in proj.nodes.iterdir()) == before
    with proj.conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == len({n.id for n in old.nodes} | kept_ids)

    assert main(["gc", "--project-config", proj.cfg, "--delete"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["dry_run"] is False and report["node_dirs_removed"] == 6 and report["sheets_removed"] == 1
    after = {p.name for p in proj.nodes.iterdir()}
    assert after == kept_ids and not (proj.sheets / old.sheet_id).exists() and (proj.sheets / new.sheet_id).is_dir()
    with proj.conn() as conn:
        assert {r[0] for r in conn.execute("SELECT id FROM nodes")} == kept_ids
        assert conn.execute("SELECT COUNT(*) FROM sheets").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert select_nodes(conn) == sorted(kept_ids)


def test_gc_protects_active_and_claimed_nodes_and_their_ancestors(proj: Project) -> None:
    old = proj.register(edited([100, 200]), source="s.yaml")
    proj.register(edited([100]), source="s.yaml")
    est200 = next(n for n in old.nodes if n.kind == "estimate" and n.spec["estimator"] == "mean" and n.id not in
                  {m.id for m in expand_sheet(edited([100]), ToolHandle(RecTool())).nodes})
    proj.set_status(est200.id, "running")
    with proj.conn() as conn:
        plan = plan_gc(conn, proj.nodes)
        protected = {p["node_id"] for p in plan.protected}
        assert protected == {est200.id}
        orphans = {o["node_id"] for o in plan.orphans}
        assert est200.id not in orphans
        assert set(reg.ancestors(conn, est200.id)).isdisjoint(orphans)  # its parents stay too
        assert len(orphans) == 3  # the other population, cohort and estimate...
    # a claim directory protects a node as well
    other = next(i for i in orphans if True)
    (proj.nodes / other / "claim").mkdir()
    with proj.conn() as conn:
        assert other not in {o["node_id"] for o in plan_gc(conn, proj.nodes).orphans}


def test_gc_keep_sheet_and_lineage_without_source(proj: Project) -> None:
    a = proj.register(edited([100]), source="s.yaml")
    b = proj.register(edited([200]), source="s.yaml")
    c = proj.register(edited([300]))  # no source: its own lineage
    with proj.conn() as conn:
        cur, sup = sheet_lineages(conn)
        assert cur == [b.sheet_id, c.sheet_id] and sup == [a.sheet_id]
        cur, sup = sheet_lineages(conn, [a.sheet_id[:8]])
        assert sup == []
        with pytest.raises(HousekeepingError):
            sheet_lineages(conn, ["nope"])
        assert plan_gc(conn, proj.nodes, [a.sheet_id]).orphans == []


def test_gc_never_leaves_the_node_and_sheet_directories(proj: Project, tmp_path: Path) -> None:
    old = proj.register(edited([100, 200]), source="s.yaml")
    proj.register(edited([100]), source="s.yaml")
    outside = tmp_path / "precious"
    outside.mkdir()
    (outside / "keep.txt").write_text("x")
    victim = next(n.id for n in old.nodes if n.kind == "population" and n.spec["n"] == 200)
    # replace the orphan's directory by a symlink to a directory outside the project
    import shutil

    shutil.rmtree(proj.nodes / victim)
    os.symlink(outside, proj.nodes / victim)
    with proj.conn() as conn:
        plan = plan_gc(conn, proj.nodes)
        with pytest.raises(HousekeepingError, match="symlink"):
            apply_gc(conn, proj.nodes, proj.sheets, plan)
    assert (outside / "keep.txt").exists()
    # unregistered directories are reported and never removed
    stray = proj.nodes / "not-a-node"
    stray.mkdir()
    with proj.conn() as conn:
        assert "not-a-node" in plan_gc(conn, proj.nodes).unregistered_dirs
    from simmgr.housekeeping import _safe_remove_dir

    for bad in ("..", "a/b", "", "."):
        with pytest.raises(HousekeepingError):
            _safe_remove_dir(proj.nodes, bad)
    assert stray.exists()


def test_cli_commands_end_to_end(built, tmp_path: Path, capsys) -> None:
    proj, exp = built
    out = tmp_path / "r.jsonl"
    assert main(["export-results", "--project-config", proj.cfg, "--where", "set=n_axis/big_cohort", "-o", str(out)]) == 0
    assert json.loads(capsys.readouterr().err)["rows"] == len(out.read_text().splitlines()) > 0
    assert main(["select", "--project-config", proj.cfg, "--where", "kind=estimate"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 1 + sum(n.kind == "estimate" for n in exp.nodes)
    assert main(["select", "--project-config", proj.cfg, "--studies", "--where", "set=n_axis/big_cohort"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 1 + 8
    assert main(["select", "--project-config", proj.cfg, "--where", "kind=a and"]) == 2
    path = tmp_path / "edit.json"
    path.write_text(json.dumps(edited([100, 200])))
    proj.register(edited([100, 200]), source=str(path))
    assert main(["diff-sheet", "--project-config", proj.cfg, "--sheet", str(path)]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["baseline_sheet"] is not None and d["studies"]["kept"] == 4 and d["studies"]["added"] == 0
    assert d["nodes"]["orphaned"] == 0 and d["nodes"]["added"] == 0
    path.write_text(json.dumps(edited([100])))
    assert main(["diff-sheet", "--project-config", proj.cfg, "--sheet", str(path), "--list"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["nodes"]["orphaned"] == [] and len(d["studies"]["dropped"]) == 2  # the nested sheet still uses those nodes


def test_failed_and_blocked_nodes_export_error_rows(proj: Project, tmp_path: Path) -> None:
    exp = proj.register(NESTED)
    proj.build(exp)
    # a population fails after the fact: its artifact is gone and its descendants cannot run
    est = [n.id for n in exp.nodes if n.kind == "estimate"]
    import shutil
    shutil.rmtree(proj.nodes / est[0] / "artifact")
    proj.set_status(est[0], "failed_oom")
    with proj.conn() as conn:
        conn.execute("UPDATE attempts SET exit_reason = 'oom killed' WHERE node_id = ?", (est[0],))
        conn.commit()
    out = tmp_path / "results.jsonl"
    with proj.conn() as conn:
        counts = export_results(conn, proj.nodes, out)
    lines = [json.loads(line) for line in out.read_text().splitlines()]
    errors = [r for r in lines if r["record"]["schema"] == "simmgr.node_error/1"]
    assert counts["error_rows"] == len(errors) >= 1
    for row in errors:
        rec = row["record"]
        assert row["node_id"] == est[0] and row["node_status"] == "failed_oom" and rec["status"] == "failed_oom"
        assert rec["reason"] == "oom killed" and rec["kind"] == "estimate" and rec["spec"]["estimator"] == "mean"
        assert row["study_id"] and row["collection_path"]
    # one error row per study that uses the failed node, and no other node is missing from the export
    with proj.conn() as conn:
        users = conn.execute("SELECT COUNT(DISTINCT study_id) FROM study_nodes WHERE node_id = ?", (est[0],)).fetchone()[0]
    assert len(errors) == users


def test_blocked_node_error_row_names_the_unmet_parent(proj: Project, tmp_path: Path) -> None:
    exp = proj.register(NESTED)
    pop = next(n.id for n in exp.nodes if n.kind == "population")
    proj.set_status(pop, "failed_simulator_error")
    with proj.conn() as conn:
        rows_, stats = result_rows(conn, proj.nodes)
    blocked = [r for r in rows_ if r["node_status"] == "blocked"]
    assert blocked and stats["error_rows"] == len(rows_)
    unmet = [r for r in blocked if pop in {v["node_id"] for v in r["record"]["parents_not_succeeded"].values()}]
    assert unmet and all(v["status"] == "failed_simulator_error" for r in unmet for v in r["record"]["parents_not_succeeded"].values()
                         if v["node_id"] == pop)
