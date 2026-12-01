from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from ....config import configured_path
from ....dashboard_data import plan_file_text, plan_rows
from ....tsv import read_tsv

router = APIRouter()


@router.get("/plans")
def plans(request: Request):
    return {"rows": plan_rows(request.app.state.dashboard_context.config)}


@router.get("/plans/{plan_id}")
def plan_detail(request: Request, plan_id: str):
    matches = [row for row in plan_rows(request.app.state.dashboard_context.config) if row["plan_id"] == plan_id]
    if not matches:
        raise HTTPException(status_code=404, detail=f"Plan not found: {plan_id}")
    return matches[0]


@router.get("/plans/{plan_id}/file/{file_name}")
def plan_file(request: Request, plan_id: str, file_name: str):
    try:
        return {"text": plan_file_text(request.app.state.dashboard_context.config, plan_id, file_name)}
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/plans/{plan_id}/table/{table_name}")
def plan_table(request: Request, plan_id: str, table_name: str):
    allowed = {
        "selected_nodes": "selected_nodes.tsv",
        "skipped_nodes": "skipped_nodes.tsv",
        "resource_predictions": "resource_predictions.tsv",
        "resource_assessment": "resource_assessment.tsv",
        "groups": "groups.tsv",
        "arrays": "arrays.tsv",
        "submission": "submission.tsv",
    }
    if table_name not in allowed:
        raise HTTPException(status_code=404, detail=f"Unsupported plan table: {table_name}")
    path = configured_path(request.app.state.dashboard_context.config, "plans_dir") / plan_id / allowed[table_name]
    return {"rows": read_tsv(path) if path.exists() else []}
