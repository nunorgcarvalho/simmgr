"""Events: one JSONL line per thing that happened to a node or a group.

Node events go to ``nodes/<id>/events.jsonl`` (append-only, shared by every attempt on the
node); a group runner may also write the same events, and its own, to a group log. Every line
has ``timestamp`` and ``event``; node events add ``node_id``, ``kind`` and the writer's
``host``, ``pid`` and ``slurm_job_id``. A tool reports through ``ctx.event(name, **fields)``,
which lands here with the field values made JSON-safe (the identity fields below always win
over a tool field of the same name) (anything not JSON becomes its ``repr``).

Events recorded by the runner: ``skipped``, ``blocked``, ``claim_busy``, ``claimed``,
``started``, ``parent_loaded``, ``parent_cache_hit``, ``claim_lost``, ``succeeded``, ``failed``,
``released``. A tool's own names are passed through unchanged.
"""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path
from typing import Any, Callable

from .logging_utils import append_jsonl
from .nodestore import events_path

EventSink = Callable[[dict[str, Any]], None]


def json_safe(value: Any) -> Any:
    """Round-trip through JSON so any field is storable; non-JSON values become their ``repr``."""
    return json.loads(json.dumps(value, default=repr, allow_nan=False, sort_keys=True)) if _ok(value) else repr(value)


def _ok(value: Any) -> bool:
    try:
        json.dumps(value, default=repr, allow_nan=False)
        return True
    except (TypeError, ValueError):
        return False


def node_event(nodes_dir: str | Path, node_id: str, kind: str, name: str, sink: EventSink | None = None, /, **fields: Any) -> dict[str, Any]:
    """Append one event to the node's log (and to ``sink``); return the record written."""
    record = {
        **{key: json_safe(val) for key, val in fields.items()},
        "event": name,  # identity fields come last: a tool's own field can never overwrite them
        "node_id": node_id,
        "kind": kind,
        "host": socket.gethostname(),
        "pid": os.getpid(),
        "slurm_job_id": os.environ.get("SLURM_JOB_ID"),
    }
    path = events_path(nodes_dir, node_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    append_jsonl(path, record)
    if sink is not None:
        sink(record)
    return record
