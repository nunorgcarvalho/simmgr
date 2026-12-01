"""Problems: things that need a decision, each with where it is and what to type (design 4.1).

This module has the per-node problem codes the tree counts, and the project list of the problems
the registry, the plans, the claims and the live overlay show. Every row names the nodes (up to
50), a ``--where`` expression that selects them, and the command to copy; version 1 runs nothing.

Rows of 4.1 found here: ``oom``, ``timeout``, ``at_ceiling``, ``tool_error`` (simulator, validation,
node, unknown, group failure, submission), ``attempts_exhausted``, ``blocked``,
``finished_with_errors``, ``plan_partly_submitted``, ``stale_claim``,
``pending_long``, ``other_version``, ``time_capped`` and ``sidecar_error``.

Nodes that ended but are not collected yet are not a problem: being behind is a matter of freshness,
shown beside the registry's age (:func:`not_collected`, design 2.4).

A node is judged by its *latest real attempt*, so a past timeout that was retried and is now queued
or running is not a problem. Each failed node lands in exactly one row, decided by simmgr's own
retry rules (:class:`simmgr.retry.RetryRules`, with the attempt counts read from the registry): at
the ceiling (``at_ceiling``: the same request would fail the same way, nothing to type), else at the
retry cap (``attempts_exhausted``: only an explicit ``--retry-failed`` goes on), else by its status
(``oom``, ``timeout``, ``tool_error``).

``other_version`` does not load the tool. The completion markers record the version that built each
artifact; the version of the most recently updated done node of a tool is taken as its current one,
and the done nodes recording another are listed. ``simmgr plan --rebuild-other-versions`` compares
with the tool's own version when it plans.
"""

from __future__ import annotations

import json
import shlex
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

from .. import status as st
from ..retry import RetryRules, RetryState

if TYPE_CHECKING:
    from .facts import View

MAX_NODES = 50
ERROR_LINES = 3  # last lines of the error file shown for a failure that needs a look
WHERE_NODES = 20  # at most this many nodes are named in a generated --where expression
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


def nodes_where(nodes: list[str], fallback: str | None) -> str | None:
    """A ``--where`` that selects exactly ``nodes`` when they are few, else the broader ``fallback``."""
    if 0 < len(nodes) <= WHERE_NODES:
        return " or ".join(f"node={n}" for n in sorted(nodes))
    return fallback


def _retry_state(view: "View", node: str, predictions: dict[tuple[str, str], dict[str, str]],
                 group_sizes: dict[tuple[str, str], int]) -> RetryState | None:
    """The retry rules' view of a failed node: runs so far and its latest real attempt with its own time."""
    attempts = view.attempts_of(node)
    latest = view.latest_attempt(node)
    if latest is None:
        return None
    never_ran = st.NOT_RUN | {st.NOT_STARTED}
    runs = sum(1 for a in attempts if a["status"] not in never_ran)
    row = dict(latest)
    key = (row.get("plan_id") or "", row.get("group_id") or "")
    if key[0] and key[1] and group_sizes.get(key, 0) > 1:
        own = (predictions.get((key[0], node)) or {}).get("allocated_time_minutes")
        if own not in (None, ""):
            group = row.get("allocated_time_minutes")
            row["own_time_minutes"] = min(float(own), float(group)) if group else float(own)
    return RetryState(runs, row)


def _limit_notes(view: "View", node: str, predictions: dict[tuple[str, str], dict[str, str]]) -> list[str]:
    """``time_capped`` / ``ram_capped`` from the plan's flag for the node's latest attempt (assessment, else prediction)."""
    latest = view.last_attempt(node)
    if latest is None:
        return []
    row = view.facts.assessment.get(latest["attempt_id"]) or predictions.get((latest.get("plan_id") or "", node)) or {}
    return [n for n in (row.get("resource_limit_status") or "").split(",") if n.endswith("_capped")]


def other_version_nodes(view: "View") -> tuple[dict[str, dict[str, str | None]], dict[str, str]]:
    """``({node: {"recorded", "current"}}, {tool: current version})`` for the done nodes recording another version."""
    facts = view.facts
    newest: dict[str, tuple[str, str]] = {}  # tool -> (updated_at, version) of its newest done node with a version
    versions: dict[str, str | None] = {}
    for node, info in facts.nodes.items():
        if view.status(node) != st.SUCCEEDED or not info.get("artifact_path"):
            continue  # a node finished but not collected has no recorded artifact to compare yet
        version = view.tool_version(node)
        versions[node] = version
        if version is not None and (info["tool"] not in newest or (info.get("updated_at") or "") >= newest[info["tool"]][0]):
            newest[info["tool"]] = (info.get("updated_at") or "", version)
    current = {tool: v for tool, (_, v) in newest.items()}
    out = {n: {"recorded": v, "current": current[facts.nodes[n]["tool"]]} for n, v in versions.items()
           if facts.nodes[n]["tool"] in current and v != current[facts.nodes[n]["tool"]]}
    return out, current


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
                     now: datetime | None = None, config: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """The problems of one project, most severe first."""
    now = now or datetime.now(timezone.utc)
    facts = view.facts
    out: list[dict[str, Any]] = []
    by_status: dict[str, list[str]] = {}
    for node in facts.nodes:
        by_status.setdefault(view.status(node), []).append(node)

    from .resources import predictions_of

    config = config or {}
    predictions = predictions_of(facts)
    group_sizes: dict[tuple[str, str], int] = {}
    for a in facts.attempts.values():
        if a.get("plan_id") and a.get("group_id"):
            key = (a["plan_id"], a["group_id"])
            group_sizes[key] = group_sizes.get(key, 0) + 1
    asked = RetryRules.from_config(config, retry_failed=True)  # refuses only at the ceiling
    capped = RetryRules.from_config(config, retry_failed=True, cap_explicit=True)  # and at the attempt cap
    sorted_nodes: dict[str, dict[str, list[str]]] = {"ceiling": {}, "exhausted": {}, "plain": {}}
    for status in sorted(st.FAILED):
        for node in by_status.get(status, []):
            state = _retry_state(view, node, predictions, group_sizes)
            if not asked.decide(status, state)[0]:
                bucket = "ceiling"
            elif not capped.decide(status, state)[0]:
                bucket = "exhausted"
            else:
                bucket = "plain"
            sorted_nodes[bucket].setdefault(status, []).append(node)

    for status, code, title, policy in ((st.FAILED_OOM, "oom", "Out of memory", "oom"),
                                        (st.FAILED_TIMEOUT, "timeout", "Timed out", "timeout")):
        nodes = sorted_nodes["plain"].get(status, [])
        if nodes:
            where = nodes_where(nodes, f"status={status}") if len(nodes) != len(by_status.get(status, [])) else f"status={status}"
            out.append(_row(project_id, code, title, f"{len(nodes)} node(s) whose latest attempt was {status}.",
                            "error", nodes, where, _retry_command(config_path, where, policy),
                            _attempt_evidence(view, nodes[0])))
    for status in sorted(TOOL_ERRORS):
        nodes = sorted_nodes["plain"].get(status, [])
        if nodes:
            where = nodes_where(nodes, f"status={status}") if len(nodes) != len(by_status.get(status, [])) else f"status={status}"
            out.append(_row(project_id, "tool_error", f"Failed: {status}",
                            f"{len(nodes)} node(s) whose latest attempt was {status}; look at the error file first.",
                            "error", nodes, where, _retry_command(config_path, where, None),
                            _attempt_evidence(view, nodes[0], config, ERROR_LINES)))

    ceiling_nodes = sorted(n for nodes in sorted_nodes["ceiling"].values() for n in nodes)
    if ceiling_nodes:
        ram = sorted_nodes["ceiling"].get(st.FAILED_OOM, [])
        time = sorted_nodes["ceiling"].get(st.FAILED_TIMEOUT, [])
        parts = []
        if ram:
            parts.append(f"{len(ram)} ran out of memory at the ceiling (resources.max_ram_gb)")
        if time:
            parts.append(f"{len(time)} timed out at the time limit (resources.max_job_time_minutes)")
        out.append(_row(project_id, "at_ceiling", "Failed at the ceiling",
                        "; ".join(parts).capitalize() + ". The same request would fail the same way: raise the limit "
                        "or change the node.", "error", ceiling_nodes, nodes_where(ceiling_nodes, None), None,
                        _attempt_evidence(view, ceiling_nodes[0])))
    exhausted = sorted(n for nodes in sorted_nodes["exhausted"].values() for n in nodes)
    if exhausted:
        cap = capped.max_attempts
        out.append(_row(project_id, "attempts_exhausted", "Attempts exhausted",
                        f"{len(exhausted)} node(s) have used retry.max_attempts ({cap}): automatic retries stop here. "
                        "A single explicit retry ignores the cap; look at why they fail first.", "error", exhausted,
                        nodes_where(exhausted, None),
                        _retry_command(config_path, nodes_where(exhausted, "status=failed") or "status=failed", None),
                        _attempt_evidence(view, exhausted[0], config, ERROR_LINES)))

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

    pending = [j for j in queue_jobs if j.get("state") == "PENDING" and (j.get("pending_minutes") or 0) > PENDING_LONG_MINUTES]
    if pending:
        reasons = sorted({j.get("reason") or "?" for j in pending})
        out.append(_row(project_id, "pending_long", "Pending for long",
                        f"{len(pending)} job(s) pending for more than {PENDING_LONG_MINUTES} minutes.", "info", [],
                        None, None, "Slurm's reasons: " + ", ".join(reasons), count=len(pending)))

    capped_nodes = {"time_capped": [], "ram_capped": []}
    for node in facts.nodes:
        if view.state(node) == "done" or node in ceiling_nodes:
            continue
        for note in _limit_notes(view, node, predictions):
            capped_nodes.setdefault(note, []).append(node)
    capped_all = sorted({n for nodes in capped_nodes.values() for n in nodes})
    if capped_all:
        parts = [f"{len(v)} for more {w} than the limit allows" for v, w in ((capped_nodes["time_capped"], "time"),
                                                                            (capped_nodes["ram_capped"], "memory")) if v]
        out.append(_row(project_id, "time_capped", "Requests capped at the limit",
                        f"{', '.join(parts).capitalize()}: the plan capped the request, so the node may fail at the "
                        "limit. Raise the limit or split the node.", "warning", capped_all, nodes_where(capped_all, None),
                        None))

    other, current = other_version_nodes(view)
    if other:
        pairs = sorted({f"{v['recorded'] or 'no version'} (now {v['current']})" for v in other.values()})
        out.append(_row(project_id, "other_version", "Built by another version",
                        f"{len(other)} done node(s) record a tool version other than the newest recorded: "
                        + ", ".join(pairs[:5]) + ". Their artifacts still count as done.", "info", sorted(other),
                        nodes_where(sorted(other), None),
                        {"label": "Plan a rebuild of the other-version nodes",
                         "command": f"simmgr plan --project-config {_q(config_path)} --rebuild-other-versions",
                         "note": "writes a plan; it lists the nodes it would rebuild and compares with the tool's own version"}))

    for problem in sidecar_problems:
        line = getattr(problem, "line", None)
        out.append(_row(project_id, "sidecar_error", "A sidecar file has a problem",
                        f"{getattr(problem, 'path', '?')}" + (f", line {line}" if line else "") +
                        f": {getattr(problem, 'message', problem)}", "warning", [], None, None, count=1))

    severity = {"error": 0, "warning": 1, "info": 2}
    out.sort(key=lambda r: (severity[r["severity"]], -r["count"], r["code"]))
    for row in out:
        add_config_warning(row.get("command"), view, config_path, row.get("nodes") or ())
        row["names"] = node_names(view, row.get("nodes") or [])
    return out


def _attempt_evidence(view: "View", node: str, config: dict[str, Any] | None = None, error_lines: int = 0) -> str | None:
    """The latest attempt's status and reason; with ``error_lines``, the last lines of its Slurm error file
    (shared by the nodes of its group), read through the dashboard's safe log path."""
    a = view.latest_attempt(node)
    if not a:
        return None
    parts = [f"attempt {a['attempt_id']}: {a['status']}"]
    if a.get("exit_reason"):
        parts.append(str(a["exit_reason"]))
    if a.get("exit_code") is not None:
        parts.append(f"exit {a['exit_code']}")
    text = ", ".join(parts)
    if error_lines and config:
        from . import files

        try:
            path = files.safe_stream(config, a, "err")
            lines = files.tail(path, error_lines)[0] if path is not None and path.is_file() else []
        except (OSError, files.Refused, KeyError, ValueError):
            lines = []
        lines = [line.rstrip() for line in lines if line.strip()]
        if lines:
            text += "\nlast lines of the error file (shared by its job's nodes):\n" + "\n".join(lines[-error_lines:])
    return text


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


def not_collected(view: "View", config_path: str) -> dict[str, Any]:
    """What the live overlay holds that the registry does not yet (design 2.4): how many nodes, and
    the command that records it. Shown with the registry's age, not as a problem."""
    count = sum(1 for n in view.overlay.nodes if n in view.facts.nodes)
    return {"count": count, "command": {"label": "Collect (records what Slurm and the logs show; safe with any of the "
                                                 "project's configs)",
                                        "command": f"simmgr collect --project-config {_q(config_path)}", "note": None,
                                        "warning": None}}


CONFIG_SENSITIVE = ("simmgr plan", "simmgr submit", "simmgr run-node")


def _same_path(a: str, b: str) -> bool:
    try:
        return Path(a).expanduser().resolve() == Path(b).expanduser().resolve()
    except (OSError, RuntimeError):
        return a == b


def _paths_text(paths: list[str], most: int = 4) -> str:
    """Config paths, short: those in one directory as ``dir/{a.yaml, b.yaml}``."""
    shown = paths[:most]
    more = ", ..." if len(paths) > most else ""
    parents = {str(Path(x).parent) for x in shown}
    if len(shown) > 1 and len(parents) == 1:
        return f"{parents.pop()}/{{{', '.join(Path(x).name for x in shown)}{more}}}"
    return ", ".join(shown) + more


def config_warning(view: "View", config_path: str, nodes: Iterable[str] = ()) -> str | None:
    """For a command that plans, submits or runs nodes: a caution when the project's plans were made
    with configs other than ``config_path`` (design 3.5). The pilot, for one, has a config per cost
    class, each with its own Slurm setup, code path and resource fallbacks, so a node must be planned
    with the config of its sheet. Names the nodes' sheets and the config of their latest plans.
    Until ``simmgr plan`` records its config (version 2), a plan's config is read from its
    ``sbatch_commands.sh``."""
    facts = view.facts
    used = sorted({p["config"] for p in facts.plans.values() if p.get("config")})
    if not used or all(_same_path(c, config_path) for c in used):
        return None
    nodes = list(nodes)
    sheets = sorted({facts.studies[s]["sheet_name"] or facts.studies[s]["sheet_id"] for n in nodes
                     for s in facts.node_studies.get(n, ()) if s in facts.studies})
    planned = sorted({facts.plans[a["plan_id"]]["config"] for n in nodes
                      if (a := view.latest_attempt(n)) and a.get("plan_id") in facts.plans
                      and facts.plans[a["plan_id"]].get("config")})
    text = (f"This project was planned with {len(used)} config{'s' if len(used) > 1 else ''} other than the one named here; "
            "use the config the sheet was planned with")
    if sheets:
        text += " (sheet" + ("s " if len(sheets) > 1 else " ") + ", ".join(sheets[:4]) + (", ..." if len(sheets) > 4 else "") + ")"
    if planned:
        text += ". The latest plan of " + ("these nodes" if len(nodes) > 1 else "this node") + " used " + \
            _paths_text(planned, 3)
    elif not nodes:
        text += ". The configs in use: " + _paths_text(used, 8)
    return text + "."


def add_config_warning(command: dict[str, Any] | None, view: "View", config_path: str, nodes: Iterable[str] = ()) -> None:
    """Set ``command["warning"]`` for a command that plans, submits or runs nodes (``collect`` is safe
    with any of a project's configs and gets none)."""
    if command and str(command.get("command", "")).startswith(CONFIG_SENSITIVE):
        command["warning"] = config_warning(view, config_path, nodes)


def node_names(view: "View", nodes: list[str]) -> dict[str, str]:
    """A name per node by what distinguishes it (design 3.3): its kind, then the label and replicate
    values that differ between these nodes ("measure · draw traits 17"). The id is shown beside it."""
    from .tree import facets

    if not nodes:
        return {}
    facts = view.facts
    each = {n: dict((k, v) for k, v in facets(view, n)) for n in nodes if n in facts.nodes}
    keys = sorted({k for f in each.values() for k in f})
    varying = [k for k in keys if len({repr(f.get(k)) for f in each.values()}) > 1]
    out = {}
    for n, f in each.items():
        parts = [facts.nodes[n]["kind"]]
        for k in varying[:3]:
            if f.get(k) is not None:
                parts.append(f"{k.split('.', 1)[1]} {f[k]}")
        out[n] = " · ".join(parts)
    return out
