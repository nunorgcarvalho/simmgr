"""Serve the dashboard's interface on fixtures, for the interface tests and for looking at it.

The page (``simmgr/dash/web``) is served at ``/``; ``/api/...`` answers from the fixture files
(D2's ``tests/dash/fixtures`` and this directory's ``fixtures``), looked up by the same request
key the static export uses: the route, then the query sorted by name and URL-encoded. A request
with no fixture gets the 404 error fixture. ``/api/changed`` always answers "nothing changed".
Nothing here reads a project or Slurm.

    python tests/dash/web/fixture_server.py [--port 8765]

Every request is appended to ``--log`` (one JSON line each) so a test can check that the page
asked for nothing but its own files and the API.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
WEB = ROOT / "simmgr" / "dash" / "web"
FIXTURE_DIRS = [ROOT / "tests" / "dash" / "fixtures", HERE / "fixtures"]


def request_key(raw: str) -> str:
    parts = urlsplit(raw)
    q = sorted((k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False) if v != "")
    return parts.path + ("?" + urlencode(q) if q else "")


def load_index() -> tuple[dict[str, Path], dict[str, Path]]:
    responses: dict[str, Path] = {}
    errors: dict[str, Path] = {}
    for d in FIXTURE_DIRS:
        idx = d / "index.json"
        if not idx.exists():
            continue
        data = json.loads(idx.read_text())
        for k, entry in data.get("responses", {}).items():
            responses[request_key(k)] = d / entry["file"]
        for code, fname in data.get("errors", {}).items():
            errors[code] = d / fname
    return responses, errors


def make_handler(responses: dict[str, Path], errors: dict[str, Path], log_path: Path | None):
    changed = next((p for k, p in responses.items() if k.startswith("/api/changed")), None)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # quiet; requests go to the JSON log
            pass

        def _record(self, status: int) -> None:
            if log_path:
                with log_path.open("a") as f:
                    f.write(json.dumps({"path": self.path, "status": status}) + "\n")

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            self._record(status)

        def do_GET(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            if path.startswith("/api/"):
                k = request_key(self.path)
                f = responses.get(k)
                if f is None and path == "/api/changed":
                    f = changed
                if f is None:
                    body = errors["404"].read_bytes() if "404" in errors else b'{"error":{"code":"not_found","message":"no fixture"}}'
                    return self._send(404, body, "application/json")
                return self._send(200, f.read_bytes(), "application/json")
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            target = (WEB / rel).resolve()
            if WEB not in target.parents or not target.is_file():
                return self._send(404, b"not found", "text/plain")
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            return self._send(200, target.read_bytes(), ctype)

    return Handler


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--log", type=Path, default=None, help="append each request as a JSON line")
    args = ap.parse_args(argv)
    responses, errors = load_index()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(responses, errors, args.log))
    print(f"http://127.0.0.1:{srv.server_address[1]}/  ({len(responses)} fixtures)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
