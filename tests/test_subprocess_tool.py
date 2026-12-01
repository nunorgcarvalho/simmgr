"""SubprocessTool with the toy random-walk simulator (tests/toy_walk.py), which is not popstatgensim."""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import pytest

from simmgr import registry as reg
from simmgr.init_project import init_project
from simmgr.nodestore import artifact_dir
from simmgr.noderun import run_node
from simmgr.sheet import expand_sheet
from simmgr.sheet_store import register_expansion
from simmgr.subprocess_tool import SubprocessTool
from simmgr.tool import ToolError, ToolHandle

import toy_tool
from toy_tool import TOY_COMMAND


def handle() -> ToolHandle:
    return ToolHandle(toy_tool.tool)


def test_kinds_complete_and_plan_come_from_the_program() -> None:
    h = handle()
    assert set(h.kinds) == {"walk", "summary"} and h.kind("walk").replicate_path == "walk.replicate"
    study = h.complete({"walk": {"steps": 10}, "statistics": ["max"]})
    assert study["walk"] == {"steps": 10, "sd": 1.0, "drift": 0.0, "seed": 1, "replicate": 0}
    assert h.complete(study) == study  # idempotent
    requests = h.plan(study)
    assert [(r.local_name, r.kind, dict(r.inputs)) for r in requests] == [("walk", "walk", {}), ("summary:max", "summary", {"walk": "walk"})]


def test_a_study_the_program_rejects_raises_with_its_message() -> None:
    with pytest.raises(ToolError, match="walk.steps must be at least 1"):
        handle().complete({"walk": {"steps": 0}})
    with pytest.raises(ToolError, match="unknown statistics"):
        handle().complete({"statistics": ["median"]})


def test_a_missing_command_and_non_json_output_are_tool_errors() -> None:
    with pytest.raises(ToolError, match="could not run"):
        SubprocessTool(["/nonexistent/program"], name="x").complete({})
    with pytest.raises(ToolError, match="did not print JSON"):
        SubprocessTool([sys.executable, "-c", "print('hello')"], name="x", kinds={"k": {"schema": "s", "behavior": 1}}).complete({})


def test_features_are_asked_for_only_when_enabled() -> None:
    assert not ToolHandle(toy_tool.tool).has_features
    on = SubprocessTool([sys.executable, "-c", "import json;print(json.dumps({'steps': 3}))"], name="f",
                        kinds={"k": {"schema": "s", "behavior": 1}}, features=True)
    assert ToolHandle(on).features("k", {}) == {"steps": 3.0}


def build(tmp_path: Path, partial: dict) -> tuple[Path, dict[str, str]]:
    """Plan one study, register it and run its nodes in order; returns the nodes dir and {local_name: node id}."""
    root = tmp_path / "proj"
    init_project(root)
    h = handle()
    sheet = {"schema": "simmgr.sheet/1", "tool": "toy_tool:tool", "base": partial}
    expansion = expand_sheet(sheet, h)
    with reg.connect(root / "registry" / "simmgr.sqlite") as conn:
        register_expansion(conn, root / "nodes", root / "sheets", sheet, expansion)
    names = expansion.studies[0].nodes
    for name in ["walk", *[n for n in names if n != "walk"]]:
        outcome = run_node(root / "nodes", names[name], h)
        assert outcome.ok, outcome.reason
    return root / "nodes", dict(names)


def test_nodes_run_through_files_events_and_summary(tmp_path: Path) -> None:
    nodes, names = build(tmp_path, {"walk": {"steps": 20, "drift": 0.5}, "statistics": ["last", "max"]})
    walk = artifact_dir(nodes, names["walk"])
    assert len((walk / "path.tsv").read_text().splitlines()) == 20
    marker = json.loads((walk / "artifact.json").read_text())
    assert marker["summary"] == {"steps": 20} and marker["kind"] == "walk"
    events = [json.loads(line)["event"] for line in (nodes / names["walk"] / "events.jsonl").read_text().splitlines()]
    assert "walked" in events and events.index("started") < events.index("walked") < events.index("succeeded")
    record = json.loads((artifact_dir(nodes, names["summary:max"]) / "records.jsonl").read_text())
    path = [float(line.split("\t")[1]) for line in (walk / "path.tsv").read_text().splitlines()]
    assert record["value"] == max(path) and record["n"] == 20


def test_the_same_spec_gives_the_same_walk_and_a_replicate_another(tmp_path: Path) -> None:
    a, na = build(tmp_path / "a", {"walk": {"steps": 15}, "statistics": ["last"]})
    b, nb = build(tmp_path / "b", {"walk": {"steps": 15}, "statistics": ["last"]})
    c, nc = build(tmp_path / "c", {"walk": {"steps": 15, "replicate": 1}, "statistics": ["last"]})
    path = lambda nodes, names: (artifact_dir(nodes, names["walk"]) / "path.tsv").read_text()  # noqa: E731
    assert na["walk"] == nb["walk"] and path(a, na) == path(b, nb)
    assert na["walk"] != nc["walk"] and path(a, na) != path(c, nc)


def test_a_failing_program_fails_the_node_with_its_stderr(tmp_path: Path) -> None:
    failing = SubprocessTool([sys.executable, "-c", "import sys; sys.stderr.write('boom happened'); sys.exit(3)", "--"], name="bad",
                             kinds={"k": {"schema": "s", "behavior": 1}})
    with pytest.raises(ToolError, match="exited 3: boom happened"):
        failing.run("k", {}, {}, tmp_path, ctx=None)


def test_the_toy_program_does_not_import_simmgr() -> None:
    tree = ast.parse(Path(TOY_COMMAND[1]).read_text())
    imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {(n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert "simmgr" not in imported
