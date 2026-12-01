"""The one status vocabulary.

Every status string anywhere in simmgr (registry columns, plan files, selection
expressions, the dashboard's counters, the classifier's output) is defined here and
nowhere else.

Attempt statuses
    One attempt is one submission of one node to Slurm (or one local execution).

    ``submitting``                       the attempt is recorded and ``sbatch`` is about to run (or
                                         running): written first, so a crash between ``sbatch`` and
                                         the bookkeeping leaves a row that collect can reconcile
    ``submitted``                        the job exists, nothing observed yet
    ``running``                          the node started
    ``succeeded``                        the node finished and its artifact is complete
    ``failed_oom``                       killed for memory
    ``failed_timeout``                   killed at the time limit
    ``failed_node``                      lost to a node failure or preemption
    ``failed_simulator_error``           the tool raised or exited non-zero
    ``failed_validation``                the tool finished but its artifact did not validate
    ``failed_unknown``                   failed and the logs do not say why
    ``not_started_due_to_group_failure`` an earlier member of the same group took the job down
    ``submission_failed``                ``sbatch`` itself failed
    ``blocked_by_parent``                the task started but a parent had no complete artifact;
                                         nothing ran (a chained task whose parent failed)
    ``claimed_elsewhere``                another live process held the node's claim; nothing ran

    The last two are *non-runs*: the attempt is kept as a record of the submission, but it says
    nothing about the node, so status derivation ignores it (see below).

Node statuses
    A node's status is derived (never typed) from its attempts and its parents:

    ``succeeded``    some attempt succeeded, or the controller has seen the node's complete
                     artifact (its completion marker) whatever made it
    the latest attempt's status, if there is an attempt and none succeeded (non-runs ignored)
    ``blocked``      no attempt yet and a parent has failed or is itself blocked
    ``waiting``      no attempt yet and a parent has not succeeded yet
    ``ready``        no attempt yet and every parent has succeeded (a node without
                     parents is always ready)

Selection groups (names usable wherever a status is requested)
    ``any``            everything
    ``not_succeeded``  every status except ``succeeded``
    ``pending``        no attempt exists: ``waiting``, ``ready`` or ``blocked``
    ``active``         ``submitting``, ``submitted`` or ``running``
    ``failed``         every ``failed_*`` status, ``not_started_due_to_group_failure``
                       and ``submission_failed``
    ``not_run``        ``blocked_by_parent`` and ``claimed_elsewhere``

Plan statuses
    ``created``               written, not submitted
    ``submitted``             every array was submitted
    ``partially_submitted``   ``sbatch`` failed for an array; the arrays before it were submitted
    ``run_locally``           executed by ``simmgr run --local``
"""

from __future__ import annotations

from typing import Iterable, Mapping

SUBMITTING = "submitting"
SUBMITTED = "submitted"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED_OOM = "failed_oom"
FAILED_TIMEOUT = "failed_timeout"
FAILED_NODE = "failed_node"
FAILED_SIMULATOR_ERROR = "failed_simulator_error"
FAILED_VALIDATION = "failed_validation"
FAILED_UNKNOWN = "failed_unknown"
NOT_STARTED = "not_started_due_to_group_failure"
SUBMISSION_FAILED = "submission_failed"
BLOCKED_BY_PARENT = "blocked_by_parent"
CLAIMED_ELSEWHERE = "claimed_elsewhere"

WAITING = "waiting"
READY = "ready"
BLOCKED = "blocked"

ACTIVE = frozenset({SUBMITTING, SUBMITTED, RUNNING})
FAILED = frozenset(
    {
        FAILED_OOM,
        FAILED_TIMEOUT,
        FAILED_NODE,
        FAILED_SIMULATOR_ERROR,
        FAILED_VALIDATION,
        FAILED_UNKNOWN,
        NOT_STARTED,
        SUBMISSION_FAILED,
    }
)
UNATTEMPTED = frozenset({WAITING, READY, BLOCKED})
NOT_RUN = frozenset({BLOCKED_BY_PARENT, CLAIMED_ELSEWHERE})

ATTEMPT_STATUSES = frozenset({SUCCEEDED}) | ACTIVE | FAILED | NOT_RUN
NODE_STATUSES = ATTEMPT_STATUSES | UNATTEMPTED

ANY = "any"
NOT_SUCCEEDED = "not_succeeded"
PENDING = "pending"
GROUPS: Mapping[str, frozenset[str]] = {
    ANY: NODE_STATUSES,
    NOT_SUCCEEDED: NODE_STATUSES - {SUCCEEDED},
    PENDING: UNATTEMPTED,
    "active": ACTIVE,
    "failed": FAILED,
    "not_run": NOT_RUN,
}

PLAN_CREATED = "created"
PLAN_SUBMITTED = "submitted"
PLAN_PARTIALLY_SUBMITTED = "partially_submitted"
PLAN_RUN_LOCALLY = "run_locally"
PLAN_STATUSES = frozenset({PLAN_CREATED, PLAN_SUBMITTED, PLAN_PARTIALLY_SUBMITTED, PLAN_RUN_LOCALLY})


def is_status(value: str) -> bool:
    return value in NODE_STATUSES


def matches(actual: str, requested: str) -> bool:
    """Whether a status satisfies a requested status or selection group."""
    if requested in GROUPS:
        return actual in GROUPS[requested]
    if requested not in NODE_STATUSES:
        raise ValueError(f"unknown status or status group: {requested!r}")
    return actual == requested


def derive_node_status(
    attempt_statuses: Iterable[str], parent_statuses: Iterable[str], artifact_complete: bool = False
) -> str:
    """The status of a node from its attempts (oldest first), its parents' statuses, and whether
    the controller has recorded a complete artifact for it. Non-run attempts are ignored."""
    attempts = [a for a in attempt_statuses if a not in NOT_RUN]
    if artifact_complete or SUCCEEDED in attempts:
        return SUCCEEDED
    if attempts:
        return attempts[-1]
    parents = list(parent_statuses)
    if any(p in FAILED or p == BLOCKED for p in parents):
        return BLOCKED
    if all(p == SUCCEEDED for p in parents):
        return READY
    return WAITING
