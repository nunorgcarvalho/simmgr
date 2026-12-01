"""The views above the tree: the list of projects (L0, design 3.1), a project's summary (3.2), the
queue (4.2), the results (4.6), and the problems across projects (4.1).

A Slurm job belongs to a project when one of the project's attempts records its job id; jobs
that belong to no listed project form one closed group, "other jobs" (decision S5).
"""

from __future__ import annotations

import shlex
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Iterable

from .. import status as st
from .facts import counts_of, rss_trusted
from .problems import config_warning, not_collected, project_problems
from .tree import PRESETS

if TYPE_CHECKING:
    from .facts import View
    from .projects import Project, Projects
    from .slurmwatch import SlurmWatch

_PROBLEM_WORDS = {"oom": "out of memory", "timeout": "timed out", "tool_error": "failed", "blocked": "blocked",
                  "finished_with_errors": "finished with errors", "plan_partly_submitted": "plan partly submitted",
                  "stale_claim": "stale claim", "ended_not_collected": "ended, not collected",
                  "pending_long": "pending for long", "sidecar_error": "sidecar problem",
                  "at_ceiling": "at the ceiling", "attempts_exhausted": "attempts exhausted",
                  "other_version": "built by another version", "time_capped": "capped at the limit"}


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} m"
    return f"{minutes // 60} h" + (f" {minutes % 60} m" if minutes % 60 else "")


def _seconds_since(stamp: str | None) -> float | None:
    if not stamp:
        return None
    try:
        then = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - then).total_seconds())


def project_jobs(view: "View") -> set[str]:
    return {str(a["slurm_job_id"]) for a in view.facts.attempts.values() if a.get("slurm_job_id")}


def jobs_of(view: "View", slurm: "SlurmWatch | None") -> list[dict[str, Any]]:
    if slurm is None or not slurm.jobs:
        return []
    mine = project_jobs(view)
    return [j for j in slurm.jobs if (j["array_job_id"] or j["raw_id"]) in mine]


def hierarchies(card: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    """The card's hierarchies (first) and the built-in presets, and the default one's name."""
    out = []
    for h in card.get("hierarchies") or []:
        if isinstance(h, dict) and h.get("name") and isinstance(h.get("by"), list):
            unit = "attempt" if str(h.get("unit", "")).startswith("attempt") else "node"
            out.append({"name": str(h["name"]), "by": [str(b) for b in h["by"]], "unit": unit, "builtin": False})
    names = {h["name"] for h in out}
    out += [dict(p) for p in PRESETS if p["name"] not in names]
    default = card.get("default_hierarchy")
    if default not in {h["name"] for h in out}:
        default = out[0]["name"] if out and not out[0]["builtin"] else "By design"
    return out, default


def problems_of(project: "Project", view: "View", slurm: "SlurmWatch | None") -> list[dict[str, Any]]:
    return project_problems(view, project.id, project.config_path, project.nodes_dir, jobs_of(view, slurm),
                            project.sidecars().problems, config=project.config)


def summary(project: "Project", view: "View", slurm: "SlurmWatch | None") -> dict[str, Any]:
    facts = view.facts
    card = project.card()
    states = [view.state(n) for n in facts.nodes]
    counts = counts_of(states)
    running = [n for n in facts.nodes if view.status(n) == st.RUNNING]
    queued = [n for n in facts.nodes if view.state(n) == "queued"]
    longest = None
    for n in running:
        a = view.latest_attempt(n)
        elapsed = _seconds_since(a.get("started_at")) if a else None
        if a and elapsed is not None and (longest is None or elapsed > longest["elapsed_seconds"]):
            limit = a["allocated_time_minutes"]
            longest = {"node": n, "attempt_id": a["attempt_id"], "elapsed_seconds": round(elapsed, 1),
                       "limit_seconds": float(limit) * 60 if limit else None}
    waiting: dict[str, int] = {}
    for n in queued:
        a = view.latest_attempt(n)
        if a and a.get("slurm_job_id"):
            waiting[str(a["slurm_job_id"])] = waiting.get(str(a["slurm_job_id"]), 0) + 1
    waiting_on = [{"array_job": k, "count": v} for k, v in sorted(waiting.items(), key=lambda kv: -kv[1])]
    now_text = f"{len(running)} running"
    if longest:
        now_text += f" (longest {_duration(longest['elapsed_seconds'])}"
        now_text += f" of {_duration(longest['limit_seconds'])})" if longest["limit_seconds"] else ")"
    now_text += f" · {len(queued)} queued"
    if waiting_on:
        top = waiting_on[0]
        now_text += f" ({top['count']} wait on array {top['array_job']})"
    # The count is of things that need a look, as on the list of projects (L0): rows of severity
    # "info" (ended but not collected, say) are listed on the problems page and named after the
    # count, but not counted.
    problems = problems_of(project, view, slurm)
    by_code: dict[str, int] = {}
    info_by_code: dict[str, int] = {}
    for p in problems:
        into = info_by_code if p["severity"] == "info" else by_code
        into[p["code"]] = into.get(p["code"], 0) + p["count"]
    problems_text = " · ".join(f"{v} {_PROBLEM_WORDS.get(k, k)}" for k, v in by_code.items()) or "none"
    if info_by_code:
        problems_text += " (for information: " + " · ".join(
            f"{v} {_PROBLEM_WORDS.get(k, k)}" for k, v in info_by_code.items()) + ")"
    stats = view.node_stats()
    used = sum(s["used_cpu_hours"] for s in stats.values())
    alloc = sum(s["allocated_cpu_hours"] for s in stats.values())
    peak_node = max((n for n in stats if stats[n]["peak_rss_gb"] is not None), key=lambda n: stats[n]["peak_rss_gb"],
                    default=None)
    peak = stats[peak_node]["peak_rss_gb"] if peak_node else None
    peak_alloc = None
    if peak_node:
        for a in view.attempts_of(peak_node):
            if rss_trusted(a) and a["max_rss_gb"] == peak:
                peak_alloc = a["allocated_ram_gb"]
    used_text = f"{used:.1f} CPU h of {alloc:.1f} allocated"
    if peak is not None:
        used_text += f" · largest peak {peak:.1f} GB" + (f" of {peak_alloc:g}" if peak_alloc else "")
    hier, default = hierarchies(card)
    cfg = shlex.quote(project.config_path)
    return {
        "title": str(card.get("title") or project.id), "description": card.get("description"), "root": project.root,
        "config": project.config_path, "tasks": [str(t) for t in card.get("tasks") or []],
        "links": [{"label": str(l.get("label")), "href": str(l.get("href"))} for l in card.get("links") or []
                  if isinstance(l, dict) and l.get("href")],
        "counts": counts, "studies": len(facts.studies), "nodes": len(facts.nodes),
        "live": sum(1 for n in facts.nodes if view.live(n)),
        "now": {"running": len(running), "queued": len(queued), "longest_running": longest, "waiting_on": waiting_on,
                "text": now_text},
        "not_collected": not_collected(view, project.config_path),
        "problems": {"count": sum(by_code.values()), "by_code": by_code, "info": sum(info_by_code.values()),
                     "info_by_code": info_by_code, "text": problems_text},
        "used": {"cpu_hours_used": round(used, 4), "cpu_hours_allocated": round(alloc, 4), "largest_peak_gb": peak,
                 "largest_peak_allocated_gb": peak_alloc, "text": used_text},
        "hierarchies": hier, "default_hierarchy": default,
        "link_templates": {str(k): str(v) for k, v in (card.get("link_templates") or {}).items()},
        "commands": [{"label": "Collect (updates the registry from Slurm and the logs)",
                      "command": f"simmgr collect --project-config {cfg}", "note": None},
                     {"label": "Plan what is ready", "command": f"simmgr plan --project-config {cfg} --chain",
                      "note": "writes a plan; submit it with simmgr submit once checked",
                      "warning": config_warning(view, project.config_path)},
                     {"label": "List failed nodes", "command": f"simmgr select --project-config {cfg} --where status=failed",
                      "note": None}],
        "sidecar_errors": [{"file": p.path, "line": p.line, "message": p.message} for p in project.sidecars().problems],
    }


def project_row(project: "Project", slurm: "SlurmWatch | None") -> dict[str, Any]:
    """One row of L0. An unreadable project says why and nothing more."""
    from .projects import ProjectUnreadable

    base = {"id": project.id, "root": project.root, "config": project.entry.config, "fingerprint": None,
            "registry_as_of": None, "live_as_of": None, "counts": None, "studies": 0, "nodes": 0,
            "jobs": {"running": 0, "pending": 0}, "problems": 0, "cpu_hours_used": 0.0, "last_activity": None,
            "tasks": [], "sidecar_errors": [], "description": None, "title": project.id}
    try:
        card = project.card()
        base["sidecar_errors"] = [{"file": p.path, "line": p.line, "message": p.message}
                                  for p in project.sidecars().problems]
        base["title"] = str(card.get("title") or project.id)
        base["description"] = card.get("description")
        base["tasks"] = [str(t) for t in card.get("tasks") or []]
        view = project.view()
    except ProjectUnreadable as exc:
        return {**base, "readable": False, "reason": str(exc)}
    stats = view.node_stats()
    jobs = jobs_of(view, slurm)
    return {**base, "readable": True, "reason": None, **project.freshness(),
            "counts": counts_of(view.state(n) for n in view.facts.nodes), "studies": len(view.facts.studies),
            "nodes": len(view.facts.nodes),
            "jobs": {"running": sum(j["state"] == "RUNNING" for j in jobs),
                     "pending": sum(j["state"] == "PENDING" for j in jobs)},
            "problems": sum(p["count"] for p in problems_of(project, view, slurm) if p["severity"] != "info"),
            "cpu_hours_used": round(sum(s["used_cpu_hours"] for s in stats.values()), 4),
            "last_activity": max((s["last_change"] for s in stats.values() if s["last_change"]), default=None)}


def projects_page(projects: "Projects", slurm: "SlurmWatch | None") -> dict[str, Any]:
    rows = [project_row(p, slurm) for p in projects]
    queue = slurm.queue(need_fairshare=True) if slurm is not None else {"available": False, "jobs": [], "as_of": None,
                                                                         "fairshare": None}
    owned = set()
    for p in projects:
        try:
            owned |= project_jobs(p.view())
        except Exception:
            continue
    jobs = queue["jobs"]
    return {"generated_at": now_iso(),
            "queue": {"available": queue["available"], "as_of": queue["as_of"],
                      "running": sum(j["state"] == "RUNNING" for j in jobs),
                      "pending": sum(j["state"] == "PENDING" for j in jobs), "fairshare": queue["fairshare"],
                      "other_jobs": sum(1 for j in jobs if (j["array_job_id"] or j["raw_id"]) not in owned)},
            "projects": rows}


def queue_page(projects: "Projects", slurm: "SlurmWatch | None") -> dict[str, Any]:
    queue = slurm.queue(need_fairshare=True) if slurm is not None else {"available": False, "jobs": [], "as_of": None,
                                                                         "fairshare": None, "fairshare_raw": None,
                                                                         "fairshare_as_of": None}
    owner: dict[str, tuple[str, str]] = {}
    for p in projects:
        try:
            view = p.view()
            title = str(p.card().get("title") or p.id)
        except Exception:
            continue
        for job in project_jobs(view):
            owner[job] = (p.id, title)
    groups: dict[Any, dict[str, Any]] = {}
    for j in queue["jobs"]:
        job = j["array_job_id"] or j["raw_id"]
        pid, title = owner.get(job, (None, "other jobs"))
        group = groups.setdefault(pid, {"project": pid, "title": title, "closed": pid is None, "plans": {}})
        plan = group["plans"].setdefault(j["plan"] if pid else None, {})
        arr = plan.setdefault(j["array"] if pid else None, {"array": j["array"] if pid else None,
                                                            "array_job_id": j["array_job_id"] if pid else None, "jobs": []})
        arr["jobs"].append({"job_id": j["job_id"], "array_job_id": j["array_job_id"], "array_task": j["array_task"],
                            "name": j["name"], "state": j["state"], "reason": j["reason"],
                            "elapsed_seconds": j["elapsed_seconds"], "limit_seconds": j["limit_seconds"],
                            "node": j["node"], "start_estimate": j["start_estimate"], "project": pid,
                            "plan": j["plan"] if pid else None, "array": j["array"] if pid else None})
    out_groups = []
    for pid in sorted(groups, key=lambda k: (k is None, str(k))):
        g = groups[pid]
        out_groups.append({"project": g["project"], "title": g["title"], "closed": g["closed"],
                           "plans": [{"plan": plan, "arrays": list(arrays.values())}
                                     for plan, arrays in sorted(g["plans"].items(), key=lambda kv: str(kv[0]))]})
    fairshare = None
    if queue.get("fairshare") is not None or queue.get("fairshare_raw"):
        fairshare = {"value": queue.get("fairshare"), "as_of": queue.get("fairshare_as_of"), "raw": queue.get("fairshare_raw")}
    jobs = queue["jobs"]
    return {"available": queue["available"], "as_of": queue["as_of"], "fairshare": fairshare,
            "starts_as_of": queue["as_of"],
            "totals": {"running": sum(j["state"] == "RUNNING" for j in jobs),
                       "pending": sum(j["state"] == "PENDING" for j in jobs)},
            "groups": out_groups}


def results(project: "Project", view: "View", by: str | None = None, where: str | None = None) -> dict[str, Any]:
    """Records exported and error rows per node kind and, when ``by`` names a dimension, per group of that
    dimension (the first level of the tree) and kind, from the nodes' summaries; then the tools' panels.

    A group counts distinct nodes, as the tree does; a node with several values of a label sits in each.
    """
    from . import tree
    from .detail import _summary
    from .where import Evaluator

    facts = view.facts

    def blank(kind: str) -> dict[str, Any]:
        return {"kind": kind, "nodes": 0, "done": 0, "n_records": None, "n_errors": None}

    def add(row: dict[str, Any], node: str) -> None:
        row["nodes"] += 1
        if view.status(node) == st.SUCCEEDED:
            row["done"] += 1
            summary = _summary(view, node) or {}
            for key in ("n_records", "n_errors"):
                if isinstance(summary.get(key), int):
                    row[key] = (row[key] or 0) + summary[key]

    kinds: dict[str, dict[str, Any]] = {}
    for n, info in facts.nodes.items():
        add(kinds.setdefault(info["kind"], blank(info["kind"])), n)
    groups: list[dict[str, Any]] = []
    if by:
        pairs = Evaluator(view, project.nodes_dir).select(where or None)
        values = tree.dimension_function(view, by, "node")
        members: dict[str, tuple[Any, set[str]]] = {}
        for pair in pairs:
            for value in values(pair):
                members.setdefault(tree.key_id(value), (value, set()))[1].add(pair[1])
        for key, nodes in sorted(members.values(), key=lambda kv: tree.natural(kv[0])):
            total = blank("")
            per_kind: dict[str, dict[str, Any]] = {}
            for n in sorted(nodes):
                add(total, n)
                add(per_kind.setdefault(facts.nodes[n]["kind"], blank(facts.nodes[n]["kind"])), n)
            del total["kind"]
            groups.append({"key": key, "dimension": by, **total, "kinds": [per_kind[k] for k in sorted(per_kind)]})
    side = project.sidecars()
    panel_files = set(project.entry.panels)
    return {"kinds": [kinds[k] for k in sorted(kinds)], "by": by or None, "groups": groups,
            "panels": [dict(p.data) for p in side.panels],
            "panel_errors": [{"file": p.path, "line": p.line, "message": p.message} for p in side.problems
                             if p.path in panel_files]}


def all_problems(projects: "Projects", slurm: "SlurmWatch | None") -> dict[str, Any]:
    out = []
    for p in projects:
        try:
            out += problems_of(p, p.view(), slurm)
        except Exception:
            continue
    return {"generated_at": now_iso(), "problems": out}


__all__: Iterable[str] = ["summary", "project_row", "projects_page", "queue_page", "results", "all_problems",
                          "hierarchies"]


FIND_LIMIT = 20


def find(projects: "Projects", text: str) -> dict[str, Any]:
    """The search box of the top bar (design 3.2): what ``text`` names, across projects. A node by a
    prefix of its id, a study by a prefix of its id, an attempt by its Slurm job id (``123`` or
    ``123_4``), a sheet by its name (or a part of it). Each match says where it opens."""
    from .problems import node_names
    from .projects import ProjectUnreadable

    q = (text or "").strip()
    out: list[dict[str, Any]] = []
    if len(q) < 3:
        return {"q": q, "matches": [], "truncated": False}
    job, _, task = q.partition("_")
    for project in projects:
        try:
            view = project.view()
        except ProjectUnreadable:
            continue
        facts = view.facts
        nodes = sorted(n for n in facts.nodes if n.startswith(q))
        names = node_names(view, nodes[:FIND_LIMIT])
        for n in nodes[:FIND_LIMIT]:
            out.append({"project": project.id, "type": "node", "id": n, "label": names.get(n) or facts.nodes[n]["kind"],
                        "state": view.state(n), "target": {"node": n}})
        for sid in sorted(s for s in facts.studies if s.startswith(q))[:FIND_LIMIT]:
            st_ = facts.studies[sid]
            out.append({"project": project.id, "type": "study", "id": sid, "label": st_["sheet_name"] or st_["sheet_id"],
                        "state": None, "target": {"study": sid}})
        if job.isdigit():
            for aid, a in facts.attempts.items():
                if str(a.get("slurm_job_id") or "") == job and (not task or str(a.get("slurm_array_task_id") or "") == task):
                    out.append({"project": project.id, "type": "attempt", "id": aid,
                                "label": f"{facts.nodes[a['node_id']]['kind']} attempt {a['attempt']} · job {job}"
                                         + (f"_{a['slurm_array_task_id']}" if a.get("slurm_array_task_id") not in (None, "") else ""),
                                "state": state_of_attempt(view, aid), "target": {"node": a["node_id"], "attempt": aid}})
        low = q.lower()
        for sheet in sorted(facts.sheets.values(), key=lambda x: x.get("name") or ""):
            name = sheet.get("name") or ""
            if low in name.lower() or sheet["sheet_id"].startswith(q):
                out.append({"project": project.id, "type": "sheet", "id": sheet["sheet_id"], "label": name,
                            "state": None, "target": {"where": f"sheet={name or sheet['sheet_id']}"}})
    return {"q": q, "matches": out[:FIND_LIMIT], "truncated": len(out) > FIND_LIMIT}


def state_of_attempt(view: "View", attempt_id: str) -> str:
    from .facts import state_of

    return state_of(view.attempt(attempt_id)["status"])
