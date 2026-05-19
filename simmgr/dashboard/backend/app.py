from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from .context import DashboardContext
from .routes import commands, docs, logs, manifests, overview, plans, project, registry, resources


def create_app(project_config: str | Path | None = None, global_config: str | Path | None = None) -> FastAPI:
    context = DashboardContext(project_config=project_config, global_config=global_config)
    app = FastAPI(title="SimMgr Dashboard API")
    app.state.dashboard_context = context
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    api_app = FastAPI(title="SimMgr Dashboard JSON API")
    for router in [
        project.router,
        overview.router,
        registry.router,
        manifests.router,
        plans.router,
        resources.router,
        logs.router,
        commands.router,
        docs.router,
    ]:
        api_app.include_router(router)
    api_app.state.dashboard_context = context
    app.mount("/api", api_app)
    dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    if dist.exists():
        app.mount("/", NoCacheStaticFiles(directory=dist, html=True), name="frontend")
    else:
        app.get("/", response_class=HTMLResponse)(_missing_frontend_page)
    return app


class NoCacheStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response


def launch_dashboard(
    project_config: str | Path | None = None,
    global_config: str | Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8000,
    launch_browser: bool = False,
) -> None:
    import webbrowser

    import uvicorn

    if host not in {"127.0.0.1", "localhost"}:
        print(f"WARNING: SimMgr dashboard is intended for local use. Binding to non-local host: {host}")
    url = f"http://{host}:{port}"
    if launch_browser:
        webbrowser.open(url)
    uvicorn.run(create_app(project_config, global_config), host=host, port=port)


def _missing_frontend_page() -> str:
    return """
    <!doctype html>
    <html>
      <head>
        <title>SimMgr Dashboard</title>
        <style>
          body { margin: 0; font-family: ui-sans-serif, system-ui; background: #0f1f26; color: #f4efe1; }
          main { max-width: 920px; margin: 10vh auto; padding: 42px; background: #182d35; border: 1px solid #36535c; border-radius: 26px; }
          code, pre { background: #091217; color: #a7f3d0; border-radius: 10px; padding: 3px 7px; }
          a { color: #facc15; }
        </style>
      </head>
      <body>
        <main>
          <h1>SimMgr Dashboard API is running</h1>
          <p>The React frontend has not been built yet, so FastAPI is showing this fallback page.</p>
          <p>Build the frontend with:</p>
          <pre>cd simmgr/dashboard/frontend
npm install
npm run build</pre>
          <p>During frontend development, run Vite on <code>localhost:5173</code>; API endpoints are available under <a href="/api/overview">/api</a>.</p>
        </main>
      </body>
    </html>
    """
