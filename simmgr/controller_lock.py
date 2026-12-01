"""One controller at a time: an atomic ``mkdir`` lock in the project root.

The commands that write the registry and the plan directories (``plan``, ``submit``, ``collect``,
``run``) are the controller. Two of them at once (a second terminal, a cron ``collect`` while a
``run --until-done`` loop sleeps, the dashboard) can number plans twice, submit one plan twice
or fight for the registry's write lock, so ``simmgr`` takes ``<project_root>/.controller.lock/``
first. ``mkdir`` is atomic on the shared file systems of a cluster, so exactly one process wins.

``owner.json`` inside it names the holder (host, pid, command, start time). The lock is
re-entrant within a process (``run --until-done`` calls ``collect`` and ``submit``). A lock held on
*this* host by a process that no longer exists is stale and is taken over. A lock held on another
host cannot be checked from here, so it is never broken automatically: the error names the owner
and the directory to remove once the owner is known to be gone.

Array tasks on compute nodes (``run-plan-task``) never take it: they do not write the registry.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
from pathlib import Path
from typing import Any, Iterator

from .atomic_io import atomic_write_json
from .time_utils import utc_now

LOCK_NAME = ".controller.lock"
OWNER_FILE = "owner.json"

_held: dict[str, int] = {}  # lock path -> depth, for re-entrancy within this process


class ControllerBusy(RuntimeError):
    """Another controller holds the project's lock."""


def lock_path(config: dict[str, Any]) -> Path:
    return Path(config["project_root"]) / LOCK_NAME


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _read_owner(path: Path) -> dict[str, Any]:
    try:
        return json.loads((path / OWNER_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _stale(owner: dict[str, Any]) -> bool:
    return owner.get("host") == socket.gethostname() and isinstance(owner.get("pid"), int) and not _alive(owner["pid"])


@contextlib.contextmanager
def controller_lock(config: dict[str, Any], command: str = "") -> Iterator[Path]:
    """Hold the project's controller lock for the block; raises :class:`ControllerBusy` if another does."""
    path = lock_path(config)
    key = str(path)
    if _held.get(key):
        _held[key] += 1
        try:
            yield path
        finally:
            _held[key] -= 1
        return
    for attempt in range(2):
        try:
            path.mkdir()
            break
        except FileExistsError:
            owner = _read_owner(path)
            if attempt == 0 and _stale(owner):
                shutil.rmtree(path, ignore_errors=True)  # its holder is gone; try once more
                continue
            who = (f"{owner.get('command') or 'a controller'} on {owner.get('host')} (pid {owner.get('pid')}, "
                   f"since {owner.get('started')})") if owner else "an unknown process"
            raise ControllerBusy(
                f"another simmgr controller holds {path}: {who}. Only one controller writes at a time. "
                f"If it is certainly gone, remove that directory."
            ) from None
    atomic_write_json(path / OWNER_FILE, {"host": socket.gethostname(), "pid": os.getpid(), "command": command, "started": utc_now()})
    _held[key] = 1
    try:
        yield path
    finally:
        _held.pop(key, None)
        shutil.rmtree(path, ignore_errors=True)
