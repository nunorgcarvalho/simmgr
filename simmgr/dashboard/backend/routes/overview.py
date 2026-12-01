from __future__ import annotations

from fastapi import APIRouter, Request

from .... import status as st
from ....dashboard_data import attempt_rows, dashboard_command_rows, overview

router = APIRouter()


@router.get("/overview")
def get_overview(request: Request):
    context = request.app.state.dashboard_context
    config = context.config
    data = overview(config)
    attempts = attempt_rows(config)
    failed = [row for row in attempts if row.get("status") in st.FAILED]
    data["recent_failed_attempts"] = failed[-10:][::-1]
    data["recent_commands"] = dashboard_command_rows(config)[-10:][::-1]
    return data
