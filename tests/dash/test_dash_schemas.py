"""The schemas are valid JSON Schema, and every fixture the interface is built on validates."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from simmgr.dash import validate as v

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def test_schemas_are_valid_json_schema() -> None:
    from jsonschema import Draft202012Validator

    names = v.schema_names()
    assert {"projects", "summary", "tree", "study", "node", "attempt", "log", "plans", "plan", "plan_array", "graph", "resources",
            "results", "problems", "queue", "dimensions", "changed", "refresh", "error", "snapshot", "common"} <= set(names)
    for name in names:
        Draft202012Validator.check_schema(json.loads((v.SCHEMAS_DIR / f"{name}.schema.json").read_text()))


def _fixtures():
    index = json.loads((FIXTURES / "index.json").read_text())
    for key, entry in index["responses"].items():
        yield key, entry["file"], entry["schema"][: -len(".schema.json")]
    for _, name in index["errors"].items():
        yield name, name, "error"


@pytest.mark.parametrize("key,file,schema", list(_fixtures()))
def test_fixture_validates(key: str, file: str, schema: str) -> None:
    assert v.errors(schema, json.loads((FIXTURES / file).read_text())) == []


def test_every_response_schema_has_a_fixture() -> None:
    index = json.loads((FIXTURES / "index.json").read_text())
    used = {e["schema"][: -len(".schema.json")] for e in index["responses"].values()} | {"error"}
    assert set(v.schema_names()) - used == {"common", "snapshot"}
