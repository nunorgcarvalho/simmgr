"""The data layer: tree counts equal direct SQL counts, and the filter box picks what ``simmgr select`` picks."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
from collections import defaultdict
from pathlib import Path

import pytest

from simmgr import sidecars as sc
from simmgr.dash import tree
from simmgr.dash.projects import Project, Projects
from simmgr.dash.where import Evaluator
from simmgr.registry import connect_readonly
from simmgr.selection import select

import synthetic

PILOT = Path("/n/scratch/users/n/nur479/psgw_pilot/project")
PILOT_PROJECTS_FILE = Path("/n/scratch/users/n/nur479/dash_sidecars/dashboard.yaml")

GROUP_SQL = """CASE WHEN status = 'succeeded' THEN 'done' WHEN status = 'running' THEN 'running'
  WHEN status IN ('submitted', 'submitting') THEN 'queued' WHEN status IN ('ready', 'waiting', 'claimed_elsewhere') THEN 'pending'
  WHEN status IN ('blocked', 'blocked_by_parent') THEN 'blocked' ELSE 'failed' END"""

PAIRS_SQL = """
WITH pairs AS (
  SELECT COALESCE(h.name, h.sheet_id) AS sheet, s.collection_path AS set_path, s.study_id AS study, n.kind AS kind,
         n.id AS node, n.status AS status
  FROM study_nodes sn JOIN studies s ON s.study_id = sn.study_id JOIN sheets h ON h.sheet_id = s.sheet_id
  JOIN nodes n ON n.id = sn.node_id
  UNION
  SELECT NULL, NULL, NULL, n.kind, n.id, n.status FROM nodes n WHERE n.id NOT IN (SELECT node_id FROM study_nodes)
)"""


def sql_counts_design(conn: sqlite3.Connection) -> dict[tuple, dict[str, int]]:
    """{(sheet, set, study, kind) prefix: {group: distinct nodes}} for every prefix length 0..4, by SQL."""
    out: dict[tuple, dict[str, int]] = {}
    cols = ["sheet", "set_path", "study", "kind"]
    for depth in range(0, 5):
        keys = ", ".join(cols[:depth])
        select_keys = (keys + ", ") if keys else ""
        group_by = f"GROUP BY {keys}, grp" if keys else "GROUP BY grp"
        sql = f"{PAIRS_SQL} SELECT {select_keys}{GROUP_SQL} AS grp, COUNT(DISTINCT node) FROM pairs {group_by}"
        for row in conn.execute(sql):
            out.setdefault(tuple(row[:depth]), {})[row[depth]] = row[depth + 1]
    return out


def sql_counts_kind(conn: sqlite3.Connection) -> dict[tuple, dict[str, int]]:
    out: dict[tuple, dict[str, int]] = {}
    for depth, keys in ((0, ""), (1, "kind"), (2, "kind, status")):
        select_keys = (keys + ", ") if keys else ""
        group_by = f"GROUP BY {keys}, grp" if keys else "GROUP BY grp"
        for row in conn.execute(f"SELECT {select_keys}{GROUP_SQL} AS grp, COUNT(*) FROM nodes {group_by}"):
            out.setdefault(tuple(row[:depth]), {})[row[depth]] = row[depth + 1]
    return out


def sql_counts_submission(conn: sqlite3.Connection, plans_dir: Path) -> dict[tuple, dict[str, int]]:
    """Attempts by (plan, wave, array, group); the wave of an array comes from plan.json, joined in SQL."""
    conn.execute("ATTACH DATABASE ':memory:' AS aux")
    conn.execute("CREATE TABLE aux.waves(plan_id TEXT, array_id TEXT, wave INTEGER)")
    for plan_json in sorted(plans_dir.glob("*/plan.json")):
        data = json.loads(plan_json.read_text())
        conn.executemany("INSERT INTO aux.waves VALUES (?, ?, ?)",
                         [(plan_json.parent.name, a["array_id"], a["wave"]) for a in data.get("arrays", [])])
    out: dict[tuple, dict[str, int]] = {}
    cols = ["a.plan_id", "w.wave", "a.array_id", "a.group_id"]
    for depth in range(0, 5):
        keys = ", ".join(cols[:depth])
        select_keys = (keys + ", ") if keys else ""
        group_by = f"GROUP BY {keys}, grp" if keys else "GROUP BY grp"
        sql = (f"SELECT {select_keys}{GROUP_SQL.replace('status', 'a.status')} AS grp, COUNT(DISTINCT a.attempt_id) "
               f"FROM attempts a LEFT JOIN aux.waves w ON w.plan_id = a.plan_id AND w.array_id = a.array_id {group_by}")
        for row in conn.execute(sql):
            out.setdefault(tuple(row[:depth]), {})[row[depth]] = row[depth + 1]
    return out


def tree_counts(view, by: list[str], unit: str) -> dict[tuple, dict[str, int]]:
    """Every level of the tree, walked fully: {path: counts without zeros and total}."""
    out = {}
    stack = [[]]
    while stack:
        path = stack.pop()
        level = tree.level(view, by=by, unit=unit, path=path, limit=tree.MAX_LIMIT)
        out[tuple(path)] = {k: v for k, v in level["here"]["counts"].items() if k != "total" and v}
        if len(path) < len(by):
            stack += [path + [c["key"]] for c in level["children"]]
    return out


def check_presets(project: Project) -> int:
    """Assert the three built-in presets equal SQL; return the number of levels compared."""
    view = project.view()
    plain = sqlite3.connect(f"file:{project.registry_path}?mode=ro", uri=True)
    try:
        expected = {"By design": sql_counts_design(plain), "By kind": sql_counts_kind(plain),
                    "By submission": sql_counts_submission(plain, project.plans_dir)}
    finally:
        plain.close()
    compared = 0
    for preset in tree.PRESETS:
        got = tree_counts(view, preset["by"], preset["unit"])
        want = expected[preset["name"]]
        assert set(got) == set(want), (preset["name"], set(got) ^ set(want))
        for path in want:
            assert got[path] == want[path], (preset["name"], path, got[path], want[path])
        compared += len(want)
    return compared


@pytest.fixture()
def synth(tmp_path: Path):
    info = synthetic.build(tmp_path / "proj", n_pops=4, traits_per_pop=3, measures_per_trait=3, seed=7)
    project = Projects.from_roots([info["root"]], live=False).get("proj")
    return info, project


def test_presets_equal_sql_on_a_synthetic_registry(synth) -> None:
    info, project = synth
    assert check_presets(project) > 50


@pytest.mark.skipif(not PILOT.exists(), reason="the pilot project is not on this machine")
def test_presets_equal_sql_on_the_pilot() -> None:
    db = PILOT / "registry" / "simmgr.sqlite"
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    projects = (Projects.from_file(PILOT_PROJECTS_FILE, live=False) if PILOT_PROJECTS_FILE.exists()
                else Projects.from_roots([PILOT], live=False))
    assert check_presets(next(iter(projects))) > 100
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


EXPRESSIONS = [
    "kind=measure", "status=failed", "status=not_succeeded and kind=traits", "sheet=core", "set=sweep",
    "set=sweep/a", "axis.population.n>=200", "replicate.population=1", "not kind=population",
    "label.scenario=rm", "label.scenario=am and label.sweep=small", "label.role=y", "label.sweep!=large",
    "plan=plan_002", "plan=3", "wave=1", "wave>=1", "verdict=oom", "verdict!=ok", "plan!=plan_001",
    "(kind=measure or kind=traits) and status=succeeded", "params.size>100",
]


def test_filter_box_picks_what_simmgr_select_picks(synth) -> None:
    info, project = synth
    view = project.view()
    evaluator = Evaluator(view, project.nodes_dir)
    entry = sc.find_project_entry(info["root"])
    rows, problems = sc.load_labels(entry.labels)
    assert problems == []
    with contextlib.closing(connect_readonly(info["db"])) as conn:
        labels = sc.registry_labels(conn, rows)
        for expression in EXPRESSIONS + [f"descendants-of={next(iter(info['status']))}"]:
            want = select(conn, expression, project.nodes_dir, plans_dir=project.plans_dir, labels=labels).pairs
            got = {(p[0], p[1]) for p in evaluator.select(expression)}
            assert got == set(want), expression


def test_tree_shared_marks_and_multi_valued_labels(synth) -> None:
    info, project = synth
    view = project.view()
    level = tree.level(view, by=["label.role"], unit="node")
    keys = {c["key"]: c for c in level["children"]}
    assert {"x", "y", None} <= set(keys)
    # studies with role [x, y] sit under both values: their nodes are shared between the two rows
    assert keys["x"]["counts"]["total"] == keys["y"]["counts"]["total"] and keys["x"]["shared"] > 0
    assert sum(c["counts"]["total"] for c in level["children"]) > level["here"]["counts"]["total"]
    by_set = tree.level(view, by=["set.1", "set.2"], unit="node", path=["sweep"])
    assert {c["key"] for c in by_set["children"]} == {"a", "b"}


def test_tree_leaves_sort_paging_and_command(synth) -> None:
    info, project = synth
    view = project.view()
    root = tree.level(view, by=["kind"], sort="-total", config_path=info["config"])
    totals = [c["counts"]["total"] for c in root["children"]]
    assert totals == sorted(totals, reverse=True)
    leaves = tree.level(view, by=["kind"], path=["measure"], limit=5, offset=5, where="status=failed",
                        config_path=info["config"])
    assert leaves["leaves_total"] == sum(len([x for x in project.view().facts.node_studies.get(n, [])])
                                         for n, s in info["status"].items() if info["kind"][n] == "measure" and s.startswith("failed"))
    assert len(leaves["leaves"]) <= 5
    assert "--where '(status=failed) and kind=measure'" in leaves["command"]["command"]
    with pytest.raises(tree.TreeError):
        tree.level(view, by=["nonsense"])
    with pytest.raises(tree.TreeError):
        tree.level(view, by=["kind"], sort="bogus")


def test_view_does_not_write(synth, tmp_path: Path) -> None:
    info, project = synth
    before = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in Path(info["root"]).rglob("*") if p.is_file()}
    project.view()
    tree.dimensions(project.view(), tree.PRESETS)
    after = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in Path(info["root"]).rglob("*") if p.is_file()}
    assert before == after
    assert not any(name.startswith(".clock-") for _, _, names in os.walk(info["root"]) for name in names)
