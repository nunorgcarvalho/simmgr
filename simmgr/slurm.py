from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, Mapping

from . import status as st
from .config import configured_path


_JOB_ID = re.compile(r"^(?P<job>\d+)_(?P<tasks>\[[^\]]*\]|\d+)(?:\.(?P<step>\w+))?$")


def expand_task_spec(spec: str) -> list[str]:
    """Array task indices named by a Slurm job id suffix: ``7``, ``[1-3,5]``, ``[1-10%4]`` (throttle ignored)."""
    spec = spec.strip()
    if spec.startswith("["):
        spec = spec[1:-1]
    spec = spec.split("%", 1)[0]
    out: list[str] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if ":" in part:
            part, step_text = part.split(":", 1)
            step = int(step_text) if step_text.isdigit() and int(step_text) > 0 else 1
        if "-" in part:
            lo, hi = part.split("-", 1)
            if lo.isdigit() and hi.isdigit():
                out.extend(str(i) for i in range(int(lo), int(hi) + 1, step))
        elif part.isdigit():
            out.append(str(int(part)))
    return out


def _summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    """One attempt's record from the rows of its task and its steps (see :func:`sacct_array_info`)."""
    tasks = [r for r in records if not r.get("step")]
    primary = dict((tasks or records)[0])
    for record in records:
        if classify_slurm_state(record.get("slurm_state")):
            primary["slurm_state"] = record["slurm_state"]
            primary["exit_code"] = record.get("exit_code")
            primary["elapsed_seconds"] = record.get("elapsed_seconds")
            break
    for record in records:
        if record.get("step") == "batch" and record.get("max_rss_gb") is not None:
            primary["max_rss_gb"] = record["max_rss_gb"]
            break
    return {k: v for k, v in primary.items() if k not in ("step",)}


def parse_sacct_array(stdout: str, job: str) -> dict[str, dict[str, Any]]:
    """Per-task records from ``sacct -j <array job>`` output, keyed by task index.

    A task cancelled while still pending has no row of its own: Slurm keeps one row for the
    unexpanded range (``123_[1-5]``), and that row is expanded here to every index it names.
    A plain job (no ``_``) is stored under ``""``.
    """
    by_task: dict[str, list[dict[str, Any]]] = {}
    for line in stdout.splitlines():
        fields = line.split("|")
        if len(fields) < 6:
            continue
        job_id, job_raw, state, exit_code, elapsed_raw, max_rss = fields[:6]
        match = _JOB_ID.match(job_id)
        if match and match.group("job") == job:
            tasks, step = expand_task_spec(match.group("tasks")), match.group("step")
        elif job_id == job or job_id.startswith(f"{job}.") and "_" not in job_id:
            tasks, step = [""], (job_id.split(".", 1)[1] if "." in job_id else None)
        else:
            continue
        record = {
            "job_id": job_id, "step": step, "slurm_state": state, "exit_code": _parse_exit_code(exit_code),
            "elapsed_seconds": float(elapsed_raw) if elapsed_raw.isdigit() else None,
            "max_rss_gb": _parse_max_rss_gb(max_rss),
        }
        for task in tasks:
            by_task.setdefault(task, []).append(record)
    return {task: _summarize(records) for task, records in by_task.items()}


def _run(command: list[str], timeout: int = 30):
    try:
        result = subprocess.run(command, check=False, capture_output=True, text=True, timeout=timeout)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    return result if result.returncode == 0 else None


def parse_squeue(stdout: str, job: str) -> dict[str, dict[str, Any]]:
    """Per-task records from ``squeue -j <job> -h -r -o '%i|%T'`` (``-r``: one row per array task)."""
    out: dict[str, dict[str, Any]] = {}
    for line in stdout.splitlines():
        job_id, _, state = line.partition("|")
        match = _JOB_ID.match(job_id.strip())
        if match and match.group("job") == job:
            for task in expand_task_spec(match.group("tasks")):
                out[task] = {"job_id": job_id.strip(), "slurm_state": state.strip(), "exit_code": None,
                             "elapsed_seconds": None, "max_rss_gb": None, "source": "squeue"}
        elif job_id.strip() == job:
            out[""] = {"job_id": job, "slurm_state": state.strip(), "exit_code": None, "elapsed_seconds": None,
                       "max_rss_gb": None, "source": "squeue"}
    return out


def sacct_array_info(slurm_job_id: str | None) -> dict[str, dict[str, Any]] | None:
    """Every task of one array job in one ``sacct`` call (``squeue`` fills in what sacct lacks).

    Returns ``{task index: record}``, and ``None`` when neither command could be run (so the
    caller can tell "Slurm knows nothing about this job" from "could not ask").
    """
    if not slurm_job_id:
        return {}
    job = str(slurm_job_id)
    command = ["sacct", "-j", job, "--parsable2", "--noheader", "--format=JobID,JobIDRaw,State,ExitCode,ElapsedRaw,MaxRSS"]
    result = _run(command)
    found = parse_sacct_array(result.stdout, job) if result is not None else {}
    queue = _run(["squeue", "-j", job, "-h", "-r", "-o", "%i|%T"])
    if queue is not None:
        for task, record in parse_squeue(queue.stdout, job).items():
            found.setdefault(task, record)  # sacct wins; squeue covers jobs the accounting database lacks
    if result is None and queue is None:
        return None
    return found


class SacctCache:
    """A probe for :func:`simmgr.collect.collect`: one ``sacct`` (and ``squeue``) call per array job.

    Pass an instance as ``probe``; it is called with an attempt row. A fresh instance per
    ``collect`` keeps the answers current. ``{}`` means Slurm has no record of the task;
    ``{"unavailable": True}`` means the query itself failed.
    """

    def __init__(self) -> None:
        self._jobs: dict[str, dict[str, dict[str, Any]] | None] = {}

    def __call__(self, attempt: Mapping[str, Any]) -> dict[str, Any]:
        job = attempt.get("slurm_job_id")
        if not job:
            return {}
        job = str(job)
        if job not in self._jobs:
            self._jobs[job] = sacct_array_info(job)
        info = self._jobs[job]
        if info is None:
            return {"unavailable": True}
        task = attempt.get("slurm_array_task_id")
        return dict(info.get("" if task in (None, "") else str(task)) or {})


def sacct_attempt_info(slurm_job_id: str | None, array_task_id: str | None = None) -> dict[str, Any]:
    """One attempt's Slurm record (see :class:`SacctCache`, which a whole ``collect`` should use instead)."""
    return SacctCache()({"slurm_job_id": slurm_job_id, "slurm_array_task_id": array_task_id})


def find_job_by_name(name: str) -> tuple[str | None, bool]:
    """``(job id, reliable)`` of the newest job called ``name`` (``squeue`` first, then ``sacct``).

    ``reliable`` is False when neither command could be run, so "not found" means nothing.
    """
    queue = _run(["squeue", "-h", "-n", name, "-o", "%A"])
    if queue is not None and queue.stdout.split():
        return queue.stdout.split()[-1], True
    accounting = _run(["sacct", "-X", "-n", "-P", f"--name={name}", "--format=JobID", "--starttime=now-7days"])
    if accounting is not None:
        ids = [line.split("|")[0].split("_")[0] for line in accounting.stdout.splitlines() if line.strip()]
        ids = [i for i in ids if i.isdigit()]
        return (ids[-1] if ids else None), True
    return None, queue is not None


DEFAULT_ACCOUNTING_INTERVAL = 30.0
_interval_cache: list[float] = []


def accounting_interval(refresh: bool = False) -> float:
    """Seconds between Slurm's samples of a task's memory (``JobAcctGatherFrequency``).

    Read once from ``scontrol show config`` (``task=30`` or a bare ``30``); 30 s when Slurm does
    not say. A task shorter than a couple of intervals may be sampled once or never, so its MaxRSS
    cannot be trusted (see :func:`sacct_memory_trusted`).
    """
    if _interval_cache and not refresh:
        return _interval_cache[0]
    value = DEFAULT_ACCOUNTING_INTERVAL
    try:
        result = subprocess.run(["scontrol", "show", "config"], check=False, capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            value = parse_accounting_interval(result.stdout) or value
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    _interval_cache[:] = [value]
    return value


def parse_accounting_interval(text: str) -> float | None:
    """The memory sampling interval in ``scontrol show config`` output, or None."""
    match = re.search(r"^JobAcctGatherFrequency\s*=\s*(.*)$", text, re.M)
    if not match:
        return None
    value = match.group(1)
    task = re.search(r"task\s*=\s*(\d+)", value) or re.match(r"\s*(\d+)", value)
    return float(task.group(1)) if task and float(task.group(1)) > 0 else None


def sacct_memory_trusted(elapsed_seconds: float | None, interval: float | None = None) -> bool:
    """Whether MaxRSS of a task that ran ``elapsed_seconds`` is a measurement: only when it ran at
    least twice the sampling interval; a shorter task shows whatever the sampler happened to see."""
    if elapsed_seconds is None:
        return False
    return float(elapsed_seconds) >= 2.0 * (DEFAULT_ACCOUNTING_INTERVAL if interval is None else interval)


def classify_slurm_state(state: str | None) -> str | None:
    if not state:
        return None
    upper = state.upper()
    if "OUT_OF_MEMORY" in upper or "OOM" in upper:
        return st.FAILED_OOM
    if "TIMEOUT" in upper:
        return st.FAILED_TIMEOUT
    if any(token in upper for token in ["NODE_FAIL", "PREEMPTED", "BOOT_FAIL"]):
        return st.FAILED_NODE
    if "COMPLETED" in upper:
        return None
    if "FAILED" in upper or "CANCELLED" in upper:
        return st.FAILED_UNKNOWN
    return None


def _parse_exit_code(value: str) -> int | None:
    if not value:
        return None
    head = value.split(":", 1)[0]
    return int(head) if head.isdigit() else None


def _parse_max_rss_gb(value: str) -> float | None:
    match = re.fullmatch(r"([0-9.]+)([KMGTP]?)", value.strip())
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2)
    factors = {"": 1 / (1024 * 1024 * 1024), "K": 1 / (1024 * 1024), "M": 1 / 1024, "G": 1, "T": 1024, "P": 1024 * 1024}
    return number * factors[unit]


# Slurm and the kernel say these things in the task's stderr when sacct has nothing (or only a
# generic FAILED). Order matters: a job killed for memory often also mentions the time limit
# of the step that was cancelled afterwards, so memory is checked first.
_STDERR_PATTERNS = (
    (st.FAILED_OOM, re.compile(r"oom[_-]?kill|\boom\b|out[_ ]of[_ ]memory|cannot allocate memory|memoryerror", re.I)),
    (st.FAILED_TIMEOUT, re.compile(r"due to time limit|reached (the )?time limit|time limit (exceeded|reached)|\bDUE TO TIMEOUT\b", re.I)),
    (st.FAILED_NODE, re.compile(r"node[_ ]fail|due to preemption|\bpreempt|boot[_ ]fail|node failure", re.I)),
)


def classify_stderr(text: str) -> str | None:
    """The failure class a task's stderr text evidences (OOM, timeout, node), or None."""
    for status, pattern in _STDERR_PATTERNS:
        if pattern.search(text):
            return status
    return None


def slurm_stderr_path(config: Mapping[str, Any], attempt: Mapping[str, Any]) -> Path | None:
    """Where the array task of this attempt wrote its stderr (the pattern of ``sbatch.log_pattern``)."""
    keys = ("plan_id", "array_id", "slurm_job_id", "slurm_array_task_id")
    if any(attempt.get(k) in (None, "") for k in keys):
        return None
    name = f"{attempt['plan_id']}_{attempt['array_id']}.{attempt['slurm_job_id']}_{attempt['slurm_array_task_id']}.err"
    return configured_path(dict(config), "logs_dir") / "slurm" / name


def stderr_class(config: Mapping[str, Any] | None, attempt: Mapping[str, Any], tail_bytes: int = 200_000) -> str | None:
    """:func:`classify_stderr` of the attempt's stderr file (its last ``tail_bytes``); None if absent."""
    path = slurm_stderr_path(config, attempt) if config else None
    if path is None or not path.is_file():
        return None
    with path.open("rb") as handle:
        handle.seek(0, 2)
        handle.seek(max(0, handle.tell() - tail_bytes))
        return classify_stderr(handle.read().decode("utf-8", errors="replace"))
