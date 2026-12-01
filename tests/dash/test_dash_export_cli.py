"""``simmgr dashboard``: the command (serve, export, snapshot, add) and the static export.

The export's every answer must be what the live server answers for the same request, under the key
the page builds for that request (web/data.js ``url()``), so that the page reads it from disk as it
would read the server.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

import pytest
import yaml

from simmgr.cli import main
from simmgr.dash import export as ex
from simmgr.dash import validate
from simmgr.dash.cli import add_project
from simmgr.dash.projects import Projects
from simmgr.dash.server import create_app

import synthetic
from dash_client import Client

TOKEN = "t"
WEB = Path(__file__).resolve().parents[2] / "simmgr" / "dash" / "web"
VOLATILE = {"generated_at", "now", "as_of", "taken_at", "live_as_of"}
# the export asks for every child of a level (tree.MAX_LIMIT); the page asks with the default limit,
# which a level of this test's size is far below, so the answers differ only in this field
VOLATILE |= {"limit"}


def _strip(value):
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if k not in VOLATILE}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


def _schema_of(key: str) -> str | None:
    path = urlsplit(key).path
    parts = path.split("/")[2:]  # after /api
    if parts[0] != "p":
        return {"projects": "projects", "queue": "queue", "problems": "problems"}[parts[0]]
    rest = parts[2:]
    if rest[0] == "plan":
        return "plan_array" if len(rest) == 4 else "plan"
    return {"summary": "summary", "dimensions": "dimensions", "tree": "tree", "study": "study", "node": "node",
            "attempt": "attempt", "plans": "plans", "problems": "problems", "resources": "resources",
            "results": "results"}[rest[0]]


@pytest.fixture()
def synth(tmp_path: Path):
    return synthetic.build(tmp_path / "proj", n_pops=2, traits_per_pop=2, measures_per_trait=2, seed=5)


def test_export_answers_as_the_server_does(synth, tmp_path: Path) -> None:
    projects = Projects.from_roots([synth["root"]], live=False)
    data, report = ex.build(projects)
    client = Client(create_app(Projects.from_roots([synth["root"]], live=False), token=TOKEN), TOKEN)
    responses = data["responses"]
    assert report["proj"]["nodes"] == synth["nodes"] and report["proj"]["levels"] > 4
    assert any("/tree?" in k for k in responses) and any("/node/" in k for k in responses)
    for key, body in responses.items():
        schema = _schema_of(key)
        assert validate.errors(schema, body) == [], key
        parts = urlsplit(key)
        live = client.get(unquote(parts.path), dict(parse_qsl(parts.query)))
        assert live["status"] == 200, key
        assert _strip(live["json"]) == _strip(body), key


def test_export_writes_the_page_and_refuses_the_project(synth, tmp_path: Path) -> None:
    projects = Projects.from_roots([synth["root"]], live=False)
    out, _ = ex.write_export(projects, tmp_path / "export")
    page = (out / "index.html").read_text()
    assert page.index('src="export.js"') < page.index('src="data.js"')
    for name in ("data.js", "app.js", "tree.js", "node.js", "plans.js", "queue.js", "diagnostics.js", "parts.js",
                 "style.css", "plans.css", "diagnostics.css", "vendor/preact.umd.js"):
        assert (out / name).is_file(), name
    text = (out / "export.js").read_text()
    assert text.startswith("/* simmgr dashboard: static export") and "window.SIMMGR_EXPORT = " in text
    with pytest.raises(ValueError, match="outside the projects"):
        ex.write_export(projects, Path(synth["root"]) / "export")


def test_request_keys_match_the_page() -> None:
    """The keys are those of web/data.js url(): checked by running data.js under Node when it is here."""
    cases = [("/api/p/proj/tree", {"by": ["label.scenario", "kind"], "unit": "node", "path": ex.js_json(["a b", 1.0, None])}),
             ("/api/p/proj/tree", {"by": ["sheet"], "unit": "node", "where": "status=failed and x~y*", "path": "[]"}),
             ("/api/p/proj/results", {"by": None})]
    expected = [ex.request_key(r, p) for r, p in cases]
    assert expected[0] == "/api/p/proj/tree?by=label.scenario%2Ckind&path=%5B%22a+b%22%2C1%2Cnull%5D&unit=node"
    assert expected[2] == "/api/p/proj/results"
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not here to run web/data.js")
    js = ("global.window = {}; global.preactHooks = {}; global.document = {};"
          f"require({json.dumps(str(WEB / 'data.js'))});"
          f"const cases = {json.dumps([[r, p] for r, p in cases])};"
          "console.log(JSON.stringify(cases.map(([r, p]) => window.SD.data.url(r, p))));")
    got = json.loads(subprocess.run([node, "-e", js], check=True, capture_output=True, text=True).stdout)
    assert got == expected


def test_dashboard_command_export_and_snapshot(synth, tmp_path: Path, capsys) -> None:
    assert main(["dashboard", "export", "--project", synth["root"], "--no-live", "-o", str(tmp_path / "e")]) == 0
    assert (tmp_path / "e" / "index.html").is_file() and str(tmp_path / "e" / "index.html") in capsys.readouterr().out
    assert main(["dashboard", "snapshot", "--project", synth["root"], "--no-live", "-o", str(tmp_path / "s.json")]) == 0
    assert json.loads((tmp_path / "s.json").read_text())["schema"] == "simmgr.dashboard_snapshot/1"
    assert main(["dashboard", "export", "--project", synth["root"], "--no-live"]) == 2  # no -o
    # --project-config opens the same project
    assert main(["dashboard", "export", "--project-config", synth["config"], "--no-live", "-o", str(tmp_path / "e2")]) == 0


def test_dashboard_add(tmp_path: Path, synth) -> None:
    file = tmp_path / "cfg" / "dashboard.yaml"
    path, entry = add_project(synth["root"], str(file), card=str(tmp_path / "card.yaml"))
    assert path == file and entry["id"] == "proj"
    data = yaml.safe_load(file.read_text())
    assert data["schema"] == "simmgr.dashboard_projects/1" and data["projects"][0]["root"] == str(Path(synth["root"]).resolve())
    with pytest.raises(ValueError, match="already listed"):
        add_project(synth["root"], str(file), id="other")
    with pytest.raises(ValueError, match="already listed"):
        add_project(tmp_path, str(file), id="proj")
    # a hand-written file keeps its comments and indentation
    file.write_text("# my projects\nschema: simmgr.dashboard_projects/1\nprojects:\n  - id: a  # first\n    root: /tmp\n")
    add_project(synth["root"], str(file))
    text = file.read_text()
    assert text.startswith("# my projects") and "# first" in text and "\n  - id: proj\n" in text
    assert [p["id"] for p in yaml.safe_load(text)["projects"]] == ["a", "proj"]
    assert main(["dashboard", "add", str(tmp_path), "--id", "x", "--projects-file", str(file)]) == 0
    assert main(["dashboard", "add", "--projects-file", str(file)]) == 2  # no root
