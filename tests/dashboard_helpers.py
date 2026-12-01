"""A small registered project for the dashboard tests: a fake-tool sheet and one plan."""

from __future__ import annotations

from pathlib import Path

from simmgr import registry as reg
from simmgr.config import load_project_config
from simmgr.init_project import init_project
from simmgr.scheduler import make_plan
from simmgr.sheet import expand_sheet
from simmgr.sheet_store import register_expansion

SHEET = {
    "schema": "simmgr.sheet/1",
    "tool": "fake_tool:tool",
    "base": {"population": {"n": 50}, "cohorts": [{"name": "a"}], "estimators": ["mean"]},
    "sets": [{"name": "n_axis", "axes": [{"product": {"population.n": [100, 200]}}]}],
}


def dashboard_project(tmp_path: Path) -> tuple[Path, str, int]:
    """Returns the project config path, the sheet id and the number of registered nodes."""
    project = tmp_path / "project"
    init_project(project)
    config_path = project / "project_config.yaml"
    config = load_project_config(config_path)
    expansion = expand_sheet(SHEET)
    with reg.connect(project / "registry" / "simmgr.sqlite") as conn:
        register_expansion(conn, project / "nodes", project / "sheets", SHEET, expansion)
    make_plan(config, one_node_per_group=True)
    return config_path, expansion.sheet_id, len(expansion.nodes)
