# SimMgr Dashboard User Guide

The SimMgr dashboard is a local React + FastAPI web app for inspecting and operating a SimMgr project.

The backend is FastAPI and serves JSON under `/api/...`. The frontend is a React/TypeScript/Vite app under `simmgr/dashboard/frontend`.

## Launch

Launch the FastAPI server from the active default project:

```bash
python -m simmgr.cli dashboard
```

Or point at a project explicitly:

```bash
python -m simmgr.cli dashboard --project-config /path/to/project_config.yaml --port 8000
```

By default the app binds to `127.0.0.1`, so it is local-only. Add `--launch-browser` if you want a browser to open automatically.

If the React frontend has not been built, the backend shows a small fallback page and the API is still available.

## Frontend Development

When Node is available:

```bash
cd simmgr/dashboard/frontend
npm install
npm run dev
```

The Vite dev server runs on `127.0.0.1:5173` and proxies `/api` to FastAPI on `127.0.0.1:8000`.

For normal local use from one server:

```bash
cd simmgr/dashboard/frontend
npm install
npm run build
cd ../../..
python -m simmgr.cli dashboard
```

FastAPI serves the built static frontend from `simmgr/dashboard/frontend/dist`.

## Pages

The dashboard includes:

- `Overview`: project paths, run/attempt status counts, latest plan, latest manifest, latest resource model, recent failures, command history, and status charts.
- `Runs`: logical run browser with filters, copyable IDs, selected-run detail, params, and attempts.
- `Attempts`: attempt browser with filters, Slurm metadata, resource usage, and selected-attempt detail.
- `Manifests`: immutable manifest records and preview rows.
- `Plans`: plan summaries, selected runs, resource predictions, groups, arrays, submissions, and text previews.
- `Resources`: resource model list, selected model JSON, resource diagnostics, and prediction-quality plots.
- `Logs`: attempt, group, Slurm, and dashboard command logs with safe backend file access.
- `Commands`: safe forms for common SimMgr workflows.
- `Results`: placeholder for optional project-provided result summaries.

## Command Safety

Dashboard actions call the same Python functions used by the CLI. They do not expose arbitrary shell execution.

The following actions are wired:

- Build manifest.
- Ingest latest manifest.
- Collect status.
- Learn resources.
- Export registry.
- Create plans with status, where-expression, and pilot-set controls.
- Submit a selected plan.

Submitting a plan defaults to dry-run mode. A real Slurm submission requires explicit confirmation from the frontend and `confirm=true` at the API layer.

Every dashboard-triggered command is logged to:

```text
logs/dashboard_commands/commands.jsonl
```

The log records command ID, command type, arguments, project config path, start/end timestamps, success/failure, stdout/stderr, and returned result or error message.

## File Safety

The frontend never reads local files directly. The backend exposes only known project files under configured project directories, such as manifests, plans, logs, resource models, registry exports, and outputs.
