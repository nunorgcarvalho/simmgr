"""Validation of responses and files against the JSON Schemas in ``schemas/`` (design 8.6).

Needs the ``jsonschema`` package, which only the tests and ``simmgr dashboard`` checks use.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

SCHEMAS_DIR = Path(__file__).resolve().parent / "schemas"
BASE_URI = "https://simmgr.invalid/dash/schemas/"


def schema_names() -> list[str]:
    return sorted(p.name[: -len(".schema.json")] for p in SCHEMAS_DIR.glob("*.schema.json"))


@lru_cache(maxsize=None)
def _registry():
    import referencing
    from referencing.jsonschema import DRAFT202012

    resources = []
    for path in sorted(SCHEMAS_DIR.glob("*.schema.json")):
        schema = json.loads(path.read_text(encoding="utf-8"))
        resources.append((schema["$id"], DRAFT202012.create_resource(schema)))
    return referencing.Registry().with_resources(resources)


@lru_cache(maxsize=None)
def validator(name: str):
    from jsonschema import Draft202012Validator

    return Draft202012Validator({"$ref": f"{BASE_URI}{name}.schema.json"}, registry=_registry())


def errors(name: str, value: Any) -> list[str]:
    """Readable validation errors of ``value`` against the schema ``name`` (empty when valid)."""
    out = []
    for err in sorted(validator(name).iter_errors(value), key=lambda e: list(e.absolute_path)):
        where = "/".join(str(p) for p in err.absolute_path) or "(root)"
        out.append(f"{where}: {err.message}")
    return out


def validate(name: str, value: Any) -> None:
    found = errors(name, value)
    if found:
        raise ValueError(f"{name}: {len(found)} schema error(s); first: {found[0]}")
