from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from .time_utils import utc_now

logger = logging.getLogger(__name__)


def append_jsonl(path: str | Path, event: dict[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    event = {"timestamp": utc_now(), **event}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, sort_keys=True) + "\n")


def read_jsonl_counted(path: str | Path) -> tuple[list[dict[str, Any]], int]:
    """Readable JSON-object lines and the number of lines skipped as unreadable.

    A torn or corrupt line (a writer killed mid-append, a full disk) must not make every later
    read of the file fail, so such lines are skipped and counted instead of raising.
    """
    path = Path(path)
    if not path.exists():
        return [], 0
    out: list[dict[str, Any]] = []
    bad = 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if isinstance(value, dict):
            out.append(value)
        else:
            bad += 1
    return out, bad


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    rows, bad = read_jsonl_counted(path)
    if bad:
        logger.warning("%s: skipped %d unreadable line(s)", path, bad)
    return rows
