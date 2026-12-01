"""Problems: things that need a decision, each with where it is and what to type (design 4.1).

This module has the per-node problem codes the tree counts, and the project list of the problems
the registry, the plans, the claims and the live overlay show. Every row names the nodes (up to
50), a ``--where`` expression that selects them, and the command to copy; version 1 runs nothing.

Rows of 4.1 found here: ``oom``, ``timeout``, ``tool_error`` (simulator, validation, node, unknown,
group failure, submission), ``blocked``, ``finished_with_errors``, ``plan_partly_submitted``,
``stale_claim``, ``ended_not_collected``, ``pending_long`` and ``sidecar_error``. ``at_ceiling``,
``attempts_exhausted``, ``other_version`` and ``time_capped`` need the retry rules, the tool and
the plan flags; they are left to the problems page (task D5).
"""

from __future__ import annotations

import json
import shlex
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

from .. import status as st

if TYPE_CHECKING:
    from .facts import View

MAX_NODES = 50
ENDED_NOT_COLLECTED_MINUTES = 10
PENDING_LONG_MINUTES = 60

TOOL_ERRORS = st.FAILED - {st.FAILED_OOM, st.FAILED_TIMEOUT}


def node_problem(view: "View", node: str) -> str | None:
    """The problem a node carries by itself: its latest real attempt failed, or it finished with errors."""
    status = view.status(node)
    if status == st.FAILED_OOM:
        return "oom"
    if status == st.FAILED_TIMEOUT:
        return "timeout"
    if status in st.FAILED:
        return "tool_error"
    if status == st.SUCCEEDED and _n_errors(view.facts.nodes[node].get("summary_json")):
        return "finished_with_errors"
    return None


def _n_errors(summary_json: str | None) -> int:
    if not summary_json or "n_errors" not in summary_json:
        return 0
    try:
        value = json.loads(summary_json).get("n_errors")
    except (ValueError, AttributeError):
        return 0
    return value if isinstance(value, int) and value > 0 else 0


def _q(text: str) -> str:
    return shlex.quote(text)


def select_command(config_path: str, where: str | None) -> str:
    return f"simmgr select --project-config {_q(config_path)}" + (f" --where {_q(where)}" if where else "")


def _retry_command(config_path: str, where: str, policy: str | None) -> dict[str, Any]:
    nodes = f"<(simmgr select --project-config {_q(config_path)} --where {_q(where)})"
    command = f"simmgr plan --project-config {_q(config_path)} --retry-failed --nodes-file {nodes}"
    if policy:
        command += f" --retry-policy {policy}"
    return {"label": "Plan a retry" + (f" ({policy} policy)" if policy else ""), "command": command,
            "note": "writes a plan; submit it with simmgr submit --plan <id> once checked"}


def _row(project: str, code: str, title: str, detail: str, severity: str, nodes: list[str], where: str | None,
         command: dict[str, Any] | None, evidence: str | None = None, count: int | None = None) -> dict[str, Any]:
    return {"project": project, "code": code, "title": title, "detail": detail, "severity": severity,
            "count": len(nodes) if count is None else count, "nodes": sorted(nodes)[:MAX_NODES], "where": where,
            "command": command, "evidence": evidence}


def _minutes_since(stamp: str | None, now: datetime) -> float | None:
    if not stamp:
        return None
    try:
        then = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return (now - then).total_seconds() / 60.0


def project_problems(view: "View", project_id: str, config_path: str, nodes_dir: Path | None = None,
                     queue_jobs: Iterable[dict[str, Any]] = (), sidecar_problems: Iterable[Any] = (),
                     now: datetime | None = None) -> list[dict[str, Any]]:
    """The problems of one project, most severe first."""
    now = now or datetime.now(timezone.utc)
    facts = view.facts
    out: list[dict[str, Any]] = []
    by_status: dict[str, list[str]] = {}
    for node in facts.nodes:
        by_status.setdefault(view.status(node), []).append(node)

    for status, code, title, policy in ((st.FAILED_OOM, "oom", "Out of memory", "oom"),
                                        (st.FAILED_TIMEOUT, "timeout", "Timed out", "timeout")):
        nodes = by_status.get(status, [])
        if nodes:
            where = f"status={status}"
            out.append(_row(project_id, code, title, f"{len(nodes)} node(s) whose latest attempt was {status}.",
                            "error", nodes, where, _retry_command(config_path, where, policy),
                            _attempt_evidence(view, nodes[0])))
    for status in sorted(TOOL_ERRORS):
        nodes = by_status.get(status, [])
        if nodes:
            where = f"status={status}"
            out.append(_row(project_id, "tool_error", f"Failed: {status}",
                            f"{len(nodes)} node(s) whose latest attempt was {status}; look at the error file first.",
                            "error", nodes, where, _retry_command(config_path, where, None),
                            _attempt_evidence(view, nodes[0])))

    blocked = by_status.get(st.BLOCKED, [])
    if blocked:
        roots = sorted({r for n in blocked for r in _failed_ancestors(view, n)})
        out.append(_row(project_id, "blocked", "Blocked by a failed ancestor",
                        f"{len(blocked)} node(s) held back by {len(roots)} failed ancestor(s): fix the ancestors.",
                        "warning", blocked, "status=blocked", None,
                        "failed ancestors: " + ", ".join(roots[:10]) if roots else None))

    with_errors = [n for n in by_status.get(st.SUCCEEDED, []) if _n_errors(facts.nodes[n].get("summary_json"))]
    if with_errors:
        out.append(_row(project_id, "finished_with_errors", "Finished with error rows",
                        f"{len(with_errors)} node(s) succeeded with n_errors above zero in their summary.",
                        "warning", with_errors, None, None))

    for plan_id, plan in sorted(facts.plans.items()):
        if plan["status"] == st.PLAN_PARTIALLY_SUBMITTED:
            nodes = sorted({a["node_id"] for a in facts.attempts.values() if a["plan_id"] == plan_id})
            out.append(_row(project_id, "plan_partly_submitted", f"Plan {plan_id} partly submitted",
                            "sbatch failed for an array; the arrays before it were submitted.", "error", nodes,
                            f"plan={plan_id}",
                            {"label": "See the plan's submission table",
                             "command": f"cat {_q(str(Path(plan['dir'] or '') / 'submission.tsv'))}", "note": None}))

    if nodes_dir is not None:
        stale = _stale_claims(view, nodes_dir)
        if stale:
            out.append(_row(project_id, "stale_claim", "Stale claims",
                            f"{len(stale)} node(s) hold a claim whose heartbeat is old; simmgr run-node breaks it.",
                            "warning", stale, None,
                            {"label": "Run the node (breaks a stale claim)",
                             "command": f"simmgr run-node --project-config {_q(config_path)} --node {stale[0]}",
                             "note": None}))

    ended = []
    for node in view.overlay.nodes:
        latest = view.latest_attempt(node)
        if latest and latest["_live"] and latest["status"] not in st.ACTIVE:
            age = _minutes_since(latest.get("ended_at"), now)
            if age is None or age > ENDED_NOT_COLLECTED_MINUTES:
                ended.append(node)
    if ended:
        out.append(_row(project_id, "ended_not_collected", "Ended, not collected",
                        f"{len(ended)} node(s) ended more than {ENDED_NOT_COLLECTED_MINUTES} minutes ago and the "
                        "registry does not know yet.", "info", ended, None,
                        {"label": "Collect", "command": f"simmgr collect --project-config {_q(config_path)}",
                         "note": None}))

    pending = [j for j in queue_jobs if j.get("state") == "PENDING" and (j.get("pending_minutes") or 0) > PENDING_LONG_MINUTES]
    if pending:
        reasons = sorted({j.get("reason") or "?" for j in pending})
        out.append(_row(project_id, "pending_long", "Pending for long",
                        f"{len(pending)} job(s) pending for more than {PENDING_LONG_MINUTES} minutes.", "info", [],
                        None, None, "Slurm's reasons: " + ", ".join(reasons), count=len(pending)))

    for problem in sidecar_problems:
        line = getattr(problem, "line", None)
        out.append(_row(project_id, "sidecar_error", "A sidecar file has a problem",
                        f"{getattr(problem, 'path', '?')}" + (f", line {line}" if line else "") +
                        f": {getattr(problem, 'message', problem)}", "warning", [], None, None, count=1))

    severity = {"error": 0, "warning": 1, "info": 2}
    out.sort(key=lambda r: (severity[r["severity"]], -r["count"], r["code"]))
    return out


def _attempt_evidence(view: "View", node: str) -> str | None:
    a = view.latest_attempt(node)
    if not a:
        return None
    parts = [f"attempt {a['attempt_id']}: {a['status']}"]
    if a.get("exit_reason"):
        parts.append(str(a["exit_reason"]))
    if a.get("exit_code") is not None:
        parts.append(f"exit {a['exit_code']}")
    return ", ".join(parts)


def _failed_ancestors(view: "View", node: str) -> list[str]:
    """The nearest failed ancestors that block ``node`` (walking up through blocked parents)."""
    out, seen, stack = [], set(), [p for _, p in view.facts.parents.get(node, ())]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        status = view.status(current)
        if status in st.FAILED:
            out.append(current)
        elif status == st.BLOCKED:
            stack.extend(p for _, p in view.facts.parents.get(current, ()))
    return out


def claim_state(nodes_dir: Path, node: str, now: float | None = None) -> dict[str, Any] | None:
    """The node's claim, read only: owner, heartbeat age (local clock) and whether it is stale.

    :func:`simmgr.claims.is_stale` is not used: it measures the file system's clock by touching a
    file inside the node directory, and the dashboard never writes to a project.
    """
    import time

    from ..claims import DEFAULT_STALE_AFTER, HEARTBEAT_FILE, read_owner
    from ..nodestore import claim_path

    path = claim_path(nodes_dir, node)
    try:
        if not path.is_dir():
            return None
        owner = read_owner(path)
        target = path / HEARTBEAT_FILE if owner is not None else path
        age = (now or time.time()) - target.stat().st_mtime
    except OSError:
        return None
    return {"owner": owner or {}, "heartbeat_age_seconds": round(age, 1), "stale": age > DEFAULT_STALE_AFTER}


def _stale_claims(view: "View", nodes_dir: Path) -> list[str]:
    """Nodes, not done, with a claim whose heartbeat is older than the staleness limit."""
    out = []
    for node in view.facts.nodes:
        if view.state(node) in ("done", "pending", "blocked"):
            continue
        claim = claim_state(nodes_dir, node)
        if claim and claim["stale"]:
            out.append(node)
    return out
