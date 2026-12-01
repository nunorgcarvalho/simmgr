"""What Slurm says, asked on a timer and shared by every page and project (design 5).

The only commands the dashboard ever runs are the queries in :data:`QUERIES`, each at most once
per its interval whatever the number of pages, projects or requests:

==================================================  =========  ========================================
``squeue -u $USER -h -r -o <fields>``               30 s       queue, pending reasons, estimated starts
                                                               (``%S``), the overlay
``sacct -j <ids> --parsable2 --noheader ...``       2 min      jobs of plans not yet final that left
                                                               the queue (ended between collects)
``sshare -U -u $USER -h -P``                        10 min     fairshare
==================================================  =========  ========================================

The design's separate ``squeue --start`` query is folded into the first: ``%S`` is the start
time Slurm expects for a pending job, so one call does both. A forced refresh (the page's
refresh control) runs a due round no more often than every 10 seconds.

A refresh happens when someone asks for data that is older than its interval; there is no
thread polling an idle cluster. :meth:`SlurmWatch.probe` and :meth:`SlurmWatch.find_job` give
:func:`simmgr.collect.dry_run_collect` its evidence from this cache, so the overlay asks Slurm
nothing on its own.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping

from ..slurm import parse_sacct_array

QUERIES = {"squeue": 30.0, "sacct": 120.0, "sshare": 600.0}
FORCE_MIN_SECONDS = 10.0
SACCT_BATCH = 200
SQUEUE_FIELDS = ["%i", "%A", "%F", "%K", "%j", "%T", "%r", "%M", "%l", "%N", "%S", "%V"]
SQUEUE_KEYS = ["job_id", "raw_id", "array_job_id", "array_task", "name", "state", "reason", "elapsed", "limit",
               "node", "start", "submit"]
_PLAN_JOB_NAME = re.compile(r"^simmgr_(?P<plan>plan_\d+)_(?P<array>array_\d+)$")

Runner = Callable[[list[str]], "str | None"]


def run_command(argv: list[str], timeout: float = 20.0) -> str | None:
    """Run one query; its standard output, or None if it could not run or failed."""
    try:
        result = subprocess.run(argv, check=False, capture_output=True, text=True, timeout=timeout)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    return result.stdout if result.returncode == 0 else None


def parse_duration(text: str | None) -> float | None:
    """Seconds in a Slurm duration (``D-HH:MM:SS``, ``HH:MM:SS``, ``MM:SS``); None for ``UNLIMITED`` etc."""
    if not text:
        return None
    text = text.strip()
    days = 0
    if "-" in text:
        head, text = text.split("-", 1)
        if not head.isdigit():
            return None
        days = int(head)
    parts = text.split(":")
    if not all(p.isdigit() for p in parts) or not 1 <= len(parts) <= 3:
        return None
    values = [int(p) for p in parts]
    while len(values) < 3:
        values.insert(0, 0)
    h, m, s = values
    return float(days * 86400 + h * 3600 + m * 60 + s)


def _slurm_time(text: str | None) -> str | None:
    """A Slurm timestamp (local time, no zone) as ISO 8601 UTC; None for N/A or unknown."""
    if not text or text in ("N/A", "Unknown", "None"):
        return None
    try:
        local = datetime.fromisoformat(text)
    except ValueError:
        return None
    return local.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def parse_squeue_jobs(stdout: str) -> list[dict[str, Any]]:
    """Rows of ``squeue -h -r -o '%i|%A|%F|%K|%j|%T|%r|%M|%l|%N|%S|%V'``."""
    jobs = []
    now = datetime.now(timezone.utc)
    for line in stdout.splitlines():
        fields = line.split("|")
        if len(fields) < len(SQUEUE_KEYS):
            continue
        raw = dict(zip(SQUEUE_KEYS, (f.strip() for f in fields)))
        array_job = raw["array_job_id"] if raw["array_job_id"] not in ("", "N/A") else None
        task = raw["array_task"] if raw["array_task"] not in ("", "N/A") and array_job else None
        if array_job == raw["raw_id"] and task is None:
            array_job = None
        match = _PLAN_JOB_NAME.match(raw["name"])
        submit = _slurm_time(raw["submit"])
        pending_minutes = None
        if raw["state"] == "PENDING" and submit:
            pending_minutes = (now - datetime.fromisoformat(submit)).total_seconds() / 60.0
        jobs.append({
            "job_id": raw["job_id"], "raw_id": raw["raw_id"], "array_job_id": array_job, "array_task": task,
            "name": raw["name"], "state": raw["state"],
            "reason": raw["reason"] if raw["reason"] not in ("", "None", "(null)") else None,
            "elapsed_seconds": parse_duration(raw["elapsed"]), "limit_seconds": parse_duration(raw["limit"]),
            "node": raw["node"] if raw["node"] and not raw["node"].startswith("(") else None,
            "start_estimate": _slurm_time(raw["start"]) if raw["state"] == "PENDING" else None,
            "started_at": _slurm_time(raw["start"]) if raw["state"] != "PENDING" else None,
            "submitted_at": submit, "pending_minutes": pending_minutes,
            "plan": match.group("plan") if match else None, "array": match.group("array") if match else None,
        })
    return jobs


def parse_sshare(stdout: str, user: str) -> float | None:
    """The FairShare of ``user`` in ``sshare -U -u USER -h -P`` output (last column of the user's row)."""
    for line in stdout.splitlines():
        fields = line.split("|")
        if len(fields) >= 3 and fields[1].strip() == user:
            try:
                return float(fields[-1])
            except ValueError:
                return None
    return None


def _iso(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, timezone.utc).replace(microsecond=0).isoformat()


class SlurmWatch:
    """The shared cache of Slurm's answers. ``runner`` and ``clock`` are replaceable for tests."""

    def __init__(self, user: str | None = None, runner: Runner | None = None, clock: Callable[[], float] | None = None,
                 wall: Callable[[], float] | None = None, enabled: bool = True):
        self.user = user or os.environ.get("USER") or ""
        self.runner = runner or run_command
        self.clock = clock or time.monotonic
        self.wall = wall or time.time
        self.enabled = enabled
        self.calls: list[list[str]] = []
        self._lock = threading.Lock()
        self._last: dict[str, float] = {}
        self._last_force: float | None = None
        self.jobs: list[dict[str, Any]] | None = None
        self.jobs_as_of: float | None = None
        self.squeue_ok = False
        self.fairshare: float | None = None
        self.fairshare_raw: str | None = None
        self.fairshare_as_of: float | None = None
        self.sacct: dict[str, dict[str, dict[str, Any]]] = {}  # array job id -> task -> record
        self.sacct_as_of: float | None = None
        self.wanted_jobs: set[str] = set()
        self.version = 0  # bumps when an answer changes what the overlay may conclude

    # --- the queries -----------------------------------------------------------------------------------

    def _run(self, argv: list[str]) -> str | None:
        self.calls.append(list(argv))
        return self.runner(argv)

    def _due(self, name: str, now: float, force: bool) -> bool:
        last = self._last.get(name)
        if last is None:
            return True
        if force:
            return now - last >= FORCE_MIN_SECONDS
        return now - last >= QUERIES[name]

    def refresh(self, force: bool = False, need: Iterable[str] = ("squeue",)) -> list[str]:
        """Run the queries in ``need`` that are due (all three when forced); return those that ran."""
        if not self.enabled:
            return []
        before = len(self.calls)
        with self._lock:
            now = self.clock()
            if force:
                if self._last_force is not None and now - self._last_force < FORCE_MIN_SECONDS:
                    force = False
                else:
                    self._last_force = now
                    need = QUERIES
            need = set(need)
            if "squeue" in need and self._due("squeue", now, force):
                self._last["squeue"] = now
                fmt = "|".join(SQUEUE_FIELDS)
                out = self._run(["squeue", "-u", self.user, "-h", "-r", "-o", fmt])
                self.squeue_ok = out is not None
                if out is not None:
                    self.jobs = parse_squeue_jobs(out)
                    self.jobs_as_of = self.wall()
                    self.version += 1
            if "sacct" in need and self._due("sacct", now, force):
                ended = sorted(j for j in self.wanted_jobs if not self._in_queue(j))
                if ended:
                    self._last["sacct"] = now
                    for start in range(0, len(ended), SACCT_BATCH):
                        batch = ended[start:start + SACCT_BATCH]
                        out = self._run(["sacct", "-j", ",".join(batch), "--parsable2", "--noheader",
                                         "--format=JobID,JobIDRaw,State,ExitCode,ElapsedRaw,MaxRSS"])
                        if out is not None:
                            for job in batch:
                                self.sacct[job] = parse_sacct_array(out, job)
                    self.sacct_as_of = self.wall()
                    self.version += 1
            if "sshare" in need and self._due("sshare", now, force):
                self._last["sshare"] = now
                out = self._run(["sshare", "-U", "-u", self.user, "-h", "-P"])
                if out is not None:
                    self.fairshare = parse_sshare(out, self.user)
                    self.fairshare_raw = next((line for line in out.splitlines() if f"|{self.user}|" in line), None)
                    self.fairshare_as_of = self.wall()
        return [c[0] for c in self.calls[before:]]

    def next_force_in(self) -> float:
        """Seconds until a forced refresh may run again (0 when it may run now)."""
        if self._last_force is None:
            return 0.0
        return max(0.0, FORCE_MIN_SECONDS - (self.clock() - self._last_force))

    def _in_queue(self, job: str) -> bool:
        return any(j["array_job_id"] == job or j["raw_id"] == job for j in self.jobs or [])

    # --- what the pages read --------------------------------------------------------------------------

    def queue(self, need_fairshare: bool = False) -> dict[str, Any]:
        self.refresh(need=("squeue", "sshare") if need_fairshare else ("squeue",))
        return {"available": self.jobs is not None, "jobs": list(self.jobs or []), "as_of": _iso(self.jobs_as_of),
                "fairshare": self.fairshare, "fairshare_raw": self.fairshare_raw,
                "fairshare_as_of": _iso(self.fairshare_as_of)}

    def want(self, job_ids: Iterable[Any]) -> None:
        """Jobs of plans not yet final: sacct is asked about those that leave the queue."""
        self.wanted_jobs |= {str(j) for j in job_ids if j not in (None, "")}

    # --- the overlay's evidence (dry run of collect) -----------------------------------------------------

    def probe(self, attempt: Mapping[str, Any]) -> dict[str, Any]:
        """What :class:`simmgr.slurm.SacctCache` would answer, from this cache only.

        A task still in the queue gives its squeue state. A task that left the queue gives its sacct
        record once sacct has been asked; before that the answer is ``unavailable``, so the dry run
        concludes nothing it could not know.
        """
        job = attempt.get("slurm_job_id")
        if not job:
            return {}
        job = str(job)
        task = attempt.get("slurm_array_task_id")
        task = "" if task in (None, "") else str(task)
        if self.jobs is None:
            return {"unavailable": True}
        for j in self.jobs:
            if (j["array_job_id"] == job and (j["array_task"] or "") == task) or (j["raw_id"] == job and not task):
                return {"job_id": j["job_id"], "slurm_state": j["state"], "exit_code": None, "elapsed_seconds": None,
                        "max_rss_gb": None, "source": "squeue"}
        if job in self.sacct:
            return dict(self.sacct[job].get(task) or {})
        self.wanted_jobs.add(job)
        return {"unavailable": True}

    def find_job(self, name: str) -> tuple[str | None, bool]:
        """``(job id, reliable)`` of a job by name, from the cached queue (never reliable when absent)."""
        for j in reversed(self.jobs or []):
            if j["name"] == name:
                return (j["array_job_id"] or j["raw_id"]), True
        return None, False
