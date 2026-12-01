"""Claims: a node is never built by two processes at once (integration design, section 6.4).

A claim is the directory ``nodes/<id>/claim/``. It is made complete first and put in place
second: the owner writes ``claim.tmp-<token>/`` (with ``owner.json`` and ``heartbeat``) and
renames it to ``claim/``. A directory rename onto an existing non-empty directory fails, so
exactly one process wins, and nobody ever sees a half-written claim. This uses only
``rename``, which is atomic on a shared file system (NFS, Lustre, GPFS) across nodes, unlike
``O_EXCL`` which older NFS clients do not honor.

``owner.json`` names the owner: ``token`` (random, unique per claim), ``host``, ``pid``,
``slurm_job_id``, ``slurm_array_task_id`` and ``started``. While the claim is held a daemon
thread rewrites ``heartbeat`` every ``heartbeat_interval`` seconds.

Staleness rule (a stale claim may be broken; nothing else may):

1. the claim was made on *this* host and its process no longer exists: stale at once;
2. the claim names a Slurm job (and array task) that is *known to have ended* (:func:`owned_by`,
   used by ``collect`` and the frontier, which learn it from ``sacct``): stale at once, without
   waiting for the heartbeat to age (a job Slurm killed cannot run its ``finally`` clause);
3. otherwise the claim's ``heartbeat`` is older than ``stale_after`` seconds (default 900,
   thirty missed beats), measured against the *file system's* clock, not the local one, by
   stamping a probe file next to the claim, so clock skew between nodes does not matter;
4. a claim without a readable ``owner.json`` is judged by rule 2 on the claim directory itself.

Breaking is serialized by a second atomic directory, ``claim.breaking/``: the breaker takes it,
re-checks staleness, renames the stale claim away, makes its own claim and drops the lock.
A leftover lock older than ``stale_after`` is removed. Because the claim is created only when
none exists, at most one process wins even when several try to break at the same moment. The
residual risk is a live but unresponsive owner (frozen for longer than ``stale_after``): two
processes may then build the same node. That is wasted work, never a wrong result, because the
owner re-checks its token before publishing and publication is a rename that fails when the
artifact already exists (see ``artifacts.publish``).
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Collection, Mapping

from .atomic_io import atomic_write_json
from .time_utils import utc_now

DEFAULT_STALE_AFTER = 900.0
DEFAULT_HEARTBEAT_INTERVAL = 30.0
OWNER_FILE = "owner.json"
HEARTBEAT_FILE = "heartbeat"
BREAKING_SUFFIX = ".breaking"


def owner_info() -> dict[str, Any]:
    """Who this process is: host, process, Slurm job and array task (``None`` outside Slurm)."""
    return {
        "token": uuid.uuid4().hex,
        "host": socket.gethostname(),
        "pid": os.getpid(),
        "slurm_job_id": os.environ.get("SLURM_JOB_ID"),
        "slurm_array_job_id": os.environ.get("SLURM_ARRAY_JOB_ID"),
        "slurm_array_task_id": os.environ.get("SLURM_ARRAY_TASK_ID"),
        "started": utc_now(),
    }


@dataclass
class Claim:
    """A held claim. Use as a context manager, or call :meth:`release`."""

    path: Path
    owner: dict[str, Any]
    heartbeat_interval: float = DEFAULT_HEARTBEAT_INTERVAL

    def __post_init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._released = False

    @property
    def token(self) -> str:
        return self.owner["token"]

    def start_heartbeat(self) -> None:
        self._thread = threading.Thread(target=self._beat, name=f"claim-{self.token[:8]}", daemon=True)
        self._thread.start()

    def _beat(self) -> None:
        while not self._stop.wait(self.heartbeat_interval):
            try:
                os.utime(self.path / HEARTBEAT_FILE)
            except OSError:
                pass  # the claim was broken or removed; still_held() will report it

    def still_held(self) -> bool:
        """Whether ``claim/`` still carries this claim's token (it may have been broken as stale)."""
        try:
            return json.loads((self.path / OWNER_FILE).read_text(encoding="utf-8")).get("token") == self.token
        except (OSError, ValueError):
            return False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        if not self.still_held():
            return  # not ours any more; leave the new owner's claim alone
        gone = self.path.with_name(f"{self.path.name}.released-{self.token}")
        try:
            os.rename(self.path, gone)
        except OSError:
            return
        shutil.rmtree(gone, ignore_errors=True)

    def __enter__(self) -> "Claim":
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


def try_claim(
    path: str | Path,
    stale_after: float = DEFAULT_STALE_AFTER,
    heartbeat_interval: float = DEFAULT_HEARTBEAT_INTERVAL,
    owner: dict[str, Any] | None = None,
) -> Claim | None:
    """Claim ``path`` (the ``claim/`` directory of a node), or return ``None`` if it is held.

    A stale claim is broken first (module docstring). ``path.parent`` must exist.
    """
    path = Path(path)
    owner = owner or owner_info()
    claim = _place(path, owner, heartbeat_interval)
    if claim is None and _break_if_stale(path, stale_after):
        claim = _place(path, owner, heartbeat_interval)
    if claim is not None:
        claim.start_heartbeat()
    return claim


def read_owner(path: str | Path) -> dict[str, Any] | None:
    """The owner record of a held claim, or ``None`` when there is no (readable) claim."""
    try:
        return json.loads((Path(path) / OWNER_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def owned_by(owner: Mapping[str, Any] | None, job_id: Any, array_task_id: Any = None) -> bool:
    """Whether ``owner`` (an ``owner.json`` record) is the Slurm task ``job_id`` / ``array_task_id``.

    ``job_id`` is what the registry stores for an attempt: the id ``sbatch`` printed, which for an
    array is the array's job id. A task knows it as ``SLURM_ARRAY_JOB_ID`` (and, for an array
    task, ``SLURM_JOB_ID`` is that task's own id), so either may match; the array task index
    must agree when both sides have one.
    """
    if not owner or job_id in (None, ""):
        return False
    ids = {str(owner[k]) for k in ("slurm_job_id", "slurm_array_job_id") if owner.get(k) not in (None, "")}
    if str(job_id) not in ids:
        return False
    mine, theirs = owner.get("slurm_array_task_id"), array_task_id
    return mine in (None, "") or theirs in (None, "") or str(mine) == str(theirs)


def is_owned_by(path: str | Path, job_id: Any, array_task_id: Any = None) -> bool:
    """Whether :func:`release_if_owned_by` would remove the claim at ``path`` (reads, changes nothing)."""
    path = Path(path)
    return path.exists() and owned_by(read_owner(path), job_id, array_task_id)


def release_if_owned_by(path: str | Path, job_id: Any, array_task_id: Any = None) -> bool:
    """Remove the claim at ``path`` if it belongs to the (ended) Slurm task; ``True`` if it did.

    Done under the same ``claim.breaking`` lock as breaking a stale claim, and the owner is read
    again under the lock, so a claim another process has taken in the meantime is left alone.
    """
    path = Path(path)
    if not path.exists() or not owned_by(read_owner(path), job_id, array_task_id):
        return False
    lock = path.with_name(path.name + BREAKING_SUFFIX)
    try:
        lock.mkdir()
    except FileExistsError:
        return False  # somebody is breaking it right now
    try:
        if not owned_by(read_owner(path), job_id, array_task_id):
            return False
        gone = path.with_name(f"{path.name}.stale-{uuid.uuid4().hex}")
        try:
            os.rename(path, gone)
        except OSError:
            return False
        shutil.rmtree(gone, ignore_errors=True)
        return True
    finally:
        shutil.rmtree(lock, ignore_errors=True)


def is_stale(
    path: str | Path,
    stale_after: float = DEFAULT_STALE_AFTER,
    ended_jobs: Collection[tuple[str, str]] = (),
) -> bool:
    """Apply the staleness rule to the claim at ``path`` (``False`` if there is no claim).

    ``ended_jobs`` holds ``(job_id, array_task_id)`` pairs of Slurm tasks known to have ended
    (``""`` for no array task); a claim owned by one of them is stale.
    """
    path = Path(path)
    if not path.exists():
        return False
    owner = read_owner(path)
    if owner is not None and any(owned_by(owner, job, task) for job, task in ended_jobs):
        return True
    if owner is not None and owner.get("host") == socket.gethostname() and not _pid_alive(owner.get("pid")):
        return True
    return _age(path, path / HEARTBEAT_FILE if owner is not None else path) > stale_after


def _place(path: Path, owner: dict[str, Any], heartbeat_interval: float) -> Claim | None:
    tmp = path.with_name(f"{path.name}.tmp-{owner['token']}")
    tmp.mkdir()
    try:
        atomic_write_json(tmp / OWNER_FILE, owner)
        (tmp / HEARTBEAT_FILE).write_text(owner["started"] + "\n", encoding="utf-8")
        try:
            os.rename(tmp, path)
        except OSError:  # ENOTEMPTY / EEXIST: someone else holds the claim
            return None
        return Claim(path, owner, heartbeat_interval)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _break_if_stale(path: Path, stale_after: float) -> bool:
    lock = path.with_name(path.name + BREAKING_SUFFIX)
    try:
        lock.mkdir()
    except FileExistsError:
        if _age(lock, lock) > stale_after:
            shutil.rmtree(lock, ignore_errors=True)  # a breaker that died mid-break
        return False
    try:
        if not is_stale(path, stale_after):
            return False
        gone = path.with_name(f"{path.name}.stale-{uuid.uuid4().hex}")
        try:
            os.rename(path, gone)
        except OSError:
            return False
        shutil.rmtree(gone, ignore_errors=True)
        return True
    finally:
        shutil.rmtree(lock, ignore_errors=True)


def _pid_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return True  # unknown: fall back to the heartbeat rule
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _age(directory: Path, target: Path) -> float:
    """Seconds since ``target`` was last touched, on the file system's own clock."""
    try:
        mtime = target.stat().st_mtime
    except OSError:
        return 0.0
    return _fs_now(directory.parent) - mtime


def _fs_now(directory: Path) -> float:
    probe = directory / f".clock-{uuid.uuid4().hex}"
    try:
        probe.touch()
        return probe.stat().st_mtime
    except OSError:
        return time.time()
    finally:
        try:
            probe.unlink()
        except OSError:
            pass
