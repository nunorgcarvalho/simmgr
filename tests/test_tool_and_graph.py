from __future__ import annotations

import ast
from pathlib import Path

import pytest

from simmgr.canonical import canonical_digest
from simmgr.graph import plan_study
from simmgr.tool import KindInfo, NodeRequest, Tool, ToolError, ToolHandle, resolve_tool

import fake_tool


def handle() -> ToolHandle:
    return ToolHandle(fake_tool.tool)


STUDY = {"population": {"n": 50}, "cohorts": [{"name": "a"}, {"name": "b", "size": 20}], "estimators": ["mean", "var"]}


def test_fake_tool_does_not_import_simmgr() -> None:
    tree = ast.parse(Path(fake_tool.__file__).read_text())
    imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {(n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert "simmgr" not in imported
    assert isinstance(fake_tool.tool, Tool)


def test_resolve_tool_and_kind_coercion() -> None:
    h = resolve_tool("fake_tool:tool")
    assert h.name == "faketool"
    assert h.kinds["estimate"] == KindInfo("faketool.estimate/1", 2, "heavy", "one_per_job", None)
    assert h.kinds["cohort"].cost == "light" and h.kinds["cohort"].packing == "group"
    assert h.can_load is False and h.has_features is True
    assert h.features("population", {"n": 7}) == {"n": 7.0}
    with pytest.raises(ToolError):
        resolve_tool("fake_tool")
    with pytest.raises(ToolError, match="no attribute"):
        resolve_tool("fake_tool:missing")


def test_incomplete_tools_and_bad_kinds_are_rejected() -> None:
    class Half:
        name = "half"

        def kinds(self):
            return {"k": {"schema": "h/1", "behavior": 1}}

    with pytest.raises(ToolError, match="complete"):
        ToolHandle(Half())

    class BadKinds(fake_tool.FakeTool):
        def kinds(self):
            return {"k": {"schema": "h/1", "behavior": 1, "cost": "huge"}}

    with pytest.raises(ToolError, match="cost"):
        ToolHandle(BadKinds())

    class ExtraField(fake_tool.FakeTool):
        def kinds(self):
            return {"k": {"schema": "h/1", "behavior": 1, "color": "red"}}

    with pytest.raises(ToolError, match="unknown fields"):
        ToolHandle(ExtraField())


def test_node_request_accepts_attribute_objects_and_checks_specs() -> None:
    class Obj:
        local_name, kind, spec, inputs = "x", "cohort", {"a": 1}, {"population": "p"}

    assert NodeRequest.coerce(Obj) == NodeRequest("x", "cohort", {"a": 1}, {"population": "p"})
    with pytest.raises(ToolError, match="canonical"):
        NodeRequest("x", "cohort", {"a": float("nan")})
    with pytest.raises(ToolError, match="missing required"):
        NodeRequest.coerce({"local_name": "x", "kind": "k"})


def test_plan_study_builds_a_topologically_ordered_graph() -> None:
    plan = plan_study(handle(), STUDY)
    assert plan.complete["population"]["seed"] == 1  # defaults filled by the tool, in one place
    assert plan.spec_digest == canonical_digest(plan.complete)
    kinds = [n.kind for n in plan.nodes]
    assert kinds.count("population") == 1 and kinds.count("cohort") == 2 and kinds.count("estimate") == 4
    position = {n.id: i for i, n in enumerate(plan.nodes)}
    for node in plan.nodes:
        assert all(position[p] < position[node.id] for p in node.inputs.values())
    pop = plan.by_local["pop"]
    assert plan.nodes[position[plan.by_local["cohort:a"]]].inputs == {"population": pop}
    est = plan.nodes[position[plan.by_local["estimate:b:var"]]]
    assert est.inputs == {"cohort": plan.by_local["cohort:b"]}


def test_identity_across_studies_shares_exactly_what_is_equal() -> None:
    a = plan_study(handle(), STUDY)
    b = plan_study(handle(), {**STUDY, "estimators": ["mean", "var", "median"]})
    shared = {n.id for n in a.nodes} & {n.id for n in b.nodes}
    assert len(shared) == len(a.nodes)  # adding an estimator re-uses every existing node
    assert len(b.nodes) == len(a.nodes) + 2
    c = plan_study(handle(), {**STUDY, "population": {"n": 51}})
    assert not ({n.id for n in a.nodes} & {n.id for n in c.nodes})  # a new population re-identifies all descendants


def test_equivalent_study_spellings_give_the_same_nodes() -> None:
    explicit = {"population": {"n": 100, "seed": 1, "replicate": 0}, "cohorts": [{"name": "all", "size": 10}], "estimators": ["mean"]}
    assert [n.id for n in plan_study(handle(), {}).nodes] == [n.id for n in plan_study(handle(), explicit).nodes]


def test_identical_requests_collapse_onto_one_node() -> None:
    class Dup(fake_tool.FakeTool):
        def plan(self, study):
            return [
                {"local_name": "p1", "kind": "population", "spec": {"n": 1}},
                {"local_name": "p2", "kind": "population", "spec": {"n": 1}},
            ]

    plan = plan_study(ToolHandle(Dup()), {})
    assert len(plan.nodes) == 1 and plan.by_local["p1"] == plan.by_local["p2"]


@pytest.mark.parametrize(
    "requests,message",
    [
        ([{"local_name": "a", "kind": "nope", "spec": {}}], "declares no node kind"),
        ([{"local_name": "a", "kind": "cohort", "spec": {}, "inputs": {"x": "ghost"}}], "unknown node"),
        ([{"local_name": "a", "kind": "cohort", "spec": {}}, {"local_name": "a", "kind": "cohort", "spec": {}}], "duplicate"),
        (
            [
                {"local_name": "a", "kind": "cohort", "spec": {}, "inputs": {"x": "b"}},
                {"local_name": "b", "kind": "cohort", "spec": {}, "inputs": {"x": "a"}},
            ],
            "cycle",
        ),
    ],
)
def test_malformed_plans_are_rejected(requests, message) -> None:
    class Bad(fake_tool.FakeTool):
        def plan(self, study):
            return requests

    with pytest.raises(ToolError, match=message):
        plan_study(ToolHandle(Bad()), {})


def test_non_idempotent_complete_is_caught() -> None:
    class Drift(fake_tool.FakeTool):
        def complete(self, study):
            out = super().complete(study)
            out["population"] = {**out["population"], "n": out["population"]["n"] + 1}
            return out

    with pytest.raises(ToolError, match="idempotent"):
        plan_study(ToolHandle(Drift()), {})
    plan_study(ToolHandle(Drift()), {}, check_idempotent=False)
