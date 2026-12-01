"""The live overlay: what collect would conclude now, without writing it (design 2.4).

This is :func:`simmgr.collect.dry_run_collect`, the code ``collect`` itself runs, with its Slurm
evidence taken from the shared :class:`~simmgr.dash.slurmwatch.SlurmWatch` cache, so that the
dashboard and the registry cannot disagree about what the evidence means and the overlay asks
Slurm nothing of its own. Its changes are applied to the view in memory and marked ``live``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Mapping

from .. import status as st
from ..slurm import DEFAULT_ACCOUNTING_INTERVAL
from .facts import Overlay

if TYPE_CHECKING:
    from .facts import Facts
    from .slurmwatch import SlurmWatch


def _note(before: str | None, after: str | None) -> str:
    if after == st.RUNNING:
        return "started (group log); not yet collected"
    if after == st.SUCCEEDED:
        return "finished (group log or completion marker); not yet collected"
    if after in st.FAILED:
        return f"ended as {after}; not yet collected"
    if after in st.NOT_RUN:
        return f"did not run ({after}); not yet collected"
    return f"{before} -> {after}; not yet collected"


def from_dry_run(dry: Any, facts: "Facts") -> Overlay:
    """An :class:`Overlay` from a :class:`simmgr.collect.CollectDryRun`."""
    out = Overlay(available=True, as_of=datetime.now(timezone.utc).replace(microsecond=0).isoformat())
    for attempt_id, columns in dry.attempts.items():
        if attempt_id not in facts.attempts:
            continue
        out.attempts[attempt_id] = {column: change[1] for column, change in columns.items()}
        if "status" in columns:
            node = facts.attempts[attempt_id]["node_id"]
            out.notes[node] = _note(*columns["status"])
    for node, columns in dry.nodes.items():
        if node not in facts.nodes:
            continue
        values = {column: change[1] for column, change in columns.items()}
        if not values:
            continue
        out.nodes[node] = values
        if node not in out.notes and "status" in columns:
            before, after = columns["status"]
            if after == st.SUCCEEDED:
                out.notes[node] = "complete artifact found; not yet collected"
            else:
                out.notes[node] = f"{before} -> {after}, following an uncollected change upstream"
        out.notes.setdefault(node, "not yet collected")
    return out


def active_jobs(facts: "Facts") -> set[str]:
    """Slurm job ids of attempts the registry still calls active: the jobs of plans not yet final."""
    return {str(a["slurm_job_id"]) for a in facts.attempts.values()
            if a["status"] in st.ACTIVE and a.get("slurm_job_id")}


def compute(config: Mapping[str, Any], facts: "Facts", slurm: "SlurmWatch | None") -> Overlay:
    """Run the dry run against the cached evidence; an unavailable overlay if it cannot run."""
    from ..collect import dry_run_collect

    probe = slurm.probe if slurm is not None else (lambda attempt: {"unavailable": True})
    find_job = slurm.find_job if slurm is not None else (lambda name: (None, False))
    if slurm is not None:
        slurm.want(active_jobs(facts))
        slurm.refresh(need=("squeue", "sacct"))
    try:
        dry = dry_run_collect(dict(config), probe=probe, find_job=find_job, interval=DEFAULT_ACCOUNTING_INTERVAL)
    except Exception as exc:  # the overlay is an addition; the registry view stands without it
        return Overlay(available=False, error=f"{type(exc).__name__}: {exc}")
    return from_dry_run(dry, facts)
