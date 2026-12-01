"""Node-based resource prediction and learning, pilot sampling and the query command."""

from __future__ import annotations

import json
from pathlib import Path

from simmgr import registry as reg
from simmgr.config import load_project_config
from simmgr.init_project import init_project
from simmgr.query_runs import query_runs
from simmgr.resources import learn_resources, predict_nodes, spec_features
from simmgr.scheduler import make_plan
from simmgr.suggest_pilot import suggest_pilot
from simmgr.tsv import read_tsv

from dashboard_helpers import dashboard_project


def _set_status(config_path: Path, node_id: str, status: str) -> None:
    with reg.connect(config_path.parent / "registry" / "simmgr.sqlite") as conn:
        conn.execute("UPDATE nodes SET status = ? WHERE id = ?", (status, node_id))
        conn.commit()


def test_init_uses_global_default_project_config_parent(tmp_path: Path) -> None:
    project = tmp_path / "project"
    global_config = tmp_path / "global_config.yaml"
    global_config.write_text(f"default_project_config: {project / 'project_config.yaml'}\n", encoding="utf-8")
    assert init_project(global_config=global_config) == project
    assert (project / "project_config.yaml").exists() and (project / "registry" / "simmgr.sqlite").exists()


def test_query_on_nodes_defaults_to_any_and_reads_spec_paths(tmp_path: Path) -> None:
    config_path, _sheet, count = dashboard_project(tmp_path)
    rows = query_runs(config_path)
    assert len(rows) == count
    first = rows[0]["node_id"]
    _set_status(config_path, first, "succeeded")
    assert len(query_runs(config_path, status="not_succeeded")) == count - 1
    assert len(query_runs(config_path, where='status == "not_succeeded"', status="any")) == count - 1
    pops = query_runs(config_path, where='kind == "population"')
    assert {json.loads(r["params_json"])["n"] for r in pops} == {100, 200}
    assert len(query_runs(config_path, where="params.n >= 150")) == 1


def test_predictions_use_kind_fallbacks_and_caps(tmp_path: Path) -> None:
    project = tmp_path / "project"
    init_project(project)
    config = load_project_config(project / "project_config.yaml")
    config["resources"]["kinds"] = {"population": {"time_minutes": 100, "ram_gb": 30, "cpus": 4}}
    config["resources"]["max_ram_gb"] = 32
    items = [{"node_id": "a", "kind": "population", "features": {}}, {"node_id": "b", "kind": "cohort", "features": {}}]
    pop, cohort = predict_nodes(config, items, resource_model="none")
    assert (pop["allocated_cpus"], pop["allocated_ram_gb"], pop["resource_limit_status"]) == (4, 32, "ram_capped")
    assert pop["allocated_time_minutes"] == 180 and float(pop["need_time_minutes"]) == 125.0
    assert pop["prediction_reason"].startswith("kind fallback") and cohort["prediction_reason"] == "fallback"
    retry = predict_nodes(config, items[:1], "none", "oom", {"a": {"allocated_ram_gb": 8}})[0]
    assert float(retry["predicted_ram_gb"]) == 30.0 and retry["prediction_reason"].startswith("retry after OOM")
    assert spec_features({"n": 3, "flag": True, "x": {"y": [1, {"z": 2.5}]}, "s": "t"}) == {"n": 3.0, "x.y[0]": 1.0, "x.y[1].z": 2.5}


def test_learned_memory_model_per_kind_uses_bounds_and_is_used_for_that_kind(tmp_path: Path) -> None:
    config_path, _sheet, _count = dashboard_project(tmp_path)
    config = load_project_config(config_path)
    with reg.connect(config_path.parent / "registry" / "simmgr.sqlite") as conn:
        pops = [r["id"] for r in conn.execute("SELECT id FROM nodes WHERE kind = 'population' ORDER BY id")]
        now = "2026-01-01T00:00:00Z"
        values = [
            (pops[0], 1, "succeeded", 10.0, 16.0, None, None),
            (pops[1], 1, "failed_oom", None, 16.0, None, None),
            (pops[1], 2, "succeeded", 20.0, 4.0, 2.0, "slurm"),
        ]
        for node, number, status, elapsed, ram, rss, source in values:
            conn.execute(
                "INSERT INTO attempts(attempt_id, node_id, attempt, status, elapsed_seconds, allocated_ram_gb, max_rss_gb, max_rss_source, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (f"{node}_a{number}", node, number, status, elapsed, ram, rss, source, now, now),
            )
        conn.commit()
    model = json.loads(learn_resources(config_path, kind="population").read_text())
    assert model["kind"] == "population" and model["feature_names"] == ["n"]  # from the tool's features()
    counts = model["memory_model"]["observation_counts"]
    assert counts["upper"] >= 1 and counts["lower"] >= 1 and counts["exact"] >= 1
    pred = predict_nodes(config, [{"node_id": "x", "kind": "population", "features": {"n": 150, "seed": 1, "replicate": 0}},
                                  {"node_id": "y", "kind": "cohort", "features": {}}])
    assert pred[0]["resource_model_id"] == model["resource_model_id"] and pred[1]["resource_model_id"] == "fallback"


def test_suggest_pilot_picks_unfinished_nodes_and_plans_from_the_file(tmp_path: Path) -> None:
    config_path, _sheet, count = dashboard_project(tmp_path)
    first = suggest_pilot(config_path, n_runs=2, kind="population")
    assert first.name == "pilot_001.tsv" and len(read_tsv(first)) == 2
    second = suggest_pilot(config_path, n_runs=1)
    assert second.name == "pilot_002.tsv" and len(read_tsv(second)) == 1
    from simmgr.frontier import Selection

    ids = tuple(r["node_id"] for r in read_tsv(first))
    plan = make_plan(load_project_config(config_path), Selection(node_ids=ids))
    assert sorted(plan.frontier.planned) == sorted(ids)
