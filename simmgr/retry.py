"""Retry rules: which failed nodes are scheduled again, and how their resources escalate.

A node whose latest attempt failed is *unavailable* to the frontier unless a rule below lets it
through. The frontier asks :meth:`RetryRules.decide`; resources of a retry are scaled by
:func:`simmgr.resources.predict_nodes`.

Rules, in order, for a node whose derived status is a failed status ``S`` (a node being forced
is retried regardless):

1. **Ceiling.** A retry of ``failed_oom`` whose allocation was already the memory ceiling
   (``resources.max_ram_gb``), or of ``failed_timeout`` already at ``max_job_time_minutes``, is
   refused: the same request would fail the same way. Raising the limit in the config reopens it.
2. **Explicit** (``--retry-failed``): every failed status is retried.
3. **Policy** (``--retry-policy oom|timeout|auto``): ``failed_oom`` (``oom``), ``failed_timeout``
   (``timeout``) or both (``auto``) are retried, with the previous allocation of the matching
   resource multiplied by ``oom_retry_multiplier`` / ``timeout_retry_multiplier``. Other failed
   statuses stay failed unless ``--retry-failed`` is also given.
4. **Automatic**: ``retry.auto`` (default ``not_started_due_to_group_failure`` and
   ``failed_node``) are retried without any flag, since they say nothing about the node itself
   (a neighbor took the job down, or the hardware did). A status listed there that implies a
   resource (``failed_oom``, ``failed_timeout``) also escalates it.

**Attempt cap.** ``retry.max_attempts`` (default 3, null for none) bounds the number of runs of
one node (attempts other than the non-runs ``blocked_by_parent`` and ``claimed_elsewhere``).
It always bounds automatic retries and the loops of ``run --until-done`` (which would
otherwise retry a deterministic failure forever); a single ``plan --retry-failed`` or
``--retry-policy`` is the user asking again and ignores it.

Configuration::

    retry:
      max_attempts: 3
      auto: [not_started_due_to_group_failure, failed_node]
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from . import status as st

DEFAULT_AUTO = (st.NOT_STARTED, st.FAILED_NODE)
DEFAULT_MAX_ATTEMPTS = 3
POLICIES = ("oom", "timeout", "auto")
POLICY_STATUSES = {"oom": {st.FAILED_OOM}, "timeout": {st.FAILED_TIMEOUT}, "auto": {st.FAILED_OOM, st.FAILED_TIMEOUT}}


@dataclass(frozen=True)
class RetryState:
    """What the rules need to know about one failed node."""

    runs: int  # attempts that were runs (not blocked_by_parent / claimed_elsewhere)
    latest: Mapping[str, Any]  # its newest attempt row


@dataclass(frozen=True)
class RetryRules:
    retry_failed: bool = False
    policy: str | None = None
    auto: frozenset[str] = frozenset(DEFAULT_AUTO)
    max_attempts: int | None = DEFAULT_MAX_ATTEMPTS
    cap_explicit: bool = False  # the cap also bounds --retry-failed / --retry-policy (until-done loops)
    max_ram_gb: float | None = None
    max_time_minutes: float | None = None

    @classmethod
    def from_config(
        cls, config: Mapping[str, Any], retry_failed: bool = False, policy: str | None = None, cap_explicit: bool = False
    ) -> "RetryRules":
        if policy is not None and policy not in POLICIES:
            raise ValueError(f"unknown retry policy {policy!r}; choose from {', '.join(POLICIES)}")
        section = config.get("retry") or {}
        auto = section.get("auto", list(DEFAULT_AUTO))
        unknown = [a for a in auto if a not in st.FAILED]
        if unknown:
            raise ValueError(f"retry.auto lists non-failed statuses: {unknown}")
        cap = section.get("max_attempts", DEFAULT_MAX_ATTEMPTS)
        resources = config.get("resources") or {}
        return cls(
            retry_failed=retry_failed, policy=policy, auto=frozenset(auto), max_attempts=None if cap is None else int(cap),
            cap_explicit=cap_explicit, max_ram_gb=_num(resources.get("max_ram_gb")),
            max_time_minutes=_num(resources.get("max_job_time_minutes")),
        )

    @property
    def escalation(self) -> str | None:
        """The resource policy ``predict_nodes`` applies: the explicit one, widened by ``auto``."""
        wanted = set(POLICY_STATUSES.get(self.policy or "", set())) | (self.auto & {st.FAILED_OOM, st.FAILED_TIMEOUT})
        if wanted == {st.FAILED_OOM, st.FAILED_TIMEOUT}:
            return "auto"
        return {st.FAILED_OOM: "oom", st.FAILED_TIMEOUT: "timeout"}[next(iter(wanted))] if wanted else None

    def decide(self, status: str, state: RetryState | None) -> tuple[bool, str]:
        """``(retry, reason)`` for a node with derived failed status ``status``."""
        blocked = f"failed: latest attempt {status}"
        latest = state.latest if state else {}
        if status == st.FAILED_OOM and self.max_ram_gb and (latest.get("allocated_ram_gb") or 0) >= self.max_ram_gb:
            return False, f"{blocked}, already at the memory ceiling ({self.max_ram_gb:g} GB)"
        if status == st.FAILED_TIMEOUT and self.max_time_minutes and (latest.get("allocated_time_minutes") or 0) >= self.max_time_minutes:
            return False, f"{blocked}, already at the time limit ({self.max_time_minutes:g} min)"
        explicit = self.retry_failed or status in POLICY_STATUSES.get(self.policy or "", ())
        automatic = status in self.auto
        if not (explicit or automatic):
            return False, blocked
        capped = self.max_attempts is not None and state is not None and state.runs >= self.max_attempts
        if capped and (automatic and not explicit or self.cap_explicit):
            return False, f"{blocked}, retry cap reached ({state.runs} runs, retry.max_attempts {self.max_attempts})"
        return True, ""


def retry_states(conn, node_ids) -> dict[str, RetryState]:
    """``RetryState`` of each node that has attempts (cheap: one query per node, failed nodes only)."""
    out: dict[str, RetryState] = {}
    non_runs = sorted(st.NOT_RUN)
    marks = ",".join("?" for _ in non_runs)
    for node_id in dict.fromkeys(node_ids):
        runs = conn.execute(f"SELECT COUNT(*) FROM attempts WHERE node_id = ? AND status NOT IN ({marks})", (node_id, *non_runs)).fetchone()[0]
        latest = conn.execute(
            f"SELECT * FROM attempts WHERE node_id = ? AND status NOT IN ({marks}) ORDER BY attempt DESC LIMIT 1", (node_id, *non_runs)
        ).fetchone()
        if latest is not None:
            out[node_id] = RetryState(runs, dict(latest))
    return out


def _num(value: Any) -> float | None:
    return None if value in (None, "") else float(value)


def decider(conn, graph, rules: RetryRules):
    """The ``retry`` callable of :func:`simmgr.frontier.compute_frontier`: ``(node_id, status) -> (retry, reason)``."""
    failed = [n.id for n in graph.nodes.values() if n.status in st.FAILED]
    states = retry_states(conn, failed)
    return lambda node_id, status: rules.decide(status, states.get(node_id))
