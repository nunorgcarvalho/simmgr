from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse

from ....dashboard_data import list_log_files, pretty_jsonl, read_text_file
from ..context import ensure_allowed_path
from ..models import LogReadRequest

router = APIRouter()


@router.get("/logs")
def logs(request: Request, search: str = ""):
    return {"rows": list_log_files(request.app.state.dashboard_context.config, search)}


@router.post("/logs/read")
def read_log(request: Request, body: LogReadRequest):
    context = request.app.state.dashboard_context
    try:
        path = ensure_allowed_path(context, body.path)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if body.pretty_jsonl:
        text = pretty_jsonl(path, max_lines=body.max_lines, tail=body.tail)
    else:
        text = read_text_file(path, max_lines=body.max_lines, tail=body.tail)
    return {"path": str(path), "text": text}


@router.get("/logs/open", response_class=PlainTextResponse)
def open_log(request: Request, path: str):
    context = request.app.state.dashboard_context
    try:
        allowed = ensure_allowed_path(context, path)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return PlainTextResponse(allowed.read_text(encoding="utf-8", errors="replace"))
