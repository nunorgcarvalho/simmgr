"""A process's own peak memory, per node (Linux ``/proc``).

Slurm's accounting samples a task's memory every ``JobAcctGatherFrequency`` seconds (30 on O2), so
a task that lives for a few seconds shows a figure near zero. The group runner therefore measures
each node itself: before the node it resets the kernel's high-water mark of the resident set
(write ``5`` to ``/proc/self/clear_refs``, Linux 4.0 and later) and afterwards reads ``VmHWM`` from
``/proc/self/status``. The figure is the peak of this process, including whatever the group's cache
of loaded parents holds, which is real memory the node needed; it does not include child processes.
If the mark cannot be reset the figure is still the high-water mark since the process started, an
upper bound for the node, and ``reset`` says so.
"""

from __future__ import annotations

import re
from pathlib import Path

KB_PER_GB = 1024 * 1024


def reset_peak(proc: str | Path = "/proc/self") -> bool:
    """Reset the resident-set high-water mark; whether it worked."""
    try:
        (Path(proc) / "clear_refs").write_text("5")
        return True
    except OSError:
        return False


def peak_rss_gb(proc: str | Path = "/proc/self") -> float | None:
    """``VmHWM`` in GiB (the peak resident set since the last reset), or None if unreadable."""
    try:
        text = (Path(proc) / "status").read_text()
    except OSError:
        return None
    match = re.search(r"^VmHWM:\s+(\d+)\s+kB", text, re.M)
    return int(match.group(1)) / KB_PER_GB if match else None
