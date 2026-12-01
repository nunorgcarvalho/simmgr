# SimMgr

SimMgr is a reusable Python simulation manager for Slurm-based projects. A tool (any program implementing the protocol in `simmgr/tool.py`) splits each study of a sheet into content-addressed nodes; simmgr registers them in a SQLite graph, packs the ready ones into Slurm groups and arrays (chained with `afterany` when asked), creates attempt records on successful submission, collects outcomes, and learns per-kind resource models.

Design: `docs/architecture/integration_design.md` in popstatgensim, section 6. Here: `docs/sheets.md`, `docs/node_directory.md`, `docs/scheduling.md`, `docs/registry_schema_3.md`.

## Quick Start

```bash
python -m simmgr.cli init --project-root /path/to/project
python -m simmgr.cli expand-sheet --project-config /path/to/project/project_config.yaml --sheet sheet.yaml
python -m simmgr.cli plan --chain            # inspect plans/plan_NNN/ before submitting
python -m simmgr.cli submit --plan latest
python -m simmgr.cli collect                 # after jobs finish; moves the frontier
python -m simmgr.cli run --until-done        # or: collect, plan, submit in a loop
python -m simmgr.cli run --local --jobs 4    # or: run the graph here
python -m simmgr.cli export-registry
```

Set `default_project_config` in `global_config.yaml` to omit `--project-config`.

Launch the local dashboard for the active project:

```bash
python -m simmgr.cli dashboard
```

The dashboard is a FastAPI backend plus React/Vite frontend. If the frontend has not been built yet, the server still exposes the JSON API and shows build instructions at `/`.

`docs/user_manual.md` describes the previous flat-run pipeline and is being rewritten; see `docs/dashboard_user_guide.md` for the dashboard (`simmgr dashboard`). The repo also includes `demos/popstat_demo_simulator.py` plus seeded demo projects under `demos/`.
