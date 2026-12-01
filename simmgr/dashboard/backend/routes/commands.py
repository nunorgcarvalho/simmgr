from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from .... import api
from ....config import load_project_config
from ....frontier import Selection
from ..command_runner import command_history, run_command
from ..models import CollectStatusRequest, PlanJobsRequest, SubmitJobsRequest

router = APIRouter()


@router.get("/commands")
def commands(request: Request):
    return {"rows": command_history(request.app.state.dashboard_context)}


@router.post("/commands/collect")
def collect(request: Request, body: CollectStatusRequest):
    context = request.app.state.dashboard_context
    args = body.model_dump()
    return run_command(context, "collect", args, lambda: api.collect(load_project_config(context.project_config_path), plan=body.plan))


@router.post("/commands/learn-resources")
def learn_resources(request: Request):
    context = request.app.state.dashboard_context
    return run_command(context, "learn_resources", {}, lambda: api.learn_resources_by_kind(context.project_config_path))


@router.post("/commands/export-registry")
def export_registry(request: Request):
    context = request.app.state.dashboard_context
    return run_command(context, "export_registry", {}, lambda: api.export_registry(context.project_config_path))


@router.post("/commands/plan")
def plan(request: Request, body: PlanJobsRequest):
    context = request.app.state.dashboard_context
    args = body.model_dump()

    def make():
        result = api.make_plan(
            load_project_config(context.project_config_path),
            Selection(kinds=tuple(body.kinds or ())),
            chain=body.chain,
            resource_model=body.resource_model,
            retry_policy=body.retry_policy,
            one_node_per_group=body.one_node_per_group,
        )
        return result.plan_dir

    return run_command(context, "plan", args, make)


@router.post("/commands/submit")
def submit(request: Request, body: SubmitJobsRequest):
    if not body.dry_run and not body.confirm:
        raise HTTPException(status_code=400, detail="Real Slurm submission requires confirm=true")
    context = request.app.state.dashboard_context
    args = body.model_dump()
    return run_command(
        context, "submit", args,
        lambda: api.submit_plan(load_project_config(context.project_config_path), plan=body.plan, dry_run=body.dry_run).job_ids,
    )
