from __future__ import annotations

import asyncio
import json
from pathlib import Path
from urllib.parse import urlencode

from simmgr.build_manifest import build_manifest
from simmgr.dashboard import create_app
from simmgr.ingest_manifest import ingest_manifest
from simmgr.init_project import init_project
from simmgr.logging_utils import append_jsonl
from simmgr.plan_jobs import plan_jobs
from simmgr.registry import connect


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    init_project(project)
    config_path = project / "project_config.yaml"
    manifest = build_manifest(config_path)
    ingest_manifest(config_path, manifest)
    plan_jobs(config_path, status="pending", generous_resources=True, one_run_per_group=True)
    return config_path


def test_fastapi_dashboard_core_endpoints(tmp_path: Path) -> None:
    config_path = _project(tmp_path)
    client = MiniASGIClient(create_app(config_path))
    project = client.get("/api/project")
    assert project["status"] == 200
    assert project["json"]["project_name"] == "project"
    overview = client.get("/api/overview")
    assert overview["status"] == 200
    assert overview["json"]["total_runs"] > 0
    runs = client.get("/api/runs", params={"limit": 3})
    assert runs["status"] == 200
    assert runs["json"]["total"] > 0
    run_id = runs["json"]["rows"][0]["run_id"]
    with connect(config_path.parent / "registry" / "simmgr.sqlite") as conn:
        conn.execute("UPDATE runs SET status = 'succeeded' WHERE run_id = ?", (run_id,))
        conn.commit()
    any_runs = client.get("/api/runs", params={"status": "any"})
    not_succeeded = client.get("/api/runs", params={"status": "not_succeeded"})
    assert any_runs["json"]["total"] == runs["json"]["total"]
    assert not_succeeded["json"]["total"] == runs["json"]["total"] - 1
    detail = client.get(f"/api/runs/{run_id}")
    assert detail["status"] == 200
    assert detail["json"]["run"]["run_id"] == run_id
    plans = client.get("/api/plans")
    assert plans["status"] == 200
    assert plans["json"]["rows"][0]["plan_id"] == "plan_001"
    docs = client.get("/api/project-docs")
    assert docs["status"] == 200
    assert any(row["name"].endswith(".md") for row in docs["json"]["rows"])


def test_fastapi_dashboard_logs_and_commands(tmp_path: Path) -> None:
    config_path = _project(tmp_path)
    project = config_path.parent
    log_path = project / "logs" / "attempts" / "demo_attempt.jsonl"
    append_jsonl(log_path, {"event": "demo"})
    client = MiniASGIClient(create_app(config_path))
    logs = client.get("/api/logs", params={"search": "demo_attempt"})
    assert logs["status"] == 200
    assert logs["json"]["rows"]
    read = client.post("/api/logs/read", json_body={"path": str(log_path), "max_lines": 5, "tail": True, "pretty_jsonl": True})
    assert read["status"] == 200
    assert '"event": "demo"' in read["json"]["text"]
    forbidden = client.post("/api/logs/read", json_body={"path": "/etc/passwd"})
    assert forbidden["status"] == 403
    command = client.post("/api/commands/export-registry")
    assert command["status"] == 200
    assert command["json"]["status"] == "succeeded"
    history = client.get("/api/commands")
    assert history["status"] == 200
    assert history["json"]["rows"][0]["command_type"] == "export_registry"


class MiniASGIClient:
    def __init__(self, app):
        self.app = app

    def get(self, path: str, params: dict | None = None):
        return asyncio.run(self._request("GET", path, params=params))

    def post(self, path: str, json_body: dict | None = None):
        return asyncio.run(self._request("POST", path, json_body=json_body))

    async def _request(self, method: str, path: str, params: dict | None = None, json_body: dict | None = None):
        body = json.dumps(json_body or {}).encode("utf-8") if json_body is not None else b""
        headers = []
        if json_body is not None:
            headers.append((b"content-type", b"application/json"))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("utf-8"),
            "query_string": urlencode(params or {}).encode("utf-8"),
            "headers": headers,
            "client": ("127.0.0.1", 123),
            "server": ("testserver", 80),
        }
        sent = False
        messages = []

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        async def send(message):
            messages.append(message)

        await self.app(scope, receive, send)
        start = next(message for message in messages if message["type"] == "http.response.start")
        content = b"".join(message.get("body", b"") for message in messages if message["type"] == "http.response.body")
        try:
            parsed = json.loads(content.decode("utf-8"))
        except json.JSONDecodeError:
            parsed = None
        return {"status": start["status"], "body": content, "json": parsed}
