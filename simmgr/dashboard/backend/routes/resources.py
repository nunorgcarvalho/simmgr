from __future__ import annotations

from fastapi import APIRouter, Request

from ....dashboard_data import resource_assessment_rows, resource_model_detail, resource_model_rows

router = APIRouter()


@router.get("/resources/models")
def models(request: Request):
    return {"rows": resource_model_rows(request.app.state.dashboard_context.config)}


@router.get("/resources/models/{resource_model_id}")
def model_detail(request: Request, resource_model_id: str):
    return resource_model_detail(request.app.state.dashboard_context.config, resource_model_id)


@router.get("/resources/diagnostics")
def diagnostics(request: Request):
    return {"rows": resource_assessment_rows(request.app.state.dashboard_context.config)}
