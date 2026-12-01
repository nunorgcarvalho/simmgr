"""View models of the panels and of the plans: study (3.4), node (3.5), attempt and log (3.6),
plans and one plan as lanes by wave, an array opened to its groups (4.3), and a drawable graph of a selection (4.4).

Each function returns the body of one response (without the freshness fields, which the server
adds). Nothing here writes; files are read through :mod:`simmgr.dash.files`.
"""

from __future__ import annotations

import re
import shlex
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import status as st
from . import files
from .facts import counts_of, rss_trusted, state_of
from .problems import _failed_ancestors, add_config_warning, claim_state, select_command
from .tree import key_id
from .where import Evaluator

if TYPE_CHECKING:
    from .facts import View
    from .projects import Project
    from .slurmwatch import SlurmWatch

GRAPH_LIMIT = 400
MAX_SBATCH_BYTES = 100_000
TASK_PRECEDENCE = ("failed", "running", "queued", "blocked", "pending", "done")
_EVENT_COMMON = {"timestamp", "event", "attempt_id", "node_id", "kind", "plan_id", "group_id", "array_id", "host", "pid",
                 "slurm_job_id"}


class NotFound(KeyError):
    """No such study, node, attempt or plan in the project."""


def _q(text: Any) -> str:
    return shlex.quote(str(text))


def _ref(view: "View", node: str, input_name: str | None = None) -> dict[str, Any]:
    return {"node": node, "kind": view.facts.nodes[node]["kind"], "status": view.status(node), "state": view.state(node),
            "live": view.live(node), "input": input_name}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _seconds_since(stamp: str | None) -> float | None:
    if not stamp:
        return None
    try:
        then = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return max(0.0, (_now() - then).total_seconds())


def _summary(view: "View", node: str) -> dict[str, Any] | None:
    text = view.facts.nodes[node].get("summary_json")
    found = files.read_json_text(text) if text else None
    return found if isinstance(found, dict) else None


# --- study -------------------------------------------------------------------------------------------------


def study(project: "Project", view: "View", study_id: str) -> dict[str, Any]:
    facts = view.facts
    if study_id not in facts.studies:
        matches = [s for s in facts.studies if s.startswith(study_id)]
        if len(matches) != 1:
            raise NotFound(f"no study {study_id!r} in project {project.id}")
        study_id = matches[0]
    s = facts.studies[study_id]
    members = {}
    for role, node in facts.study_nodes.get(study_id, ()):
        members.setdefault(node, role)
    nodes = []
    n_records = n_errors = None
    for node, role in members.items():
        summary = _summary(view, node)
        if summary:
            if isinstance(summary.get("n_records"), int):
                n_records = (n_records or 0) + summary["n_records"]
            if isinstance(summary.get("n_errors"), int):
                n_errors = (n_errors or 0) + summary["n_errors"]
        nodes.append({"node": node, "role": role, "kind": facts.nodes[node]["kind"], "status": view.status(node),
                      "state": view.state(node), "live": view.live(node),
                      "parents": [p for _, p in facts.parents.get(node, ())],
                      "other_studies": len(facts.node_studies.get(node, ())) - 1, "summary": summary})
    edges = [{"child": c, "input": i, "parent": p} for c in members for i, p in facts.parents.get(c, ())]
    return {
        "study": {"study": study_id, "sheet": {"id": s["sheet_id"], "name": s["sheet_name"]}, "set": s["set"],
                  "axes": s["axes"], "replicates": s["replicates"],
                  "labels": {k: (v[0] if len(v) == 1 else v) for k, v in s["labels"].items()},
                  "spec_digest": s["spec_digest"], "created_at": s["created_at"]},
        "counts": counts_of(view.state(n) for n in members),
        "nodes": nodes, "edges": edges, "records": {"n_records": n_records, "n_errors": n_errors},
        "commands": [{"label": "List this study's nodes",
                      "command": select_command(project.config_path, f"study={study_id}"),
                      "note": None}],
    }


# --- node --------------------------------------------------------------------------------------------------


def explain(view: "View", node: str, slurm: "SlurmWatch | None" = None) -> dict[str, Any]:
    """Why the node is in its state, in words, with the nodes the words name."""
    facts = view.facts
    status = view.status(node)
    latest = view.latest_attempt(node)
    refs: list[dict[str, Any]] = []
    if status == st.SUCCEEDED:
        text = f"succeeded on attempt {latest['attempt']}" if latest and latest["status"] == st.SUCCEEDED \
            else "succeeded: its complete artifact is recorded"
    elif status == st.WAITING:
        waiting = [(i, p) for i, p in facts.parents.get(node, ()) if view.status(p) != st.SUCCEEDED]
        refs = [_ref(view, p, i) for i, p in waiting]
        text = "waiting for " + "; ".join(f"{view.facts.nodes[p]['kind']} {p}, which is {view.status(p)}"
                                          + (" (live)" if view.live(p) else "") for _, p in waiting)
    elif status == st.BLOCKED:
        roots = _failed_ancestors(view, node)
        refs = [_ref(view, r) for r in roots]
        text = "blocked: " + "; ".join(f"ancestor {facts.nodes[r]['kind']} {r} failed ({view.status(r)})" for r in roots)
    elif status == st.READY:
        text = "ready: every parent is done; not yet planned"
    elif latest is not None and status in (st.SUBMITTED, st.SUBMITTING):
        text = (f"submitted in {latest['plan_id']}, {latest['array_id']} (job {latest['slurm_job_id']}, task "
                f"{latest['slurm_array_task_id']}); not started")
        reason = _pending_reason(slurm, latest)
        if reason:
            text += f"; Slurm says {reason}"
    elif latest is not None and status == st.RUNNING:
        elapsed = _seconds_since(latest.get("started_at"))
        limit = (latest.get("allocated_time_minutes") or 0) * 60
        text = f"running on job {latest['slurm_job_id']} task {latest['slurm_array_task_id']}"
        if elapsed is not None:
            text += f" for {elapsed / 60:.0f} min" + (f" of {limit / 60:.0f}" if limit else "")
    elif latest is not None and status in st.FAILED:
        text = f"failed: {status} on attempt {latest['attempt']}"
        details = [str(latest["exit_reason"])] if latest.get("exit_reason") else []
        if latest.get("exit_code") is not None:
            details.append(f"exit code {latest['exit_code']}")
        if latest.get("allocated_ram_gb") is not None:
            peak = latest.get("max_rss_gb")
            details.append(f"{latest['allocated_ram_gb']:g} GB allocated" +
                           (f", peak {peak:.2f} GB ({latest.get('max_rss_source')})" if peak is not None and rss_trusted(latest)
                            else ""))
        if details:
            text += " (" + "; ".join(details) + ")"
    else:
        text = status
    if view.live(node):
        text += f" [live: {view.live_note(node)}]"
    return {"text": text, "refs": refs}


def _pending_reason(slurm: "SlurmWatch | None", attempt: dict[str, Any]) -> str | None:
    if slurm is None or not slurm.jobs:
        return None
    for j in slurm.jobs:
        if j["array_job_id"] == str(attempt.get("slurm_job_id")) and j["array_task"] == str(attempt.get("slurm_array_task_id")):
            return j["reason"]
    return None


def node_commands(project: "Project", view: "View", node: str) -> list[dict[str, Any]]:
    cfg = _q(project.config_path)
    status = view.status(node)
    out = []
    if status in st.FAILED:
        out.append({"label": "Retry it", "command": f"simmgr plan --project-config {cfg} --retry-failed --node {node}",
                    "note": "writes a plan; submit it with simmgr submit once checked"})
        out.append({"label": "Retry it with more memory",
                    "command": f"simmgr plan --project-config {cfg} --retry-failed --retry-policy oom --node {node}",
                    "note": None})
    if status != st.SUCCEEDED:
        out.append({"label": "Run it locally", "command": f"simmgr run-node --project-config {cfg} --node {node}",
                    "note": "builds it in this shell; its parents must be done"})
    latest = view.latest_attempt(node)
    if latest and latest["status"] in st.ACTIVE and latest.get("slurm_job_id"):
        task = latest.get("slurm_array_task_id")
        job = f"{latest['slurm_job_id']}_{task}" if task not in (None, "") else str(latest["slurm_job_id"])
        out.append({"label": "Cancel its job", "command": f"scancel {job}",
                    "note": "cancels the whole array task, which may hold other nodes of its group"})
    out.append({"label": "Show its directory", "command": f"ls -la {_q(Path(project.nodes_dir) / node)}", "note": None})
    for command in out:
        add_config_warning(command, view, project.config_path, [node])
    return out


def timeline(project: "Project", view: "View", node: str) -> list[dict[str, Any]]:
    out = []
    for event in files.events(project.nodes_dir, node):
        if not event.get("timestamp") or not event.get("event"):
            continue
        detail = {k: v for k, v in event.items() if k not in _EVENT_COMMON and k != "owner"}
        out.append({"time": event["timestamp"], "event": event["event"], "source": "events",
                    "attempt_id": event.get("attempt_id"), "detail": detail})
    for a in view.attempts_of(node):
        if a.get("submitted_at"):
            out.append({"time": a["submitted_at"], "event": "submitted", "source": "attempt", "attempt_id": a["attempt_id"],
                        "detail": {"plan": a["plan_id"], "array": a["array_id"], "slurm_job_id": a["slurm_job_id"],
                                   "array_task": a["slurm_array_task_id"]}})
        if a.get("ended_at"):
            out.append({"time": a["ended_at"], "event": "ended", "source": "attempt", "attempt_id": a["attempt_id"],
                        "detail": {"status": a["status"], "exit_code": a["exit_code"], "live": a["_live"]}})
    out.sort(key=lambda e: (e["time"], 0 if e["source"] == "attempt" and e["event"] == "submitted" else 1))
    return out


def node(project: "Project", view: "View", node_id: str, slurm: "SlurmWatch | None" = None) -> dict[str, Any]:
    facts = view.facts
    if node_id not in facts.nodes:
        matches = [n for n in facts.nodes if n.startswith(node_id)]
        if len(matches) != 1:
            raise NotFound(f"no node {node_id!r} in project {project.id}")
        node_id = matches[0]
    info = facts.nodes[node_id]
    marker = files.marker(project.nodes_dir, node_id) if info.get("artifact_path") or view.status(node_id) == st.SUCCEEDED else None
    result = None
    if marker:
        result = {"summary": marker.get("summary") if isinstance(marker.get("summary"), dict) else _summary(view, node_id),
                  "files": [{"path": k, "size": v.get("size") if isinstance(v, dict) else None}
                            for k, v in sorted((marker.get("files") or {}).items())],
                  "created_at": marker.get("created_at"), "elapsed_seconds": marker.get("elapsed_seconds"),
                  "tool": marker.get("tool"), "tool_version": _str(marker.get("tool_version")),
                  "simmgr_version": _str(marker.get("simmgr_version"))}
    studies = facts.node_studies.get(node_id, [])
    roles = {}
    for sid in studies[:100]:
        for role, n in facts.study_nodes.get(sid, ()):
            if n == node_id:
                roles.setdefault(sid, role)
    axis_paths = sorted({k for sid in studies[:100] for k in facts.studies[sid]["axes"]})
    claim = claim_state(project.nodes_dir, node_id)
    return {
        "node": {"node": node_id, "digest": info["digest"], "kind": info["kind"], "tool": info["tool"],
                 "schema": info["schema"], "behavior": info["behavior"], "status": view.status(node_id),
                 "state": view.state(node_id), "live": view.live(node_id), "live_note": view.live_note(node_id),
                 "attempt_count": len(facts.node_attempts.get(node_id, ())), "artifact_path": info.get("artifact_path"),
                 "first_seen_at": info["first_seen_at"], "updated_at": info["updated_at"],
                 "tool_version": result["tool_version"] if result else None},
        "explain": explain(view, node_id, slurm),
        "parents": [_ref(view, p, i) for i, p in facts.parents.get(node_id, ())],
        "children": [_ref(view, c, i) for i, c in facts.children.get(node_id, ())],
        "studies": {"total": len(studies),
                    "items": [{"study": sid, "role": roles.get(sid, ""), "set": facts.studies[sid]["set"],
                               "sheet": facts.studies[sid]["sheet_name"]} for sid in studies[:100]]},
        "spec": files.spec(project.nodes_dir, node_id), "axis_paths": axis_paths, "result": result,
        "attempts": [view.attempt_row(a) for a in reversed(facts.node_attempts.get(node_id, []))],
        "timeline": timeline(project, view, node_id), "claim": claim,
        "commands": node_commands(project, view, node_id),
    }


def _str(value: Any) -> str | None:
    return None if value is None else str(value)


# --- attempt and log ------------------------------------------------------------------------------------------


def _attempt(view: "View", project: "Project", attempt_id: str) -> dict[str, Any]:
    if attempt_id not in view.facts.attempts:
        raise NotFound(f"no attempt {attempt_id!r} in project {project.id}")
    return view.attempt(attempt_id)


def _group_order(project: "Project", view: "View", plan_id: str | None) -> dict[str, int]:
    plan = view.facts.plans.get(plan_id or "")
    if not plan or not plan.get("dir"):
        return {}
    cache = plan.setdefault("_group_order", None)
    if cache is None:
        cache = {}
        for row in _tsv(Path(plan["dir"]) / "groups.tsv"):
            try:
                cache[row.get("attempt_id") or ""] = int(row.get("group_order") or 0)
            except ValueError:
                continue
        plan["_group_order"] = cache
    return cache


def _tsv(path: Path) -> list[dict[str, str]]:
    from ..tsv import read_tsv

    try:
        return read_tsv(path) if path.is_file() else []
    except (OSError, ValueError):
        return []


def attempt(project: "Project", view: "View", attempt_id: str) -> dict[str, Any]:
    a = _attempt(view, project, attempt_id)
    facts = view.facts
    members = [x for x in facts.attempts.values()
               if x["plan_id"] == a["plan_id"] and x["group_id"] == a["group_id"]] if a["plan_id"] and a["group_id"] else [a]
    order = _group_order(project, view, a["plan_id"])
    group_members = [{"node": m["node_id"], "attempt_id": m["attempt_id"], "kind": facts.nodes[m["node_id"]]["kind"],
                      "status": view.attempt(m["attempt_id"])["status"],
                      "state": state_of(view.attempt(m["attempt_id"])["status"]), "order": order.get(m["attempt_id"])}
                     for m in members]
    group_members.sort(key=lambda m: (m["order"] is None, m["order"] or 0, m["attempt_id"]))
    streams = []
    for stream in files.STREAMS:
        try:
            path = files.safe_stream(project.config, a, stream)
        except files.Refused:
            streams.append({"stream": stream, "available": False, "path": None, "size": None, "shared_by": len(members)})
            continue
        exists = path is not None and path.is_file()
        streams.append({"stream": stream, "available": exists, "path": files.relative(project.config, path) if path else None,
                        "size": files.size(path) if exists else None, "shared_by": len(members)})
    try:
        group_path = files.safe_stream(project.config, a, "group")
    except files.Refused:
        group_path = None
    commands = [{"label": "Show the error file",
                 "command": f"tail -n 100 {_q(files.stream_path(project.config, a, 'err'))}", "note": None}] \
        if files.stream_path(project.config, a, "err") else []
    commands += node_commands(project, view, a["node_id"])
    return {"attempt": view.attempt_row(attempt_id), "group_members": group_members,
            "group_log": files.group_log(group_path, attempt_id), "streams": streams,
            "assessment": dict(facts.assessment[attempt_id]) if attempt_id in facts.assessment else None,
            "commands": commands}


def log(project: "Project", view: "View", attempt_id: str, stream: str, tail: int = 200) -> dict[str, Any]:
    """The tail of one log of an attempt. Raises :class:`files.Refused` for a path outside the
    project, ``ValueError`` for an unknown stream, :class:`NotFound` when there is no such file."""
    a = _attempt(view, project, attempt_id)
    if stream == "events":
        from ..nodestore import events_path

        path = files.inside(project.root, events_path(project.nodes_dir, a["node_id"]))
    else:
        path = files.safe_stream(project.config, a, stream)
    if path is None or not path.is_file():
        raise NotFound(f"no {stream} log for attempt {attempt_id}")
    lines, truncated = files.tail(path, tail)
    shared = [m["node_id"] for m in view.facts.attempts.values()
              if a["plan_id"] and m["plan_id"] == a["plan_id"] and m["group_id"] == a["group_id"]] or [a["node_id"]]
    return {"attempt": attempt_id, "stream": stream, "path": files.relative(project.config, path),
            "size": files.size(path) or 0, "tail": max(1, min(int(tail), files.MAX_TAIL_LINES)), "truncated": truncated,
            "lines": lines, "shared_by": sorted(set(shared)) if stream in ("out", "err", "group") else [a["node_id"]]}


# --- plans --------------------------------------------------------------------------------------------------


def _selection_text(view: "View", selection: str | None) -> str | None:
    """The plan's selection with sheet ids named (``sheet=0fe6a20e`` is ``sheet=psgw-pilot-light``)."""
    if not selection:
        return selection

    def name(match: "re.Match[str]") -> str:
        found = [s["name"] for sid, s in view.facts.sheets.items() if s.get("name") and sid.startswith(match.group(1))]
        return f"sheet={found[0]}" if len(found) == 1 else match.group(0)

    return re.sub(r"sheet=([0-9a-f]{6,})\b", name, selection)


def _plan_row(view: "View", plan_id: str) -> dict[str, Any]:
    plan = view.facts.plans[plan_id]
    pj = plan.get("json") or {}
    attempts = [view.attempt(a) for a, row in view.facts.attempts.items() if row["plan_id"] == plan_id]
    alloc = sum((a["allocated_time_minutes"] or 0) * (a["allocated_cpus"] or 1) / 60.0 for a in attempts)
    used = sum((a["elapsed_seconds"] or 0) * (a["allocated_cpus"] or 1) / 3600.0 for a in attempts)
    groups = pj.get("groups")
    return {"plan_id": plan_id, "created_at": plan["created_at"], "submitted_at": plan["submitted_at"],
            "status": plan["status"], "selection": plan["selection"], "selection_text": _selection_text(view, plan["selection"]),
            "resource_model_id": plan["resource_model_id"],
            "nodes": len({a["node_id"] for a in attempts}), "arrays": len(pj.get("arrays") or []),
            "groups": groups if isinstance(groups, int) else len({a["group_id"] for a in attempts}),
            "waves": [w for w in pj.get("waves") or [] if isinstance(w, int)],
            "cpu_hours_allocated": round(alloc, 4), "cpu_hours_used": round(used, 6),
            "flags": plan["flags"] if isinstance(plan["flags"], dict) else {},
            "counts": counts_of(state_of(a["status"]) for a in attempts), "live": sum(a["_live"] for a in attempts)}


def plans(view: "View") -> dict[str, Any]:
    return {"plans": [_plan_row(view, p) for p in sorted(view.facts.plans, reverse=True)]}


def _slurm_state(slurm: "SlurmWatch | None", queue: dict[Any, Any], job: Any, index: int) -> str | None:
    """Slurm's state of one array task: the queue first, then sacct for a task that left it."""
    if not job:
        return None
    if (str(job), str(index)) in queue:
        return queue[(str(job), str(index))]["state"]
    if slurm is not None and str(job) in slurm.sacct:
        return (slurm.sacct[str(job)].get(str(index)) or {}).get("slurm_state")
    return None


def plan(project: "Project", view: "View", plan_id: str, slurm: "SlurmWatch | None" = None) -> dict[str, Any]:
    facts = view.facts
    if plan_id not in facts.plans:
        raise NotFound(f"no plan {plan_id!r} in project {project.id}")
    p = facts.plans[plan_id]
    directory = Path(p["dir"]) if p.get("dir") else None
    pj = p.get("json") or {}
    array_rows = _tsv(directory / "arrays.tsv") if directory else []
    submission = {r.get("array_id"): r for r in (_tsv(directory / "submission.tsv") if directory else [])}
    by_group: dict[str, list[dict[str, Any]]] = {}
    for a in facts.attempts.values():
        if a["plan_id"] == plan_id:
            by_group.setdefault(a["group_id"] or "", []).append(view.attempt(a["attempt_id"]))
    queue = {(j["array_job_id"], j["array_task"]): j for j in (slurm.jobs or [])} if slurm is not None else {}
    waves: dict[int, list[dict[str, Any]]] = {}
    for spec in pj.get("arrays") or []:
        array_id = spec.get("array_id")
        sub = submission.get(array_id) or {}
        job = sub.get("slurm_job_id") or next((r.get("slurm_job_id") for r in array_rows
                                               if r.get("array_id") == array_id and r.get("slurm_job_id")), None)
        tasks = []
        all_attempts = []
        for row in sorted((r for r in array_rows if r.get("array_id") == array_id),
                          key=lambda r: int(r.get("array_task_index") or 0)):
            members = by_group.get(row.get("group_id") or "", [])
            all_attempts += members
            states = {state_of(m["status"]) for m in members}
            state = next((s for s in TASK_PRECEDENCE if s in states), "pending")
            index = int(row.get("array_task_index") or 0)
            slurm_state = _slurm_state(slurm, queue, job, index)
            tasks.append({"index": index, "group_id": row.get("group_id") or "", "state": state,
                          "slurm_state": slurm_state, "nodes": len(members), "live": any(m["_live"] for m in members)})
        elapsed = [m["elapsed_seconds"] for m in all_attempts if m["elapsed_seconds"] is not None]
        for m in all_attempts:  # a running attempt's elapsed time so far
            if m["status"] == st.RUNNING and m.get("started_at"):
                since = _seconds_since(m["started_at"])
                if since is not None:
                    elapsed.append(since)
        peaks = [m["max_rss_gb"] for m in all_attempts if rss_trusted(m)]
        reasons = sorted({j["reason"] for (aj, _), j in queue.items() if job and aj == str(job) and j.get("reason")})
        wave = spec.get("wave") if isinstance(spec.get("wave"), int) else 0
        waves.setdefault(wave, []).append({
            "array_id": array_id, "slurm_job_id": str(job) if job else None,
            "request": {"time_minutes": spec.get("time_minutes"), "ram_gb": spec.get("ram_gb"), "cpus": spec.get("cpus")},
            "tasks": int(spec.get("tasks") or len(tasks)), "task_states": tasks,
            "counts": counts_of(state_of(m["status"]) for m in all_attempts),
            "longest_elapsed_seconds": max(elapsed, default=None),
            "limit_seconds": float(spec["time_minutes"]) * 60 if isinstance(spec.get("time_minutes"), (int, float)) else None,
            "largest_peak_gb": max(peaks, default=None),
            "depends_on": [str(d) for d in spec.get("depends_on") or []],
            "depends_on_jobs": [str(d) for d in spec.get("depends_on_jobs") or []],
            "pending_reason": ", ".join(reasons) if reasons else None,
            "submission": {"status": sub.get("status") or None, "error": sub.get("error") or None},
        })
    skipped = [{"node": r.get("node_id") or "", "kind": r.get("kind") or "", "reason": r.get("reason") or ""}
               for r in (_tsv(directory / "skipped_nodes.tsv") if directory else [])]
    sbatch = None
    if directory and (directory / "sbatch_commands.sh").is_file():
        sbatch = (directory / "sbatch_commands.sh").read_text(encoding="utf-8", errors="replace")[:MAX_SBATCH_BYTES]
    return {"plan": _plan_row(view, plan_id),
            "waves": [{"wave": w, "arrays": arrays} for w, arrays in sorted(waves.items())],
            "skipped": skipped, "sbatch_commands": sbatch}


def plan_array(project: "Project", view: "View", plan_id: str, array_id: str,
               slurm: "SlurmWatch | None" = None) -> dict[str, Any]:
    """One array of a plan opened to its groups (array tasks) and each group's node attempts (4.3)."""
    facts = view.facts
    if plan_id not in facts.plans:
        raise NotFound(f"no plan {plan_id!r} in project {project.id}")
    p = facts.plans[plan_id]
    directory = Path(p["dir"]) if p.get("dir") else None
    spec = next((s for s in (p.get("json") or {}).get("arrays") or [] if s.get("array_id") == array_id), None)
    rows = sorted((r for r in (_tsv(directory / "arrays.tsv") if directory else []) if r.get("array_id") == array_id),
                  key=lambda r: int(r.get("array_task_index") or 0))
    if spec is None and not rows:
        raise NotFound(f"no array {array_id!r} in plan {plan_id!r} of project {project.id}")
    submission = {r.get("array_id"): r for r in (_tsv(directory / "submission.tsv") if directory else [])}
    job = (submission.get(array_id) or {}).get("slurm_job_id") or next(
        (r.get("slurm_job_id") for r in rows if r.get("slurm_job_id")), None)
    queue = {(j["array_job_id"], j["array_task"]): j for j in (slurm.jobs or [])} if slurm is not None else {}
    order = _group_order(project, view, plan_id)
    by_group: dict[str, list[dict[str, Any]]] = {}
    for a in facts.attempts.values():
        if a["plan_id"] == plan_id and a["array_id"] == array_id:
            by_group.setdefault(a["group_id"] or "", []).append(view.attempt(a["attempt_id"]))
    groups = []
    for row in rows:
        members = sorted(by_group.get(row.get("group_id") or "", []),
                         key=lambda m: (order.get(m["attempt_id"]) is None, order.get(m["attempt_id"]) or 0, m["attempt_id"]))
        states = {state_of(m["status"]) for m in members}
        index = int(row.get("array_task_index") or 0)
        groups.append({"index": index, "group_id": row.get("group_id") or "",
                       "state": next((s for s in TASK_PRECEDENCE if s in states), "pending"),
                       "slurm_state": _slurm_state(slurm, queue, job, index),
                       "live": any(m["_live"] for m in members),
                       "attempts": [view.attempt_row(m["attempt_id"]) for m in members]})
    return {"plan_id": plan_id, "array_id": array_id, "slurm_job_id": str(job) if job else None, "groups": groups}


# --- graph --------------------------------------------------------------------------------------------------


def depth_of(view: "View") -> dict[str, int]:
    """Each node's column: 0 for a node without parents, else one more than its deepest parent."""
    facts = view.facts
    cache = getattr(facts, "_depths", None)
    if cache is None:
        cache = {}
        for start in facts.nodes:
            if start in cache:
                continue
            stack = [(start, False)]
            while stack:
                current, done = stack.pop()
                if current in cache:
                    continue
                parents = [p for _, p in facts.parents.get(current, ())]
                if done or all(p in cache for p in parents):
                    cache[current] = 1 + max((cache[p] for p in parents), default=-1)
                else:
                    stack.append((current, True))
                    stack.extend((p, False) for p in parents if p not in cache)
        facts._depths = cache
    return cache


def graph(project: "Project", view: "View", where: str | None, limit: int = GRAPH_LIMIT) -> dict[str, Any]:
    nodes = sorted({p[1] for p in Evaluator(view, project.nodes_dir).select(where)})
    base = {"where": where, "size": len(nodes), "limit": limit}
    if len(nodes) > limit:
        return {**base, "refused": True, "reason": f"{len(nodes)} nodes is more than {limit}; narrow the selection",
                "nodes": [], "edges": []}
    chosen = set(nodes)
    depth = depth_of(view)
    return {**base, "refused": False, "reason": None,
            "nodes": [{"node": n, "kind": view.facts.nodes[n]["kind"], "status": view.status(n), "state": view.state(n),
                       "live": view.live(n), "column": depth.get(n, 0)} for n in nodes],
            "edges": [{"child": c, "input": i, "parent": p} for c in nodes for i, p in view.facts.parents.get(c, ())
                      if p in chosen]}


__all__ = ["NotFound", "study", "node", "attempt", "log", "plans", "plan", "graph", "explain", "key_id"]
