from __future__ import annotations

from fastapi import APIRouter, Request

from ....config import registry_path

router = APIRouter()


@router.get("/project")
def project(request: Request):
    context = request.app.state.dashboard_context
    config = context.config
    return {
        "project_name": config.get("project_name", ""),
        "project_root": config.get("project_root", ""),
        "project_config_path": config.get("_project_config_path", ""),
        "registry_path": str(registry_path(config)),
        "slurm": config.get("slurm", {}),
        "resources": config.get("resources", {}),
        "paths": config.get("paths", {}),
    }
