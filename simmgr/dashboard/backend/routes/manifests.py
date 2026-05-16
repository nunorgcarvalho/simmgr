from __future__ import annotations

from fastapi import APIRouter, Request

from ....dashboard_data import manifest_preview, manifest_rows

router = APIRouter()


@router.get("/manifests")
def manifests(request: Request):
    return {"rows": manifest_rows(request.app.state.dashboard_context.config)}


@router.get("/manifests/{manifest_id}")
def manifest(request: Request, manifest_id: str):
    rows = [row for row in manifest_rows(request.app.state.dashboard_context.config) if row["manifest_id"] == manifest_id]
    return rows[0] if rows else {}


@router.get("/manifests/{manifest_id}/rows")
def manifest_rows_preview(request: Request, manifest_id: str, limit: int = 200):
    return {"rows": manifest_preview(request.app.state.dashboard_context.config, manifest_id, max_rows=limit)}
