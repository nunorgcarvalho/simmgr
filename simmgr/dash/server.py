"""The dashboard's HTTP server: thin FastAPI routes over the data layer (design 7.4, 7.5).

Every route is ``GET`` and changes nothing. The server binds to ``127.0.0.1``, which on a shared
compute node is reachable by every user of the node, so it makes a random token at launch and
requires it on every route: as ``?token=`` (which also sets a cookie, so the page needs it only on
its first address), an ``Authorization: Bearer`` header, or the cookie. Every JSON response has an
ETag, and a request whose ``If-None-Match`` matches gets ``304`` with no body.

Errors are ``{"error": {"code", "message"}}``: 400 for a bad request (filter, dimension, sort,
stream), 401 without the token, 403 for a file outside the project, 404 for an unknown project,
study, node, attempt, plan or log, 409 for a project that cannot be read.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, Request

from ..selection import SelectionError
from . import detail, overview, tree
from .detail import NotFound
from .files import Refused
from .projects import ProjectUnreadable, Projects
from .resources import resources as resources_view
from .slurmwatch import SlurmWatch
from .where import Evaluator

COOKIE = "simmgr_dash_token"
WEB_DIR = Path(__file__).resolve().parent / "web"


def _error(status: int, code: str, message: str):
    from fastapi.responses import JSONResponse

    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def _json_response(request, payload: Any):
    from fastapi.responses import JSONResponse, Response

    body = json.dumps(payload, separators=(",", ":"), default=str).encode()
    etag = '"' + hashlib.sha1(body).hexdigest()[:20] + '"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    response = JSONResponse(content=None, headers={"ETag": etag, "Cache-Control": "no-cache"})
    response.body = body
    response.headers["content-length"] = str(len(body))
    return response


def create_app(projects: Projects, token: str | None = None, slurm: SlurmWatch | None = None):
    """The FastAPI application over ``projects``. ``token`` defaults to a fresh random one
    (``app.state.token``); ``slurm`` defaults to the projects' shared cache."""
    token = token or secrets.token_urlsafe(24)
    slurm = slurm if slurm is not None else projects.slurm
    app = FastAPI(title="simmgr dashboard", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.token = token
    app.state.projects = projects
    app.state.slurm = slurm

    @app.middleware("http")
    async def require_token(request: Request, call_next):
        given = request.query_params.get("token")
        from_query = given is not None
        if given is None:
            header = request.headers.get("authorization", "")
            if header.lower().startswith("bearer "):
                given = header[7:].strip()
        if given is None:
            given = request.cookies.get(COOKIE)
        if not given or not hmac.compare_digest(given.encode(), token.encode()):
            return _error(401, "unauthorized", "this server needs its access token (?token=... on the first visit)")
        response = await call_next(request)
        if from_query:
            response.set_cookie(COOKIE, token, httponly=True, samesite="strict")
        return response

    def project_route(handler: Callable[..., Any]):
        """Run a project handler with the error mapping; add the freshness fields."""
        def run(request: Request, pid: str, *args, **kwargs):
            try:
                project = projects.get(pid)
            except KeyError:
                return _error(404, "not_found", f"no project {pid!r}")
            try:
                view = project.view()
                body = handler(project, view, *args, **kwargs)
                return _json_response(request, {**project.freshness(), **body})
            except ProjectUnreadable as exc:
                return _error(409, "unreadable", str(exc))
            except NotFound as exc:
                return _error(404, "not_found", str(exc.args[0] if exc.args else exc))
            except Refused as exc:
                return _error(403, "refused", str(exc))
            except (SelectionError, tree.TreeError, ValueError) as exc:
                return _error(400, "bad_request", str(exc))
        return run

    @app.get("/api/projects")
    def api_projects(request: Request):
        return _json_response(request, overview.projects_page(projects, slurm))

    @app.get("/api/queue")
    def api_queue(request: Request):
        return _json_response(request, overview.queue_page(projects, slurm))

    @app.get("/api/problems")
    def api_all_problems(request: Request):
        return _json_response(request, overview.all_problems(projects, slurm))

    @app.get("/api/find")
    def api_find(request: Request, q: str = ""):
        return _json_response(request, overview.find(projects, q))

    @app.get("/api/changed")
    def api_changed(request: Request, since: str | None = None):
        """Which projects changed since the client's last answer. ``since`` is the ``fingerprints``
        map of that answer, as JSON; without it nothing is reported as changed (a first poll)."""
        prints = {}
        for p in projects:
            try:
                prints[p.id] = p.fingerprint()
            except ProjectUnreadable:
                continue
        before: dict[str, Any] | None = None
        if since:
            try:
                before = json.loads(since)
            except ValueError:
                return _error(400, "bad_request", "since must be the fingerprints map of an earlier answer, as JSON")
            if not isinstance(before, dict):
                return _error(400, "bad_request", "since must be a JSON object {project: fingerprint}")
        changed = sorted(pid for pid, fp in prints.items() if before is not None and before.get(pid) != fp)
        if before is not None:
            changed += sorted(pid for pid in before if pid not in prints)
        return _json_response(request, {"now": overview.now_iso(), "since": since, "changed": changed,
                                        "fingerprints": prints})

    @app.get("/api/refresh")
    def api_refresh(request: Request):
        """Ask Slurm now (every query of the fixed list), at most once per 10 seconds, and recompute
        the overlays on the next request. Reads only; changes nothing in a project or on Slurm."""
        ran = slurm.refresh(force=True) if slurm is not None else []
        for p in projects:
            p.expire_overlay()
        return _json_response(request, {
            "now": overview.now_iso(), "ran": ran, "available": slurm is not None,
            "next_allowed_in_seconds": round(slurm.next_force_in(), 1) if slurm is not None else 0.0,
            "slurm_as_of": slurm.queue()["as_of"] if slurm is not None else None})

    @app.get("/api/p/{pid}/summary")
    def api_summary(request: Request, pid: str):
        return project_route(lambda p, v: overview.summary(p, v, slurm))(request, pid)

    @app.get("/api/p/{pid}/tree")
    def api_tree(request: Request, pid: str, by: str | None = None, hierarchy: str | None = None, unit: str | None = None,
                 where: str | None = None, path: str | None = None, sort: str | None = None, offset: int = 0,
                 limit: int = tree.DEFAULT_LIMIT):
        def handler(project, view):
            card = project.card()
            hier, default = overview.hierarchies(card)
            chosen = next((h for h in hier if h["name"] == (hierarchy or default)), None)
            if hierarchy and chosen is None:
                raise tree.TreeError(f"no hierarchy {hierarchy!r}")
            levels = [b.strip() for b in by.split(",") if b.strip()] if by else (chosen or hier[0])["by"]
            chosen_unit = unit or ((chosen or {}).get("unit") if not by else None) or "node"
            try:
                keys = json.loads(path) if path else []
            except ValueError as exc:
                raise tree.TreeError(f"path must be a JSON array: {exc}") from None
            if not isinstance(keys, list):
                raise tree.TreeError("path must be a JSON array")
            return tree.level(view, by=levels, unit=chosen_unit, where=where or None, path=keys, sort=sort,
                              offset=offset, limit=limit, config_path=project.config_path,
                              link_templates={str(k): str(v) for k, v in (card.get("link_templates") or {}).items()},
                              evaluator=Evaluator(view, project.nodes_dir), unit_cache=project.unit_cache)
        return project_route(handler)(request, pid)

    @app.get("/api/p/{pid}/dimensions")
    def api_dimensions(request: Request, pid: str):
        return project_route(lambda p, v: tree.dimensions(v, overview.hierarchies(p.card())[0]))(request, pid)

    @app.get("/api/p/{pid}/study/{sid}")
    def api_study(request: Request, pid: str, sid: str):
        return project_route(lambda p, v: detail.study(p, v, sid))(request, pid)

    @app.get("/api/p/{pid}/node/{nid}")
    def api_node(request: Request, pid: str, nid: str):
        return project_route(lambda p, v: detail.node(p, v, nid, slurm))(request, pid)

    @app.get("/api/p/{pid}/attempt/{aid}")
    def api_attempt(request: Request, pid: str, aid: str):
        return project_route(lambda p, v: detail.attempt(p, v, aid))(request, pid)

    @app.get("/api/p/{pid}/log")
    def api_log(request: Request, pid: str, attempt: str, stream: str = "err", tail: int = 200):
        return project_route(lambda p, v: detail.log(p, v, attempt, stream, tail))(request, pid)

    @app.get("/api/p/{pid}/plans")
    def api_plans(request: Request, pid: str):
        return project_route(lambda p, v: detail.plans(v))(request, pid)

    @app.get("/api/p/{pid}/plan/{plan_id}")
    def api_plan(request: Request, pid: str, plan_id: str):
        return project_route(lambda p, v: detail.plan(p, v, plan_id, slurm))(request, pid)

    @app.get("/api/p/{pid}/plan/{plan_id}/array/{array_id}")
    def api_plan_array(request: Request, pid: str, plan_id: str, array_id: str):
        return project_route(lambda p, v: detail.plan_array(p, v, plan_id, array_id, slurm))(request, pid)

    @app.get("/api/p/{pid}/graph")
    def api_graph(request: Request, pid: str, where: str | None = None, limit: int = detail.GRAPH_LIMIT):
        return project_route(lambda p, v: detail.graph(p, v, where, min(limit, detail.GRAPH_LIMIT)))(request, pid)

    @app.get("/api/p/{pid}/resources")
    def api_resources(request: Request, pid: str):
        return project_route(resources_view)(request, pid)

    @app.get("/api/p/{pid}/results")
    def api_results(request: Request, pid: str, by: str | None = None, where: str | None = None):
        return project_route(lambda p, v: overview.results(p, v, by or None, where or None))(request, pid)

    @app.get("/api/p/{pid}/problems")
    def api_problems(request: Request, pid: str):
        def handler(project, view):
            return {"generated_at": overview.now_iso(), "problems": overview.problems_of(project, view, slurm)}
        return project_route(handler)(request, pid)

    if (WEB_DIR / "index.html").is_file():
        from fastapi.staticfiles import StaticFiles

        app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")

    return app


def serve(projects: Projects, host: str = "127.0.0.1", port: int = 8765, token: str | None = None) -> None:
    """Run the server (blocking) and print the address with its token."""
    import socket

    import uvicorn

    with socket.socket() as probe:  # say plainly when the port is taken, before uvicorn does
        try:
            probe.bind((host, port))
        except OSError as exc:
            raise SystemExit(f"simmgr dashboard: cannot listen on {host}:{port} ({exc.strerror}); "
                             f"choose another port with --port") from None
    app = create_app(projects, token)
    print(f"simmgr dashboard: http://{host}:{port}/?token={app.state.token}", flush=True)
    print(f"  {len(projects.by_id)} project(s): " + (", ".join(projects.by_id) or "none") + ". "
          f"From a laptop: forward port {port} in VS Code's Ports panel, then open "
          f"http://localhost:{port}/?token=... (the forwarded address, with this token). Stop with Ctrl-C.",
          flush=True)
    uvicorn.run(app, host=host, port=port, log_level="warning")
