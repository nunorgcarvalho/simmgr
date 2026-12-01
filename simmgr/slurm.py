from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, Mapping

from . import status as st
from .config import configured_path


def sacct_attempt_info(slurm_job_id: str | None, array_task_id: str | None = None) -> dict[str, Any]:
    if not slurm_job_id:
        return {}
    job = str(slurm_job_id)
    if array_task_id not in (None, ""):
        job = f"{job}_{array_task_id}"
    command = [
        "sacct",
        "-j",
        job,
        "--parsable2",
        "--noheader",
        "--format=JobID,JobIDRaw,State,ExitCode,ElapsedRaw,MaxRSS",
    ]
    try:
        result = subprocess.run(command, check=False, capture_output=True, text=True, timeout=10)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return {}
    if result.returncode != 0:
        return {}
    records: list[dict[str, Any]] = []
    for line in result.stdout.splitlines():
        fields = line.split("|")
        if len(fields) < 6:
            continue
        job_id, job_raw, state, exit_code, elapsed_raw, max_rss = fields[:6]
        if job_id != job and not job_id.startswith(f"{job}.") and job_raw != job:
            continue
        records.append({
            "job_id": job_id,
            "slurm_state": state,
            "exit_code": _parse_exit_code(exit_code),
            "elapsed_seconds": float(elapsed_raw) if elapsed_raw.isdigit() else None,
            "max_rss_gb": _parse_max_rss_gb(max_rss),
        })
    if not records:
        return {}
    primary = records[0]
    for record in records:
        if classify_slurm_state(record.get("slurm_state")):
            primary["slurm_state"] = record["slurm_state"]
            primary["exit_code"] = record.get("exit_code")
            primary["elapsed_seconds"] = record.get("elapsed_seconds")
            break
    for record in records:
        if record["job_id"].endswith(".batch") and record.get("max_rss_gb") is not None:
            primary["max_rss_gb"] = record["max_rss_gb"]
            break
    return primary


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
