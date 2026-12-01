"""End to end: one project, one sheet per tool, run locally (no Slurm), results exported and read back.

The two tools share nothing but the protocol: the toy random walk through ``SubprocessTool`` and
popstatgensim (``popstatgensim.integration.simmgr:tool``, skipped when it is not importable;
point ``PSGS_SRC`` at its ``src`` directory, default: the integration checkout).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from simmgr.cli import main
from simmgr.init_project import init_project

PSGS_SRC = os.environ.get("PSGS_SRC", "/n/groups/price/nuno/popstatgensim-integration/src")


def psgs_importable() -> bool:
    if Path(PSGS_SRC).is_dir() and PSGS_SRC not in sys.path:
        sys.path.insert(0, PSGS_SRC)
    try:
        import popstatgensim.integration.simmgr  # noqa: F401
    except Exception:  # noqa: BLE001 - any import problem means the test cannot run here
        return False
    return True


TOY_SHEET = {
    "schema": "simmgr.sheet/1", "name": "toy", "tool": "toy_tool:tool",
    "base": {"walk": {"steps": 30}, "statistics": ["mean", "last", "max"]},
    "sets": [{"name": "drift", "axes": [{"product": {"walk.drift": [0.0, 0.5]}}], "replicates": {"walk": 2}}],
}

PSGS_BASE = {
    "population": {
        "genome": {"kind": "uniform", "n_sites": 60, "n_chrom": 2, "morgans": 1.0},
        "founders": {"kind": "independent", "n": 40},
        "traits": {"traits": [{"name": "y", "components": [{"kind": "additive", "var": 0.5, "n_causal": 10},
                                                           {"kind": "noise", "var": 0.5}]}]},
        "seed": {"project": 3, "replicate": 0},
        "schedule": [{"generations": 2}],
    },
    "cohorts": {"all": {"generations": [-1]}},
    "measurements": [{"id": "vy", "quantity": "var(y)", "args": {"trait": "y"}, "on": {"cohort": "all"}}],
}

PSGS_SHEET = {
    "schema": "simmgr.sheet/1", "name": "psgs", "tool": "popstatgensim.integration.simmgr:tool",
    "base": PSGS_BASE,
    "sets": [{"name": "replicates", "replicates": {"population": 2}}],  # population.seed.replicate, psgs's replicate_path
}


def read_rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def run_sheet(cfg: str, tmp_path: Path, sheet: dict, jobs: int) -> list[dict]:
    sheet_file = tmp_path / f"{sheet['name']}.json"
    sheet_file.write_text(json.dumps(sheet))
    assert main(["expand-sheet", "--project-config", cfg, "--sheet", str(sheet_file)]) == 0
    assert main(["run", "--project-config", cfg, "--local", "--jobs", str(jobs)]) == 0  # whatever is not built yet
    out = tmp_path / f"{sheet['name']}_results.jsonl"
    assert main(["export-results", "--project-config", cfg, "--sheet", sheet["name"], "-o", str(out)]) == 0
    return read_rows(out)


def test_toy_tool_end_to_end(tmp_path: Path, monkeypatch) -> None:
    here = str(Path(__file__).parent)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [here, os.environ.get("PYTHONPATH")])))
    monkeypatch.syspath_prepend(here)
    root = init_project(tmp_path / "proj")
    rows = run_sheet(str(root / "project_config.yaml"), tmp_path, TOY_SHEET, jobs=2)
    # 2 drifts x 2 replicates x 3 statistics
    assert len(rows) == 12 and {r["collection_path"] for r in rows} == {"drift"}
    assert {r["node_kind"] for r in rows} == {"summary"} and {r["record"]["id"] for r in rows} == {"mean", "last", "max"}
    assert {(r["axes"]["walk.drift"], r["replicates"]["walk"]) for r in rows} == {(d, k) for d in (0.0, 0.5) for k in (0, 1)}
    # four distinct walks (two drifts, two replicates), summarized three ways each
    assert len({r["study_nodes"]["walk"] for r in rows}) == 4
    for r in rows:
        assert r["node_status"] == "succeeded" and r["record"]["n"] == 30 and isinstance(r["record"]["value"], float)


@pytest.mark.skipif(not psgs_importable(), reason="popstatgensim is not importable (set PSGS_SRC)")
def test_both_tools_in_one_project(tmp_path: Path, monkeypatch) -> None:
    here = str(Path(__file__).parent)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [here, PSGS_SRC, os.environ.get("PYTHONPATH")])))
    monkeypatch.syspath_prepend(here)
    root = init_project(tmp_path / "proj")
    cfg = str(root / "project_config.yaml")
    toy = run_sheet(cfg, tmp_path, TOY_SHEET, jobs=2)
    psgs = run_sheet(cfg, tmp_path, PSGS_SHEET, jobs=1)
    assert len(toy) == 12
    assert len(psgs) == 2 and {r["collection_path"] for r in psgs} == {"replicates"}
    assert {r["replicates"]["population"] for r in psgs} == {0, 1}
    for r in psgs:
        assert r["node_status"] == "succeeded" and r["node_kind"] == "measure"
        rec = r["record"]
        assert rec["schema"] == "psgs.measurement/1" and rec["id"] == "vy" and rec["n_units"] == 40
        assert isinstance(rec["value"], float) and rec["value"] == rec["value"]
    # the two replicates are two populations; nothing of the toy sheet leaked into the psgs rows
    assert len({r["parents"]["population"] for r in psgs}) == 2
    assert not {r["sheet_id"] for r in psgs} & {r["sheet_id"] for r in toy}
