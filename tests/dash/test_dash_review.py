"""The rulings of the review of the first build (design 2.4, 3.2, 3.3, 3.5, 4.5): the search box, names in
place of ids, which config a command names, and "not collected" as freshness, not a problem."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from simmgr.dash import overview, validate
from simmgr.dash.detail import node_commands
from simmgr.dash.problems import config_warning, node_names
from simmgr.dash.projects import Projects
from simmgr.dash.tree import facets

import synthetic


def _project(tmp_path: Path):
    info = synthetic.build(tmp_path / "proj", n_pops=2, traits_per_pop=2, measures_per_trait=2, seed=7)
    projects = Projects.from_roots([info["root"]], live=False)
    return info, projects, projects.get("proj")


def test_find_by_node_study_job_and_sheet(tmp_path: Path) -> None:
    info, projects, project = _project(tmp_path)
    view = project.view()
    node = sorted(view.facts.nodes)[0]
    r = overview.find(projects, node[:8])
    assert validate.errors("find", r) == []
    assert any(m["type"] == "node" and m["id"] == node and m["target"] == {"node": node} for m in r["matches"])
    study = sorted(view.facts.studies)[0]
    assert any(m["type"] == "study" and m["id"] == study for m in overview.find(projects, study[:10])["matches"])
    job = next(a for a in view.facts.attempts.values() if a.get("slurm_job_id"))
    r = overview.find(projects, str(job["slurm_job_id"]))
    assert any(m["type"] == "attempt" and m["target"]["attempt"] == job["attempt_id"] for m in r["matches"])
    r = overview.find(projects, "sweep-a")
    assert [m["target"] for m in r["matches"] if m["type"] == "sheet"] == [{"where": "sheet=sweep-a"}]
    assert overview.find(projects, "ab")["matches"] == []  # too short to search


def test_names_and_facets(tmp_path: Path) -> None:
    _, _, project = _project(tmp_path)
    view = project.view()
    study, node, _ = next(p for p in view.facts.pairs if p[0] is not None)
    found = dict((k, v) for k, v in facets(view, node, study))
    labels = view.facts.studies[study]["labels"]
    for name, values in labels.items():
        if len(values) == 1:
            assert found[f"label.{name}"] == values[0]
    nodes = sorted(n for n, i in view.facts.nodes.items() if i["kind"] == "measure")[:4]
    names = node_names(view, nodes)
    assert set(names) == set(nodes) and all(v.startswith("measure") for v in names.values())


def test_commands_warn_when_plans_used_other_configs(tmp_path: Path) -> None:
    info, _, project = _project(tmp_path)
    plans = Path(info["root"]) / "plans"
    view = project.view()
    assert config_warning(view, project.config_path) is None  # no plan names a config: nothing to say
    (plans / "plan_001" / "sbatch_commands.sh").write_text(
        "sbatch --wrap 'simmgr run-node-group --project-config /x/configs/light.yaml --nodes-file f'\n")
    (plans / "plan_002" / "sbatch_commands.sh").write_text(
        "sbatch --wrap 'simmgr run-node-group --project-config /x/configs/heavy.yaml --nodes-file f'\n")
    project = Projects.from_roots([info["root"]], live=False).get("proj")
    view = project.view()
    assert view.facts.plans["plan_001"]["config"] == "/x/configs/light.yaml"
    general = config_warning(view, project.config_path)
    assert "2 configs" in general and "/x/configs/{heavy.yaml, light.yaml}" in general
    want = {"plan_001": "light.yaml", "plan_002": "heavy.yaml"}
    node = next(n for n in sorted(view.facts.nodes) if (a := view.latest_attempt(n)) and a["plan_id"] in want
                and view.facts.node_studies.get(n))
    plan = view.latest_attempt(node)["plan_id"]
    text = config_warning(view, project.config_path, [node])
    assert "The latest plan of this node used /x/configs/" + want[plan] in text and "(sheet " in text
    unfinished = next(n for n in sorted(view.facts.nodes) if view.status(n) != "succeeded")
    cmds = {c["label"]: c for c in node_commands(project, view, unfinished)}
    assert cmds["Run it locally"]["warning"] and not cmds["Show its directory"].get("warning")
    summary = overview.summary(project, view, None)
    plan_cmd = next(c for c in summary["commands"] if c["command"].startswith("simmgr plan"))
    collect = next(c for c in summary["commands"] if c["command"].startswith("simmgr collect"))
    assert plan_cmd["warning"] and not collect.get("warning")
    assert validate.errors("summary", {**project.freshness(), **summary}) == []


def test_not_collected_is_freshness(tmp_path: Path) -> None:
    info, _, project = _project(tmp_path)
    summary = overview.summary(project, project.view(), None)
    assert summary["not_collected"]["count"] == 0
    assert summary["not_collected"]["command"]["command"].startswith("simmgr collect --project-config ")
    assert "ended_not_collected" not in summary["problems"]["by_code"]
