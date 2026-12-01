# SimMgr Dashboard Specification: React + FastAPI Local Web App

> **Superseded.** This describes the previous dashboard, which now starts with `simmgr dashboard-old`. `simmgr dashboard` runs the new one (`dashboard_design.md`, `dashboard_user_guide.md`). This document is deleted when the new dashboard is accepted.

## 1. Purpose

The SimMgr dashboard is a local web application for monitoring, inspecting, and controlling SimMgr simulation projects.

It should provide a polished browser-based interface over the same project state that is managed by the SimMgr command-line tools. The dashboard should not replace the CLI. It should be an optional GUI layer that makes common workflows easier to inspect and execute.

The dashboard should support:

- viewing project status at a glance;
- browsing logical runs, parameter sets, attempts, manifests, plans, groups, arrays, and resource models;
- inspecting attempt logs, group logs, Slurm logs, and command logs;
- visualizing resource usage and resource prediction quality;
- launching selected SimMgr commands from buttons;
- tracking command execution history;
- previewing plans before submission;
- optionally viewing project-specific result summaries if the project provides them.

The dashboard is intended to run locally, usually on the same login node or workstation from which the user manages Slurm submissions.

---

## 2. High-Level Architecture

Use a full web-app architecture:

```text
React + TypeScript frontend
        ↓ HTTP / JSON API
FastAPI backend
        ↓
SimMgr Python API
        ↓
SQLite registry + project files + Slurm commands
```

Recommended stack:

```text
Frontend:
  React
  TypeScript
  Vite
  Tailwind CSS
  shadcn/ui or equivalent component library
  TanStack Table for large tables
  TanStack Query for API state/cache
  Recharts or Plotly for charts

Backend:
  FastAPI
  Pydantic models
  Uvicorn local server
  SQLite registry access through SimMgr registry layer
  SimMgr Python API calls for commands
```

The app should be launchable with a command such as:

```bash
simmgr dashboard --project-config /path/to/project_config.yaml
```

or, if a default project config exists in the global SimMgr config:

```bash
simmgr dashboard
```

The FastAPI server should serve both:

1. JSON API endpoints under `/api/...`;
2. the built React static frontend.

During development, the React dev server can run separately from FastAPI. For normal use, the frontend should be buildable into static files that FastAPI serves.

---

## 3. Design Principles

### 3.1 Dashboard is a frontend over SimMgr

The dashboard must not duplicate core SimMgr logic.

All meaningful project operations should call functions from the SimMgr Python API, the same functions used by the CLI.

For example:

```text
CLI command:
  simmgr build-manifest --project-config project_config.yaml

Dashboard action:
  POST /api/commands/build-manifest
    -> calls simmgr.api.build_manifest(project_config)
```

This keeps CLI and GUI behavior consistent.

---

### 3.2 Dashboard should read from SQLite, not parse everything itself

The SQLite registry is the canonical source for:

- parameter sets;
- logical runs;
- attempts;
- manifest ingestion records;
- plans, if plan metadata is stored there;
- groups and arrays, if plan metadata is ingested;
- command history, if the dashboard records it in SQLite.

The dashboard may also read text files directly when needed:

- manifest TSVs;
- plan TSVs;
- `plan_summary.txt`;
- `sbatch_commands.sh`;
- attempt JSONL logs;
- group JSONL logs;
- Slurm stdout/stderr logs;
- resource model JSON files.

The backend should expose these through safe API endpoints rather than allowing arbitrary file access from the frontend.

---

### 3.3 Local-only by default

The app is intended for local use.

Default behavior:

```text
host: 127.0.0.1
port: configurable, e.g. 8000 or 8765
```

The dashboard should not expose itself on a public network interface unless the user explicitly requests it.

No authentication is required for the first local-only version, but the backend should print a clear warning if launched on a non-localhost interface.

---

### 3.4 Command actions should be safe and auditable

Button-triggered actions should be restricted to known SimMgr operations.

The dashboard should not provide a free-form shell command box in v1.

Every command launched from the GUI should record:

- command ID;
- command type;
- project config path;
- arguments;
- status;
- start time;
- end time;
- stdout or structured messages;
- stderr or error message;
- resulting manifest ID, plan ID, or resource model ID if relevant.

Command history should be visible in the dashboard.

---

## 4. Suggested Repository Layout

The dashboard can live inside the SimMgr repository.

Suggested structure:

```text
SimMgr/
  simmgr/
    api.py
    cli.py
    dashboard/
      backend/
        app.py
        routes/
          project.py
          overview.py
          registry.py
          manifests.py
          plans.py
          logs.py
          resources.py
          commands.py
          results.py
        models.py
        command_runner.py
        file_access.py
      frontend/
        package.json
        vite.config.ts
        index.html
        src/
          main.tsx
          App.tsx
          api/
            client.ts
            types.ts
          components/
            Layout.tsx
            Sidebar.tsx
            StatCard.tsx
            DataTable.tsx
            ConfirmDialog.tsx
            LogViewer.tsx
            CommandPanel.tsx
          pages/
            OverviewPage.tsx
            RunsPage.tsx
            AttemptsPage.tsx
            ManifestsPage.tsx
            PlansPage.tsx
            ResourcesPage.tsx
            LogsPage.tsx
            CommandsPage.tsx
            ResultsPage.tsx
```

Codex can reorganize this, but the separation should remain:

```text
FastAPI backend: talks to SimMgr, SQLite, files, and Slurm
React frontend: displays UI and calls backend API
```

---

## 5. Backend Responsibilities

The FastAPI backend is responsible for:

1. loading the selected project config;
2. validating paths from the project config;
3. reading the SQLite registry through SimMgr registry APIs;
4. exposing JSON API endpoints;
5. launching safe SimMgr actions;
6. tracking command history;
7. reading logs and plan files safely;
8. serving the built React frontend.

The backend should avoid direct ad hoc SQL scattered across route handlers. Prefer a small service layer or SimMgr API layer such as:

```text
simmgr.api.get_project_summary(...)
simmgr.api.query_runs(...)
simmgr.api.query_attempts(...)
simmgr.api.get_plan_summary(...)
simmgr.api.build_manifest(...)
simmgr.api.ingest_manifest(...)
simmgr.api.plan_jobs(...)
simmgr.api.submit_jobs(...)
simmgr.api.collect_status(...)
simmgr.api.learn_resources(...)
```

---

## 6. Frontend Responsibilities

The React frontend is responsible for:

1. presenting a polished dashboard interface;
2. rendering tables, charts, cards, filters, modals, and logs;
3. calling backend API endpoints;
4. showing command progress and errors;
5. requiring confirmation before potentially expensive or consequential actions;
6. refreshing status after commands complete.

The frontend should not read local files directly. All data access should go through the FastAPI backend.

---

## 7. Main Dashboard Pages

### 7.1 Overview Page

Purpose: show the project status at a glance.

Suggested components:

- project name and project root;
- active project config path;
- SQLite registry path;
- latest manifest ID;
- latest plan ID;
- latest resource model ID;
- total logical runs;
- count by run status;
- total attempts;
- count by attempt status;
- number of pending runs;
- number of failed OOM runs;
- number of failed timeout runs;
- number of failed simulator-error runs;
- number of succeeded runs;
- recent command history;
- recent failed attempts;
- quick-action buttons.

Suggested quick actions:

- Build Manifest;
- Ingest Latest Manifest;
- Plan Pending Runs;
- Collect Status;
- Learn Resources.

Submission should not be a one-click quick action unless guarded by a confirmation modal.

---

### 7.2 Runs Page

Purpose: browse logical runs.

The table should include:

- `run_id`;
- `param_set_id`;
- replicate;
- status;
- attempt count;
- best attempt ID;
- first manifest ID;
- created/updated timestamps;
- selected parameter columns extracted from `params_json`.

Filters should include:

- status;
- manifest ID;
- replicate;
- attempt count;
- simulator version;
- selected parameter values;
- text search over IDs.

The page should allow selecting one or more runs and then optionally:

- open run details;
- view attempts for selected run;
- view params JSON;
- plan selected runs;
- add selected runs to a pilot set, if this is implemented.

Run detail panel should show:

- canonical params JSON;
- all attempts for the run;
- best attempt;
- status history if available;
- links to logs.

---

### 7.3 Attempts Page

Purpose: inspect execution attempts.

The table should include:

- `attempt_id`;
- `run_id`;
- attempt number;
- status;
- plan ID;
- group ID;
- array ID;
- Slurm job ID;
- Slurm array task ID;
- allocated time;
- allocated RAM;
- allocated CPUs;
- elapsed seconds;
- max RSS;
- exit code;
- exit reason;
- attempt log path;
- timestamps.

Filters should include:

- status;
- plan ID;
- Slurm job ID;
- OOM attempts;
- timeout attempts;
- failed attempts only;
- succeeded attempts only;
- resource ranges.

Attempt detail panel should show:

- metadata;
- simulator terminal event;
- SimMgr `attempt_finished` event if present;
- parsed log tail;
- raw JSONL log viewer;
- linked group log;
- linked Slurm log if available.

---

### 7.4 Manifests Page

Purpose: inspect immutable manifests.

The page should show:

- manifest ID;
- creation timestamp;
- number of rows;
- number of unique parameter sets;
- number of unique logical runs;
- simulation set names;
- spec path;
- spec hash;
- whether ingested;
- number of new runs added during ingestion, if tracked.

User actions:

- Build New Manifest;
- Ingest Selected Manifest;
- Preview Manifest Rows;
- Compare two manifests, optional later feature.

---

### 7.5 Plans Page

Purpose: inspect and submit Slurm plans.

The page should show:

- plan ID;
- created time;
- selection criteria;
- number of selected runs;
- number of groups;
- number of arrays;
- resource buckets;
- estimated total runtime;
- submission status;
- associated resource model;
- path to plan directory.

Plan detail view should show:

- `plan_summary.txt` rendered as text;
- `sbatch_commands.sh` rendered as text;
- selected runs table;
- resource predictions table;
- groups table;
- arrays table.

User actions:

- Submit Plan;
- Mark Plan as discarded, optional;
- Recreate Plan from same query, optional;
- Open related attempts after submission.

Submitting a plan must require a confirmation dialog showing:

- plan ID;
- number of jobs/arrays;
- number of runs;
- maximum time request;
- maximum RAM request;
- partition/account.

---

### 7.6 Resources Page

Purpose: inspect resource learning and resource prediction quality.

Suggested plots:

- observed runtime versus predicted runtime;
- observed memory versus predicted memory;
- runtime by key numeric parameter, such as `N`;
- memory by key numeric parameter;
- failure counts by resource bucket;
- OOM attempts by allocated RAM;
- timeout attempts by allocated time;
- model residuals over time.

Suggested tables:

- resource model list;
- coefficients of selected model;
- training attempt count;
- feature list;
- recent predictions from selected plan.

User actions:

- Learn New Resource Model;
- View Resource Model JSON;
- Plan using selected resource model.

---

### 7.7 Logs Page

Purpose: inspect text logs.

The user should be able to select or search by:

- attempt ID;
- run ID;
- group ID;
- Slurm job ID;
- plan ID.

The log viewer should support:

- raw JSONL view;
- parsed event table view;
- tail last N lines;
- filter by event type;
- copy selected lines;
- show malformed JSON lines if any.

Log files to support:

- attempt JSONL logs;
- group JSONL logs;
- Slurm stdout;
- Slurm stderr;
- dashboard command logs.

The backend should expose only files that are inside known project directories from `project_config.yaml`.

---

### 7.8 Commands Page

Purpose: provide a GUI command center and command history.

Commands to support:

- Build Manifest;
- Ingest Manifest;
- Query Runs;
- Plan Jobs;
- Submit Plan;
- Collect Status;
- Learn Resources;
- Export Registry;
- Open/refresh dashboard data.

Each command should have:

- structured form inputs;
- validation before execution;
- confirmation step for submission or large actions;
- command status display;
- captured output;
- link to resulting manifest, plan, or model.

Command statuses:

```text
queued
running
succeeded
failed
cancelled
```

For v1, commands can run synchronously if they are quick. However, the dashboard should be designed so commands can later run asynchronously.

A simple background worker or subprocess wrapper is acceptable for longer commands.

---

### 7.9 Results Page, Optional

Core SimMgr does not know how to summarize project-specific scientific results.

The dashboard may support an optional Results page if the project provides a result summary file or a project-specific summarizer.

Possible configuration:

```yaml
results_dashboard:
  summary_table: outputs/summary_results.tsv
  enabled: true
```

The Results page should be optional and generic:

- load user-specified TSV/CSV/JSONL summary files;
- show interactive tables;
- allow simple plots;
- link rows back to `run_id` and `attempt_id` when columns are present.

Do not make project-specific result summarization part of core dashboard v1.

---

## 8. Backend API Sketch

The exact endpoints are flexible, but the backend should expose a clean JSON API.

Suggested endpoints:

```text
GET  /api/project
GET  /api/overview

GET  /api/runs
GET  /api/runs/{run_id}
GET  /api/runs/{run_id}/attempts

GET  /api/attempts
GET  /api/attempts/{attempt_id}
GET  /api/attempts/{attempt_id}/log

GET  /api/manifests
GET  /api/manifests/{manifest_id}
GET  /api/manifests/{manifest_id}/rows

GET  /api/plans
GET  /api/plans/{plan_id}
GET  /api/plans/{plan_id}/summary
GET  /api/plans/{plan_id}/sbatch
GET  /api/plans/{plan_id}/groups
GET  /api/plans/{plan_id}/arrays
GET  /api/plans/{plan_id}/resource-predictions

GET  /api/resources/models
GET  /api/resources/models/{resource_model_id}
GET  /api/resources/diagnostics

GET  /api/logs/attempts/{attempt_id}
GET  /api/logs/groups/{group_id}
GET  /api/logs/slurm/{slurm_job_id}

GET  /api/commands
GET  /api/commands/{command_id}
POST /api/commands/build-manifest
POST /api/commands/ingest-manifest
POST /api/commands/plan-jobs
POST /api/commands/submit-jobs
POST /api/commands/collect-status
POST /api/commands/learn-resources
POST /api/commands/export-registry
```

API responses should be JSON. Large tables should support pagination, filtering, and sorting where practical.

---

## 9. SQLite Interaction

The backend should use the SimMgr registry layer to read from SQLite.

Do not let frontend code construct SQL.

Preferred flow:

```text
React filter controls
  -> send structured filter object to FastAPI
  -> FastAPI validates filter
  -> SimMgr registry layer converts to SQL or Python query
  -> SQLite query returns rows
  -> FastAPI returns JSON
```

Filters should initially support common fields rather than arbitrary SQL.

Examples:

```json
{
  "status": ["pending", "failed_oom"],
  "replicate_min": 1,
  "replicate_max": 10,
  "params": {
    "N": {"gte": 100000},
    "h2": {"eq": 0.2}
  }
}
```

---

## 10. Command Execution Model

### 10.1 Use SimMgr API, not shell commands when possible

Preferred:

```text
FastAPI route
  -> command runner
  -> simmgr.api.function(...)
```

Acceptable fallback:

```text
FastAPI route
  -> subprocess call to `simmgr ...`
```

The API approach is preferred because it avoids parsing CLI output and reduces quoting/path issues.

---

### 10.2 Command history

Every GUI-launched command should create a command record.

Suggested fields:

```text
command_id
command_type
status
project_config_path
arguments_json
started_at
ended_at
stdout_path or stdout_text
stderr_path or stderr_text
result_json
created_manifest_id
created_plan_id
created_resource_model_id
error_message
```

This can be stored in the SQLite registry or in a dashboard-specific SQLite table/file.

---

### 10.3 Blocking versus background commands

For v1, commands can be synchronous if implementation is simpler.

However, the frontend should be structured as if commands may be long-running:

- after user clicks a command, create command record;
- display running state;
- poll `/api/commands/{command_id}`;
- refresh relevant pages when command succeeds.

This will allow later migration to background execution without redesigning the UI.

---

### 10.4 Confirmation requirements

Require explicit confirmation for:

- submitting a plan to Slurm;
- retrying many failed jobs;
- marking runs excluded;
- deleting or discarding anything, if such actions exist;
- actions affecting more than a configurable threshold of runs.

The confirmation dialog should summarize the scope of the operation.

---

## 11. File Access and Safety

The backend should only expose files under project directories declared in `project_config.yaml`, such as:

- manifests directory;
- plans directory;
- logs directory;
- resource models directory;
- outputs directory, if result display is enabled.

Do not implement arbitrary path reads from user-provided frontend paths.

For log and text-file endpoints, validate that the resolved path is inside the project root or another explicitly allowed project path.

---

## 12. UI Style Goals

The dashboard should feel like a proper local web application, not just a notebook or minimal data app.

Recommended UI style:

- persistent sidebar navigation;
- top project/status bar;
- cards for summary statistics;
- responsive grid layout;
- searchable/sortable/filterable data tables;
- detail drawers or modal panels;
- confirmation dialogs;
- toast notifications for command status;
- syntax-highlighted or monospace log viewers;
- consistent spacing and typography.

Suggested navigation:

```text
Overview
Runs
Attempts
Manifests
Plans
Resources
Logs
Commands
Results, optional
Settings, optional
```

---

## 13. Development and Build Modes

### 13.1 Development mode

During development:

```text
FastAPI backend on localhost:8000
Vite dev server on localhost:5173
React calls FastAPI through proxy or configured API base URL
```

### 13.2 Production/local-use mode

For normal local use:

1. build React frontend with Vite;
2. place static assets in a dashboard build directory;
3. FastAPI serves the static frontend and API from one local server.

User launches:

```bash
simmgr dashboard --project-config /path/to/project_config.yaml
```

Browser opens at something like:

```text
http://127.0.0.1:8765
```

---

## 14. Suggested Implementation Phases

### Phase 1: Read-only dashboard

Implement:

- launch command;
- FastAPI backend;
- React frontend shell;
- Overview page;
- Runs page;
- Attempts page;
- basic log viewer;
- SQLite registry reads.

No command buttons yet, or only harmless refresh/export buttons.

---

### Phase 2: Planning and file inspection

Implement:

- Manifests page;
- Plans page;
- Resource Models page;
- plan summary viewer;
- sbatch command viewer;
- resource diagnostics plots.

---

### Phase 3: Safe command execution

Add GUI buttons for:

- Build Manifest;
- Ingest Manifest;
- Collect Status;
- Learn Resources;
- Export Registry.

Add command history.

---

### Phase 4: Planning from GUI

Add forms for:

- plan pending runs;
- plan failed OOM runs;
- plan failed timeout runs;
- plan pilot set;
- plan selected runs from table.

Show resulting plan immediately after creation.

---

### Phase 5: Slurm submission from GUI

Add:

- Submit Plan button;
- confirmation dialog;
- display returned Slurm IDs;
- link submitted plan to attempts;
- refresh attempt/run status after submission.

This phase should be implemented cautiously.

---

## 15. Out of Scope for v1

Do not require these for the first implementation:

- multi-user authentication;
- remote deployment;
- editing simulation specs inside the browser;
- arbitrary SQL editor;
- arbitrary shell command execution;
- project-specific result summarization logic;
- real-time websocket updates;
- cancellation of running Slurm jobs;
- direct modification of SQLite rows from the UI;
- complex permissions system.

These can be considered later.

---

## 16. Summary

The SimMgr dashboard should be a local React + FastAPI web application.

Core idea:

```text
React provides a polished website-like interface.
FastAPI provides a safe local JSON API.
SimMgr Python API performs real operations.
SQLite registry provides structured project state.
Text files remain available for manifests, plans, logs, and resource models.
```

The first useful version should be read-only and focused on monitoring. Later versions can add command buttons, planning forms, and carefully guarded Slurm submission.
