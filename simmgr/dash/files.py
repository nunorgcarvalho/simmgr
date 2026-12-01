"""Safe, read-only access to a project's logs, markers, specs and events (design 7.5).

The dashboard never takes a path from a request. A log is named by an attempt id and a stream,
and its path is built here from the registry and the plan's naming pattern; the resolved path
(symlinks followed) must lie inside the project root, or the request is refused. Only the tail of
a log is read, and never more than ``MAX_TAIL_BYTES`` of it. Artifact data files are never opened:
the marker (``artifact.json``), ``spec.json`` and ``events.jsonl`` are.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

from ..config import configured_path
from ..nodestore import events_path, marker_path, spec_path

MAX_TAIL_LINES = 2000
MAX_TAIL_BYTES = 1 << 20
MAX_EVENTS = 500
STREAMS = ("out", "err", "group")


class Refused(PermissionError):
    """A file the dashboard will not read (outside the project, or not one it builds itself)."""


def inside(root: str | Path, path: str | Path) -> Path:
    """``path`` resolved, if it lies inside ``root`` (resolved too); else :class:`Refused`."""
    root_resolved = Path(root).resolve()
    resolved = Path(path).resolve()
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise Refused(f"{path} is outside the project")
    return resolved


def stream_path(config: Mapping[str, Any], attempt: Mapping[str, Any], stream: str) -> Path | None:
    """Where an attempt's stream lives: the array task's stdout or stderr, or the group log."""
    if stream not in STREAMS:
        raise ValueError(f"stream must be one of {', '.join(STREAMS)} (got {stream!r})")
    if stream == "group":
        return Path(attempt["attempt_log_path"]) if attempt.get("attempt_log_path") else None
    keys = ("plan_id", "array_id", "slurm_job_id", "slurm_array_task_id")
    if any(attempt.get(k) in (None, "") for k in keys):
        return None
    name = f"{attempt['plan_id']}_{attempt['array_id']}.{attempt['slurm_job_id']}_{attempt['slurm_array_task_id']}.{stream}"
    return configured_path(dict(config), "logs_dir") / "slurm" / name


def safe_stream(config: Mapping[str, Any], attempt: Mapping[str, Any], stream: str) -> Path | None:
    """:func:`stream_path`, checked to lie inside the project root (raises :class:`Refused`)."""
    path = stream_path(config, attempt, stream)
    return None if path is None else inside(config["project_root"], path)


def relative(config: Mapping[str, Any], path: Path) -> str:
    try:
        return str(path.relative_to(Path(config["project_root"]).resolve()))
    except ValueError:
        return str(path)


def size(path: Path | None) -> int | None:
    try:
        return os.stat(path).st_size if path is not None else None
    except OSError:
        return None


def tail(path: Path, lines: int = 200, max_bytes: int = MAX_TAIL_BYTES) -> tuple[list[str], bool]:
    """The last ``lines`` lines of a file, reading at most ``max_bytes`` from its end; and whether
    the file had more than was returned."""
    lines = max(1, min(int(lines), MAX_TAIL_LINES))
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        end = handle.tell()
        start = max(0, end - max_bytes)
        handle.seek(start)
        data = handle.read(end - start)
    text = data.decode("utf-8", errors="replace").splitlines()
    if start > 0 and text:
        text = text[1:]  # the first line is cut
    truncated = start > 0 or len(text) > lines
    return text[-lines:], truncated


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def marker(nodes_dir: Path, node: str) -> dict[str, Any] | None:
    value = read_json(marker_path(nodes_dir, node))
    return value if isinstance(value, dict) else None


def spec(nodes_dir: Path, node: str) -> Any:
    return read_json(spec_path(nodes_dir, node))


def events(nodes_dir: Path, node: str, limit: int = MAX_EVENTS) -> list[dict[str, Any]]:
    """The node's own events (the last ``limit``), read without failing on torn lines."""
    path = events_path(nodes_dir, node)
    if not path.is_file():
        return []
    lines, _ = tail(path, limit)
    out = []
    for line in lines:
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            out.append(value)
    return out


def group_log(path: Path | None, attempt_id: str | None = None) -> list[dict[str, Any]]:
    """The lines of a group log, or those of one attempt and the group's own lines."""
    if path is None or not path.is_file():
        return []
    lines, _ = tail(path, MAX_TAIL_LINES)
    out = []
    for line in lines:
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and (attempt_id is None or value.get("attempt_id") in (None, attempt_id)):
            out.append(value)
    return out


def read_json_text(text: str) -> Any:
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None
