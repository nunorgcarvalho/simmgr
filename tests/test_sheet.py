from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from simmgr import registry as reg
from simmgr.cli import main
from simmgr.sheet import SheetError, UnknownPathError, expand_sheet, load_sheet, parse_sheet, sheet_id
from simmgr.sheet_store import register_expansion
from simmgr.tool import ToolHandle

import fake_tool


class RepTool(fake_tool.FakeTool):
    """The fake tool, with a cohort replicate path and cohort keys filled by complete."""

    def kinds(self):
        kinds = super().kinds()
        kinds["cohort"] = {**kinds["cohort"], "replicate_path": "cohorts[name=a].key"}
        return kinds

    def complete(self, study):
        out = super().complete(study)
        out["cohorts"] = [{"key": 0, **c} for c in out["cohorts"]]
        return out


def handle() -> ToolHandle:
    return ToolHandle(RepTool())


BASE = {"population": {"n": 50}, "cohorts": [{"name": "a"}], "estimators": ["mean"]}


def sheet(**extra) -> dict:
    return {"schema": "simmgr.sheet/1", "tool": "fake_tool:tool", "base": BASE, **extra}


NESTED = sheet(
    sets=[
        {
            "name": "n_axis",
            "axes": [{"product": {"population.n": [100, 200]}}],
            "replicates": {"population": 2},
            "sets": [
                {"name": "big_cohort", "override": {"cohorts[name=a].size": 50}, "replicates": {"cohort": 2}},
            ],
        }
    ]
)


def test_two_nested_sets_expand_to_the_expected_studies_and_shared_nodes() -> None:
    exp = expand_sheet(NESTED, handle())
    summary = exp.summary()
    # n_axis: 2 n x 2 population replicates = 4 studies; big_cohort inherits the axis and the
    # population replicates and adds 2 cohort replicates: 2 x 2 x 2 = 8 studies
    assert summary["studies"] == 12
    by_set: dict[str, int] = {}
    for s in exp.studies:
        by_set[s.collection_path] = by_set.get(s.collection_path, 0) + 1
    assert by_set == {"n_axis": 4, "n_axis/big_cohort": 8}
    # 4 populations (shared by all 12 studies); 4 + 8 cohorts; 4 + 8 estimates
    assert summary["nodes_by_kind"] == {"cohort": 12, "estimate": 12, "population": 4}
    assert summary["nodes"] == 28 and summary["shared_nodes"] == 4
    first = next(s for s in exp.studies if s.collection_path == "n_axis/big_cohort")
    assert set(first.replicates) == {"population", "cohort"}
    assert set(first.axis_values) == {"population.n"}
    pops = {s.nodes["pop"] for s in exp.studies}
    assert len(pops) == 4
    # replicate indices reached the specs through the kinds' replicate paths
    assert {s.plan.complete["population"]["replicate"] for s in exp.studies} == {0, 1}
    assert {c["key"] for s in exp.studies for c in s.plan.complete["cohorts"]} == {0, 1}


class DerivedTool(fake_tool.FakeTool):
    """The fake tool, whose completion derives ``population.n_causal`` from ``population.n``."""

    def complete(self, study):
        out = super().complete(study)
        pop = out["population"]
        pop.setdefault("causal_fraction", 0.1)
        if study.get("population", {}).get("n_causal") is None:
            pop["n_causal"] = round(pop["n"] * pop["causal_fraction"])
        return out


def test_overrides_apply_to_the_base_as_written_and_derived_values_follow() -> None:
    derived = ToolHandle(DerivedTool())
    s = sheet(
        profiles={"big": {"population.n": 1000}},
        axes=[{"product": {"population.causal_fraction": [0.1, 0.5]}}],
        sets=[{"name": "bigger", "override": {"population.n": 4000}}],
    )
    # the base completes to n=50 and n_causal=5, which must not leak into the overrides
    exp = expand_sheet(s, derived, profile="big")
    got = {
        (st.plan.complete["population"]["n"], st.plan.complete["population"]["causal_fraction"]): st.plan.complete[
            "population"
        ]["n_causal"]
        for st in exp.studies
        if st.collection_path == "bigger"
    }
    assert got == {(4000, 0.1): 400, (4000, 0.5): 2000}
    root = {
        st.plan.complete["population"]["causal_fraction"]: st.plan.complete["population"]["n_causal"]
        for st in exp.studies
        if st.collection_path == ""
    }
    assert root == {0.1: 100, 0.5: 500}
    # a profile alone, and an axis alone
    only_profile = expand_sheet(sheet(profiles={"big": {"population.n": 1000}}), derived, profile="big")
    assert [st.plan.complete["population"]["n_causal"] for st in only_profile.studies] == [100]
    # the sheet's own base is not completed in place: the derived value is not written as an override
    only_axis = expand_sheet(sheet(axes=[{"zip": {"population.n": [100, 300]}}]), derived)
    assert sorted(st.plan.complete["population"]["n_causal"] for st in only_axis.studies) == [10, 30]


def test_the_child_replaces_the_parents_counts_per_kind() -> None:
    s = sheet(
        replicates={"population": 6},
        sets=[{"name": "small", "replicates": {"population": 2, "cohort": 3}}],
    )
    exp = expand_sheet(s, handle())
    # the root has child sets and declares replicates, so it yields 6 studies; the child 2 x 3
    assert [x.collection_path for x in exp.studies].count("") == 6
    assert [x.collection_path for x in exp.studies].count("small") == 6


def test_a_pure_grouping_set_does_not_yield_the_bare_base() -> None:
    s = sheet(sets=[{"name": "g", "sets": [{"name": "x", "override": {"population.n": 7}}]}])
    exp = expand_sheet(s, handle())
    assert [x.collection_path for x in exp.studies] == ["g/x"]
    s2 = sheet(sets=[{"name": "g", "own": True, "sets": [{"name": "x", "override": {"population.n": 7}}]}])
    assert sorted(x.collection_path for x in expand_sheet(s2, handle()).studies) == ["g", "g/x"]


def test_zip_and_product_axes_multiply() -> None:
    s = sheet(
        axes=[
            {"zip": {"population.n": [10, 20], "cohorts[name=a].size": [1, 2]}},
            {"product": {"population.seed": [1, 2, 3]}},
        ]
    )
    exp = expand_sheet(s, handle())
    assert len(exp.studies) == 6
    pairs = {(x.axis_values["population.n"], x.axis_values["cohorts[name=a].size"]) for x in exp.studies}
    assert pairs == {(10, 1), (20, 2)}


def test_product_axis_with_two_paths_is_the_cartesian_product() -> None:
    s = sheet(axes=[{"product": {"population.n": [1, 2], "population.seed": [5, 6, 7]}}])
    assert len(expand_sheet(s, handle()).studies) == 6


def test_unknown_paths_are_errors_everywhere_a_path_is_set() -> None:
    cases = [
        sheet(override={"population.nn": 1}),
        sheet(axes=[{"product": {"population.nn": [1, 2]}}]),
        sheet(sets=[{"name": "s", "override": {"cohorts[name=zzz].size": 1}}]),
        sheet(profiles={"p": {"population.m": 1}}, profile="p"),
        sheet(project_seed=1, project_seed_path="population.sed"),
    ]
    for s in cases:
        with pytest.raises(UnknownPathError, match="does not exist"):
            expand_sheet(s, handle())
    with pytest.raises(UnknownPathError, match="population.nn"):
        expand_sheet(cases[0], handle())


def test_a_path_that_exists_only_in_the_complete_spec_is_accepted() -> None:
    # population.replicate is not in BASE; the tool's complete() adds it
    exp = expand_sheet(sheet(override={"population.replicate": 4}), handle())
    assert exp.studies[0].plan.complete["population"]["replicate"] == 4


def test_profiles_apply_and_change_identity() -> None:
    s = sheet(profiles={"toy": {"population.n": 5}, "full": {"population.n": 500}})
    toy = expand_sheet(s, handle(), profile="toy")
    full = expand_sheet(s, handle(), profile="full")
    plain = expand_sheet(s, handle())
    assert toy.studies[0].plan.complete["population"]["n"] == 5
    assert full.studies[0].plan.complete["population"]["n"] == 500
    assert plain.studies[0].plan.complete["population"]["n"] == 50
    assert len({toy.expansion_id, full.expansion_id, plain.expansion_id}) == 3
    assert toy.profile == "toy" and plain.profile is None
    with pytest.raises(SheetError, match="unknown profile"):
        expand_sheet(s, handle(), profile="huge")
    # a default profile can be written in the sheet itself
    assert expand_sheet({**s, "profile": "toy"}, handle()).studies[0].plan.complete["population"]["n"] == 5


def test_project_seed_is_written_at_its_path() -> None:
    exp = expand_sheet(sheet(project_seed=11, project_seed_path="population.seed"), handle())
    assert exp.studies[0].plan.complete["population"]["seed"] == 11
    with pytest.raises(SheetError, match="project_seed_path"):
        expand_sheet(sheet(project_seed=11), handle())


@pytest.mark.parametrize(
    "bad, message",
    [
        (sheet(typo=1), "unknown keys"),
        (sheet(sets=[{"name": "a", "oops": 1}]), "unknown keys"),
        (sheet(sets=[{"name": "a"}, {"name": "a"}]), "two child sets"),
        (sheet(sets=[{"name": "a/b"}]), "must not contain"),
        (sheet(sets=[{"x": 1}]), "needs a non-empty string 'name'"),
        (sheet(axes=[{"product": {"population.n": []}}]), "non-empty list"),
        (sheet(axes=[{"zip": {"population.n": [1, 2], "population.seed": [1]}}]), "equal length"),
        (sheet(axes=[{"grid": {"population.n": [1]}}]), "product"),
        (sheet(replicates={"population": 0}), "positive integer"),
        (sheet(replicates={"population": True}), "positive integer"),
        (sheet(replicates={"nonesuch": 2}), "does not declare"),
        (sheet(replicates={"estimate": 2}), "no replicate_path"),
        (sheet(override={"a..b": 1}), "malformed"),
        (sheet(axes=[{"product": {"population.n": [1]}}], override={"population.n": 3}), "more than one"),
        ({**sheet(), "schema": "other/1"}, "schema"),
    ],
)
def test_malformed_sheets_are_errors(bad: dict, message: str) -> None:
    with pytest.raises(SheetError, match=message):
        expand_sheet(bad, handle())


def test_child_axis_on_a_parents_axis_path_is_an_error() -> None:
    s = sheet(
        axes=[{"product": {"population.n": [1, 2]}}],
        sets=[{"name": "c", "axes": [{"product": {"population.n": [3]}}]}],
    )
    with pytest.raises(SheetError, match="more than one"):
        expand_sheet(s, handle())


def test_duplicate_axis_values_collapse_to_one_study() -> None:
    exp = expand_sheet(sheet(axes=[{"product": {"population.n": [7, 7, 8]}}]), handle())
    assert len(exp.studies) == 2 and exp.duplicates_dropped == 1


def test_expansion_is_deterministic_and_ids_are_digests() -> None:
    a = expand_sheet(NESTED, handle())
    b = expand_sheet(json.loads(json.dumps(NESTED)), handle())
    assert a.expansion_id == b.expansion_id
    assert [s.study_id for s in a.studies] == [s.study_id for s in b.studies]
    assert all(len(s.study_id) == 16 for s in a.studies)
    assert len({s.study_id for s in a.studies}) == len(a.studies)
    assert sheet_id(NESTED) == a.sheet_id
    # key order in the sheet does not matter
    assert sheet_id(dict(reversed(list(NESTED.items())))) == sheet_id(NESTED)


def test_the_sheet_is_not_modified_by_expansion() -> None:
    before = json.dumps(NESTED, sort_keys=True)
    expand_sheet(NESTED, handle())
    assert json.dumps(NESTED, sort_keys=True) == before


def test_parse_sheet_gives_the_set_tree() -> None:
    root = parse_sheet(NESTED)
    assert root.own is False and [c.path for c in root.children] == ["n_axis"]
    assert root.children[0].children[0].path == "n_axis/big_cohort"


# --- storing ----------------------------------------------------------------------------------


@pytest.fixture()
def project(tmp_path: Path):
    db = tmp_path / "registry" / "simmgr.sqlite"
    reg.initialize(db)
    return db, tmp_path / "nodes", tmp_path / "sheets"


def test_register_expansion_stores_sheet_studies_nodes_and_files(project) -> None:
    db, nodes_dir, sheets_dir = project
    exp = expand_sheet(NESTED, handle())
    with reg.connect(db) as conn:
        out = register_expansion(conn, nodes_dir, sheets_dir, NESTED, exp)
        assert out["new_sheet"] and out["new_studies"] == 12 and out["new_nodes"] == 28
        assert conn.execute("SELECT COUNT(*) FROM studies").fetchone()[0] == 12
        assert conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == 28
        assert conn.execute("SELECT COUNT(*) FROM study_nodes").fetchone()[0] == sum(len(s.nodes) for s in exp.studies)
        study = exp.studies[0]
        got = reg.get_study(conn, study.study_id)
        assert got["collection_path"] == study.collection_path
        assert got["axis_values"] == dict(study.axis_values) and got["replicates"] == dict(study.replicates)
        assert got["spec_digest"] == study.spec_digest and got["nodes"] == dict(study.nodes)
        stored = json.loads(conn.execute("SELECT sheet_json FROM sheets").fetchone()[0])
        assert stored == NESTED
        # idempotent
        again = register_expansion(conn, nodes_dir, sheets_dir, NESTED, exp)
        assert not again["new_sheet"] and again["new_studies"] == 0 and again["new_nodes"] == 0
    lines = Path(out["expansion_file"]).read_text().splitlines()
    assert len(lines) == 12 and json.loads(lines[0])["study_id"] == exp.studies[0].study_id
    assert (sheets_dir / exp.sheet_id / "sheet.json").exists()
    assert (sheets_dir / exp.sheet_id / "specs" / f"{exp.studies[0].spec_digest[:16]}.json").exists()


def test_reexpansion_after_a_tool_change_reuses_unchanged_nodes(project) -> None:
    db, nodes_dir, sheets_dir = project

    class Changed(RepTool):
        def complete(self, study):
            out = super().complete(study)
            out["cohorts"] = [{"flag": 1, **c} for c in out["cohorts"]]  # a new default
            return out

    first = expand_sheet(NESTED, handle())
    second = expand_sheet(NESTED, ToolHandle(Changed()))
    assert first.expansion_id != second.expansion_id
    with reg.connect(db) as conn:
        register_expansion(conn, nodes_dir, sheets_dir, NESTED, first)
        out = register_expansion(conn, nodes_dir, sheets_dir, NESTED, second)
    # populations do not depend on the cohort default; cohorts and estimates are new
    assert out["new_nodes"] == 24 and out["new_studies"] == 12
    assert len(list((sheets_dir / first.sheet_id / "expansions").iterdir())) == 2


# --- loading and the command line ------------------------------------------------------------


YAML = """
schema: simmgr.sheet/1
tool: fake_tool:tool
base:
  population: {n: 50}
  cohorts: [{name: a}]
profiles:
  toy:
    population.n: 5
axes:
  - product:
      population.n: [10, 20]
      population.seed: [1, 2]
sets:
  - name: with_big_cohort
    override:
      cohorts[name=a].size: 40
"""


def test_load_sheet_from_yaml_and_json(tmp_path: Path) -> None:
    y = tmp_path / "s.yaml"
    y.write_text(YAML)
    loaded = load_sheet(y)
    assert loaded["axes"][0]["product"]["population.n"] == [10, 20]
    j = tmp_path / "s.json"
    j.write_text(json.dumps(loaded))
    assert load_sheet(j) == loaded
    bad = tmp_path / "bad.json"
    bad.write_text('{"a": NaN}')
    with pytest.raises(ValueError):
        load_sheet(bad)
    lst = tmp_path / "list.yaml"
    lst.write_text("- 1\n")
    with pytest.raises(SheetError):
        load_sheet(lst)


def test_cli_expand_sheet(tmp_path: Path, capsys) -> None:
    from simmgr.init_project import init_project
    from simmgr.yamlio import load_yaml

    root = init_project(tmp_path / "proj")
    sheet_file = tmp_path / "s.yaml"
    sheet_file.write_text(YAML)
    config = str(root / "project_config.yaml")
    assert main(["expand-sheet", "--project-config", config, "--sheet", str(sheet_file), "--dry-run", "--list"]) == 0
    out = capsys.readouterr().out
    assert '"studies": 8' in out and "with_big_cohort" in out
    with sqlite3.connect(root / "registry" / "simmgr.sqlite") as conn:
        assert conn.execute("SELECT COUNT(*) FROM studies").fetchone()[0] == 0
    assert main(["expand-sheet", "--project-config", config, "--sheet", str(sheet_file), "--profile", "toy"]) == 0
    capsys.readouterr()
    with sqlite3.connect(root / "registry" / "simmgr.sqlite") as conn:
        assert conn.execute("SELECT COUNT(*) FROM studies").fetchone()[0] == 8
        assert conn.execute("SELECT COUNT(*) FROM sheets").fetchone()[0] == 1
    assert list((root / "sheets").glob("*/expansions/*.jsonl"))
    bad = tmp_path / "bad.yaml"
    bad.write_text(YAML.replace("population.seed", "population.sed"))
    assert main(["expand-sheet", "--project-config", config, "--sheet", str(bad), "--dry-run"]) == 2
    assert "population.sed" in capsys.readouterr().out


class RedrawTool(fake_tool.FakeTool):
    """A tool whose completion refuses a state with ``draws`` but no ``redraw`` (as psgs does)."""

    def complete(self, study):
        out = super().complete(study)
        extra = study.get("population", {})
        draws, redraw = extra.get("draws"), extra.get("redraw", [])
        if draws and set(draws) - set(redraw):
            raise ValueError(f"draws {sorted(draws)} need redraw {sorted(set(draws) - set(redraw))}")
        out["population"]["draws"] = {name: (draws or {}).get(name, 0) for name in redraw}  # exists only once redrawn
        out["population"]["redraw"] = list(redraw)
        out["population"]["seed"] = extra.get("seed", 1)
        return out


@pytest.mark.parametrize("order", [("draws", "redraw"), ("redraw", "draws")])
def test_overrides_are_applied_together_whatever_their_order(order) -> None:
    values = {"draws": ("population.draws.founders", 1), "redraw": ("population.redraw", ["founders"])}
    override = dict(values[k] for k in order)
    handle = ToolHandle(RedrawTool())
    out = expand_sheet(sheet(override=override), handle)
    assert len(out.studies) == 1
    spec = out.studies[0].plan.complete
    assert spec["population"]["draws"] == {"founders": 1} and spec["population"]["redraw"] == ["founders"]
    # the order of the keys in the sheet changes nothing, not even the ids
    other = expand_sheet(sheet(override=dict(reversed(list(override.items())))), handle)
    assert other.studies[0].study_id == out.studies[0].study_id


def test_a_typo_is_still_caught_when_the_set_has_several_overrides() -> None:
    with pytest.raises(UnknownPathError):
        expand_sheet(sheet(override={"population.nn": 5, "population.n": 6}), handle())


def test_an_integer_on_the_way_is_an_error_naming_the_path() -> None:
    bad = sheet(override={"population.seed.replicate": 2})
    bad["base"] = {**BASE, "population": {"n": 50, "seed": 7}}
    with pytest.raises(SheetError, match=r"population\.seed\.replicate"):
        expand_sheet(bad, handle())
