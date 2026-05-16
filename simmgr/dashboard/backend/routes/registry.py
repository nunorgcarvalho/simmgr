from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from ..models import AttemptFilters, RunFilters
from ..services import filtered_attempts, filtered_runs, single_attempt, single_run

router = APIRouter()


@router.get("/runs")
def runs(
    request: Request,
    status: str | None = None,
    manifest_id: str | None = None,
    replicate_min: int | None = None,
    replicate_max: int | None = None,
    search: str | None = None,
    limit: int = 500,
    offset: int = 0,
):
    filters = RunFilters(
        status=status.split(",") if status else None,
        manifest_id=manifest_id,
        replicate_min=replicate_min,
        replicate_max=replicate_max,
        search=search,
        limit=limit,
        offset=offset,
    )
    return filtered_runs(request.app.state.dashboard_context.config, filters)


@router.get("/runs/{run_id}")
def run_detail(request: Request, run_id: str):
    try:
        return single_run(request.app.state.dashboard_context.config, run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Run not found: {run_id}") from None


@router.get("/runs/{run_id}/attempts")
def run_attempts(request: Request, run_id: str):
    try:
        return {"rows": single_run(request.app.state.dashboard_context.config, run_id)["attempts"]}
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Run not found: {run_id}") from None


@router.get("/attempts")
def attempts(
    request: Request,
    status: str | None = None,
    plan_id: str | None = None,
    failed_only: bool = False,
    succeeded_only: bool = False,
    search: str | None = None,
    limit: int = 500,
    offset: int = 0,
):
    filters = AttemptFilters(
        status=status.split(",") if status else None,
        plan_id=plan_id,
        failed_only=failed_only,
        succeeded_only=succeeded_only,
        search=search,
        limit=limit,
        offset=offset,
    )
    return filtered_attempts(request.app.state.dashboard_context.config, filters)


@router.get("/attempts/{attempt_id}")
def attempt_detail(request: Request, attempt_id: str):
    try:
        return single_attempt(request.app.state.dashboard_context.config, attempt_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Attempt not found: {attempt_id}") from None
