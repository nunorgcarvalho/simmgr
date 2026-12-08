"""The standard N_eff record (``simmgr.neff/1``): re-keying only, nothing computed.

The blocks below have the shapes popstatgensim writes (``estimators._neff.gwas_columns`` and
``rdr_neff``); the values are made up.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from simmgr import registry as reg
from simmgr.cli import main
from simmgr.init_project import init_project
from simmgr.neff import GWAS_COLUMNS, NEFF_SCHEMA, attach_neff, find_block, neff_record
from simmgr.noderun import run_node
from simmgr.results import export_results, result_rows
from simmgr.sheet import expand_sheet
from simmgr.sheet_store import register_expansion
from simmgr.tool import ToolHandle

import fake_tool

GWAS_TRIO = {
    "design": "trio", "estimator": "pooled_m1", "unit": "trio", "r": 0.0, "N": 1000, "Theta": 1000.0,
    "pred": {"delta": 1000.0, "alpha": 1000.0, "beta": 1000.0},
    "median": {"neff_dir": 940.0, "neff_ntc": 990.0, "neff_pop": 1010.0, "neff_dir_pred": 1000.0, "neff_dir_tan": 470.0},
    "harmonic_mean": {"neff_dir": 930.0, "neff_ntc": 985.0, "neff_pop": 1005.0, "neff_dir_pred": 1000.0, "neff_dir_tan": 465.0},
    "n_sites": 50, "ratio": 0.94, "qc_flag": False,
    "log": "N_eff (trio units) direct 940 [pred 1,000] NTC 990 population 1,010; per proband 0.94",
}
GWAS_POP = {
    "design": "population", "estimator": "population", "unit": "trio", "r": 0.0, "N": 1000, "Theta": None, "pred": {},
    "median": {"neff_pop": 500.0}, "harmonic_mean": {"neff_pop": 500.0}, "n_sites": 50,
    "ratio": float("nan"), "qc_flag": False, "log": "N_eff (trio units) population 500; median over 50 sites",
}
RDR = {
    "unit": "trio", "model": "null", "ncomp": 3, "source": "a priori from theta_perp", "available": True,
    "N": 1000.0, "Theta": 500.0, "neff": {"v_o": 666.8, "v_p": 500.25, "c": 547.9},
    "labels": {"v_o": "o", "v_p": "p", "c": "op"}, "estimable": {"v_o": True, "v_p": True, "c": True},
    "log": "N_eff (trio units, null) v_p 500 v_o 667 c 548; N 1,000, Theta 500, per proband 0.5",
}
RDR_UNAVAILABLE = {
    "unit": "trio", "model": "null", "ncomp": 3, "source": "a priori from theta_perp", "available": False,
    "reason": "1 of 2 probands have no theta_perp", "log": "N_eff (trio units, null): not available",
}


def rec(block, where="provenance", **extra):
    base = {"schema": "psgs.measurement/1", "id": "h2_rdr:v_p", "value": 0.4, "se": 0.02, **extra}
    if where == "top":
        return {**base, "neff": block}
    return {**base, where: {**extra.get(where, {}), "neff": block}}


def test_gwas_trio_record_has_the_headline_columns_from_the_medians() -> None:
    got = neff_record(rec(GWAS_TRIO))
    assert got["schema"] == NEFF_SCHEMA == "simmgr.neff/1" and got["kind"] == "gwas" and got["record_id"] == "h2_rdr:v_p"
    assert (got["neff_dir"], got["neff_ntc"], got["neff_pop"]) == (940.0, 990.0, 1010.0)
    assert got["neff_dir_pred"] == 1000.0 and got["neff_dir_tan"] == 470.0
    assert got["harmonic_mean"]["neff_dir"] == 930.0 and set(got["harmonic_mean"]) == set(GWAS_COLUMNS)
    assert (got["unit"], got["estimator"], got["design"], got["r"], got["N"], got["Theta"]) == ("trio", "pooled_m1", "trio", 0.0, 1000, 1000.0)
    assert got["ratio"] == 0.94 and got["qc_flag"] is False and got["n_sites"] == 50
    assert got["pred"] == GWAS_TRIO["pred"] and got["log"] == GWAS_TRIO["log"]
    assert got["available"] is True and got["reason"] is None
    # RDR-only keys are present and empty, so every record has the same columns per kind
    assert got["neff_v_p"] is None and got["model"] is None and got["qc_flag"] is False


def test_population_gwas_has_only_neff_pop_and_non_finite_numbers_become_null() -> None:
    got = neff_record(rec(GWAS_POP))
    assert got["neff_pop"] == 500.0 and got["neff_dir"] is None and got["neff_ntc"] is None
    assert got["ratio"] is None and got["Theta"] is None and got["pred"] == {}
    json.dumps(got, allow_nan=False)  # strict JSON


def test_qc_flag_is_passed_through_not_recomputed() -> None:
    flagged = {**GWAS_TRIO, "ratio": 1.0, "qc_flag": True}   # inconsistent on purpose: simmgr must not decide
    assert neff_record(rec(flagged))["qc_flag"] is True


def test_rdr_record_names_the_components_and_the_estimator_of_the_row() -> None:
    got = neff_record(rec(RDR, provenance={"estimator": "rdr_reml"}))
    assert got["kind"] == "rdr" and got["estimator"] == "rdr_reml" and got["design"] is None and got["r"] is None
    assert (got["neff_v_p"], got["neff_v_o"], got["neff_c"]) == (500.25, 666.8, 547.9)
    assert got["model"] == "null" and got["ncomp"] == 3 and got["source"] == "a priori from theta_perp"
    assert got["estimable"] == RDR["estimable"] and got["labels"] == RDR["labels"]
    assert (got["N"], got["Theta"], got["available"]) == (1000.0, 500.0, True)
    assert got["neff_dir"] is None


def test_rdr_fitted_components_may_be_dicts_and_two_components_have_no_c() -> None:
    block = {**RDR, "ncomp": 2, "source": "falconer.rdr.fit", "neff": {"v_o": {"neff": 600.0, "var": 1e-4}, "v_p": {"neff": 450.0}}}
    got = neff_record(rec(block))
    assert (got["neff_v_o"], got["neff_v_p"], got["neff_c"]) == (600.0, 450.0, None) and got["source"] == "falconer.rdr.fit"


def test_unavailable_rdr_keeps_the_reason() -> None:
    got = neff_record(rec(RDR_UNAVAILABLE))
    assert got["available"] is False and got["reason"] == "1 of 2 probands have no theta_perp"
    assert got["neff_v_p"] is None and got["log"].startswith("N_eff")


@pytest.mark.parametrize("where", ["top", "provenance", "diagnostics"])
def test_the_block_is_found_in_the_three_places(where) -> None:
    r = rec(GWAS_TRIO, where=where)
    assert find_block(r) == GWAS_TRIO and neff_record(r)["neff_dir"] == 940.0


def test_records_without_a_recognizable_block_give_none() -> None:
    assert neff_record({"schema": "psgs.measurement/1", "id": "x", "value": 1.0}) is None
    assert neff_record({"id": "x", "provenance": {"tool": "t"}}) is None
    assert neff_record(rec({"something": "else"})) is None
    assert neff_record(rec("not a mapping")) is None
    assert neff_record({"id": "x", "provenance": "text"}) is None
    assert neff_record({"id": 7, "neff": GWAS_TRIO})["record_id"] is None


def test_attach_adds_a_key_and_leaves_the_record_untouched() -> None:
    row = {"schema": "simmgr.result/1", "record": rec(RDR)}
    before = copy.deepcopy(row["record"])
    assert attach_neff(row) is True and row["neff"]["kind"] == "rdr" and row["record"] == before
    plain = {"record": {"id": "y"}}
    assert attach_neff(plain) is False and "neff" not in plain
    assert attach_neff({"record": {"schema": "simmgr.node_error/1"}}) is False


def test_input_block_is_not_mutated() -> None:
    block = copy.deepcopy(GWAS_POP)
    neff_record(rec(block))
    assert block["ratio"] != block["ratio"] and block["median"] == GWAS_POP["median"]  # NaN stays NaN in the source


# --- through export-results --------------------------------------------------------------------


class NeffTool(fake_tool.FakeTool):
    """The fake tool whose estimate nodes write one record with an N_eff block and one without."""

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
            lines = [
                {"schema": "psgs.measurement/1", "id": "h2", "value": 0.5, "se": 0.01},
                {"schema": "psgs.measurement/1", "id": "h2_rdr:v_p", "value": 0.4, "se": 0.02,
                 "provenance": {"estimator": "rdr_he", "neff": RDR}},
            ]
            (Path(out) / "records.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))


tool = NeffTool()
SHEET = {"schema": "simmgr.sheet/1", "tool": "test_neff:tool",
         "base": {"population": {"n": 50}, "cohorts": [{"name": "a"}], "estimators": ["mean"]}}


@pytest.fixture()
def built(tmp_path: Path):
    root = tmp_path / "proj"
    init_project(root)
    db = root / "registry" / "simmgr.sqlite"
    reg.initialize(db)
    exp = expand_sheet(SHEET, ToolHandle(NeffTool()))
    with reg.connect(db) as conn:
        register_expansion(conn, root / "nodes", root / "sheets", SHEET, exp)
    for node in exp.nodes:
        assert run_node(root / "nodes", node.id, ToolHandle(NeffTool())).ok
    return root, db


def test_export_rows_carry_neff_only_where_the_record_does(built, tmp_path: Path) -> None:
    root, db = built
    out = tmp_path / "all.jsonl"
    with reg.connect(db) as conn:
        counts = export_results(conn, root / "nodes", out)
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert counts["rows"] == len(rows) == 2 and counts["neff_rows"] == 1
    with_neff = [r for r in rows if "neff" in r]
    assert len(with_neff) == 1 and with_neff[0]["record"]["id"] == "h2_rdr:v_p"
    n = with_neff[0]["neff"]
    assert n["schema"] == "simmgr.neff/1" and n["kind"] == "rdr" and n["estimator"] == "rdr_he" and n["neff_v_p"] == 500.25
    assert with_neff[0]["record"]["provenance"]["neff"] == RDR      # the record is untouched
    assert all("neff" not in r for r in rows if r["record"]["id"] == "h2")


def test_neff_only_writes_just_those_rows(built, tmp_path: Path) -> None:
    root, db = built
    out = tmp_path / "neff.jsonl"
    with reg.connect(db) as conn:
        counts = export_results(conn, root / "nodes", out, neff_only=True)
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert counts["rows"] == 1 and len(rows) == 1 and rows[0]["neff"]["kind"] == "rdr"
    with reg.connect(db) as conn:
        everything, stats = result_rows(conn, root / "nodes")
    assert len(everything) == 2 and stats["neff_rows"] == 1


def test_cli_neff_only_flag(built, tmp_path: Path, capsys) -> None:
    root, _ = built
    out = tmp_path / "cli.jsonl"
    assert main(["export-results", "--project-config", str(root / "project_config.yaml"), "--neff-only", "-o", str(out)]) == 0
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["neff"]["neff_v_p"] == 500.25
    assert json.loads(capsys.readouterr().err)["neff_rows"] == 1
