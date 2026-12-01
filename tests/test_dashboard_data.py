from __future__ import annotations

from pathlib import Path

from simmgr.dashboard_data import (
    dashboard_command_rows,
    list_log_files,
    manifest_preview,
    overview,
    plan_file_text,
    plan_rows,
    run_dashboard_command,
    run_rows,
)
from simmgr.init_project import init_project
from simmgr.logging_utils import append_jsonl
from simmgr.config import load_project_config

from dashboard_helpers import dashboard_project


def test_dashboard_data_summarizes_project_files_and_registry(tmp_path: Path) -> None:
    config_path, sheet_id, node_count = dashboard_project(tmp_path)
    config = load_project_config(config_path)

    summary = overview(config)
    assert summary["project_name"] == "project"
    assert summary["total_runs"] == node_count
    assert summary["manifest_count"] == 1 and summary["latest_manifest_id"] == sheet_id
    assert summary["plan_count"] == 1

    runs = run_rows(config)
    assert len(runs) == node_count
    assert any("params.n" in r for r in runs)
    assert manifest_preview(config, sheet_id) == []  # sheets have no manifest TSV

    plans = plan_rows(config)
    assert plans[0]["plan_id"] == "plan_001"
    assert plans[0]["selected_nodes"] == 2  # the two populations: the ready frontier
    assert "plan_001" in plan_file_text(config, "plan_001", "plan.json")


def test_dashboard_command_logging_and_log_listing(tmp_path: Path) -> None:
    project = tmp_path / "project"
    init_project(project)
    config = load_project_config(project / "project_config.yaml")
    attempt_log = project / "logs" / "attempts" / "attempt_001.jsonl"
    append_jsonl(attempt_log, {"event": "hello", "run_id": "run_1"})

    event = run_dashboard_command(config, "demo", lambda: Path("made.txt"), {"flag": True})
    assert event["status"] == "succeeded"
    assert event["result"] == "made.txt"
    history = dashboard_command_rows(config)
    assert history[-1]["action"] == "demo"

    logs = list_log_files(config, "attempt_001")
    assert logs and logs[0]["kind"] == "attempt"
