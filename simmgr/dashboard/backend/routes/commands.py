from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from .... import api
from ..command_runner import command_history, run_command
from ..models import CollectStatusRequest, IngestManifestRequest, PlanJobsRequest, SubmitJobsRequest

router = APIRouter()


@router.get("/commands")
def commands(request: Request):
    return {"rows": command_history(request.app.state.dashboard_context)}


@router.post("/commands/build-manifest")
def build_manifest(request: Request):
    context = request.app.state.dashboard_context
    return run_command(context, "build_manifest", {}, lambda: api.build_manifest(context.project_config_path))


@router.post("/commands/ingest-manifest")
def ingest_manifest(request: Request, body: IngestManifestRequest):
    context = request.app.state.dashboard_context
    args = body.model_dump()
    return run_command(context, "ingest_manifest", args, lambda: api.ingest_manifest(context.project_config_path, body.manifest))


@router.post("/commands/collect-status")
def collect_status(request: Request, body: CollectStatusRequest):
    context = request.app.state.dashboard_context
    args = body.model_dump()
    return run_command(context, "collect_status", args, lambda: api.collect_status(context.project_config_path, plan=body.plan, attempt=body.attempt))


@router.post("/commands/learn-resources")
def learn_resources(request: Request):
    context = request.app.state.dashboard_context
    return run_command(context, "learn_resources", {}, lambda: api.learn_resources(context.project_config_path))


@router.post("/commands/export-registry")
def export_registry(request: Request):
    context = request.app.state.dashboard_context
    return run_command(context, "export_registry", {}, lambda: api.export_registry(context.project_config_path))


@router.post("/commands/plan-jobs")
def plan_jobs(request: Request, body: PlanJobsRequest):
    context = request.app.state.dashboard_context
    args = body.model_dump()
    return run_command(
        context,
        "plan_jobs",
        args,
        lambda: api.plan_jobs(
            context.project_config_path,
            where=body.where,
            status=body.status,
            pilot_set=body.pilot_set,
            resource_model=body.resource_model,
            retry_policy=body.retry_policy,
            generous_resources=body.generous_resources,
            one_run_per_group=body.one_run_per_group,
        ),
    )


@router.post("/commands/submit-jobs")
def submit_jobs(request: Request, body: SubmitJobsRequest):
    if not body.dry_run and not body.confirm:
        raise HTTPException(status_code=400, detail="Real Slurm submission requires confirm=true")
    context = request.app.state.dashboard_context
    args = body.model_dump()
    return run_command(context, "submit_jobs", args, lambda: api.submit_jobs(context.project_config_path, plan=body.plan, dry_run=body.dry_run))
