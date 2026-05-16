from __future__ import annotations

import contextlib
import io
import json
import uuid
from pathlib import Path
from typing import Any, Callable

from ...logging_utils import append_jsonl, read_jsonl
from ...time_utils import utc_now
from .context import DashboardContext
from .models import CommandRecord


def command_log_path(context: DashboardContext) -> Path:
    config = context.config
    path = Path(config["project_root"]) / config["paths"]["logs_dir"] / "dashboard_commands" / "commands.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def run_command(
    context: DashboardContext,
    command_type: str,
    arguments: dict[str, Any],
    callback: Callable[[], Any],
) -> CommandRecord:
    command_id = f"cmd_{uuid.uuid4().hex[:16]}"
    started_at = utc_now()
    stdout = io.StringIO()
    stderr = io.StringIO()
    record: dict[str, Any] = {
        "event": "dashboard_command",
        "command_id": command_id,
        "command_type": command_type,
        "status": "running",
        "project_config_path": context.project_config_path,
        "arguments": arguments,
        "started_at": started_at,
        "stdout": "",
        "stderr": "",
        "result": None,
        "error_message": "",
    }
    append_jsonl(command_log_path(context), record)
    try:
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = callback()
        record.update({"status": "succeeded", "result": _json_safe(result)})
    except SystemExit as exc:
        record.update({"status": "failed", "error_message": str(exc)})
    except Exception as exc:
        record.update({"status": "failed", "error_message": f"{type(exc).__name__}: {exc}"})
    record.update({"ended_at": utc_now(), "stdout": stdout.getvalue(), "stderr": stderr.getvalue()})
    append_jsonl(command_log_path(context), record)
    return CommandRecord(**{key: value for key, value in record.items() if key != "event"})


def command_history(context: DashboardContext) -> list[dict[str, Any]]:
    path = command_log_path(context)
    compact: dict[str, dict[str, Any]] = {}
    for event in read_jsonl(path):
        if event.get("event") == "dashboard_command" and event.get("command_id"):
            compact[event["command_id"]] = event
    return sorted(compact.values(), key=lambda row: row.get("started_at", ""), reverse=True)


def _json_safe(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    try:
        json.dumps(value)
    except TypeError:
        return str(value)
    return value
