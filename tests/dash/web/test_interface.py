"""The interface's fixtures validate, and (when Node and Playwright are present) its acceptance run passes."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from simmgr.dash import validate as v

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fixture_server  # noqa: E402


def _extra():
    index = json.loads((HERE / "fixtures" / "index.json").read_text())
    for key, entry in index["responses"].items():
        yield key, entry["file"], entry["schema"][: -len(".schema.json")]


@pytest.mark.parametrize("key,file,schema", list(_extra()))
def test_extra_fixture_validates(key: str, file: str, schema: str) -> None:
    assert v.errors(schema, json.loads((HERE / "fixtures" / file).read_text())) == []


def test_request_keys_are_normalized() -> None:
    # the page sorts its query and encodes it as URLSearchParams does; the server agrees
    raw = "/api/p/demo/tree?unit=node&path=%5B%22am_from_rm%22,null%5D&by=label.scenario,label.sweep,replicate.population,kind&where="
    responses, _ = fixture_server.load_index()
    assert fixture_server.request_key(raw) in responses


def _playwright_dir() -> str | None:
    for d in filter(None, [os.environ.get("PLAYWRIGHT_DIR"), str(HERE)]):
        if (Path(d) / "node_modules" / "playwright").is_dir():
            return d
    return None


@pytest.mark.skipif(shutil.which("node") is None or _playwright_dir() is None,
                    reason="needs node and the playwright package (set PLAYWRIGHT_DIR)")
def test_acceptance_run(tmp_path: Path) -> None:
    env = dict(os.environ, PLAYWRIGHT_DIR=_playwright_dir(), PYTHON=sys.executable)
    r = subprocess.run(["node", str(HERE / "acceptance.mjs"), "--no-shots", "--out", str(tmp_path)],
                       env=env, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
