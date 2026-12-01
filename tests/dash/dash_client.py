"""A minimal ASGI client for the dashboard tests (httpx, which FastAPI's TestClient needs, is not a dependency)."""

from __future__ import annotations

import asyncio
import json
from urllib.parse import urlencode


class Client:
    def __init__(self, app, token: str | None = None):
        self.app = app
        self.token = token

    def get(self, path: str, params: dict | None = None, headers: dict | None = None, token: bool = True) -> dict:
        params = dict(params or {})
        if token and self.token is not None:
            params.setdefault("token", self.token)
        return asyncio.run(self._request(path, params, headers or {}))

    async def _request(self, path: str, params: dict, headers: dict) -> dict:
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
            "path": path, "raw_path": path.encode(), "query_string": urlencode(params).encode(),
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
            "client": ("127.0.0.1", 1234), "server": ("127.0.0.1", 80),
        }
        sent = False
        messages = []

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await asyncio.sleep(0)
            return {"type": "http.disconnect"}

        async def send(message):
            messages.append(message)

        await self.app(scope, receive, send)
        start = next(m for m in messages if m["type"] == "http.response.start")
        body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
        try:
            parsed = json.loads(body) if body else None
        except ValueError:
            parsed = None
        head = {k.decode().lower(): v.decode() for k, v in start.get("headers", [])}
        return {"status": start["status"], "json": parsed, "headers": head, "body": body}
