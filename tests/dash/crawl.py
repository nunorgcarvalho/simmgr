"""Crawl every route of a dashboard app and validate each response against its schema.

Used by the tests on synthetic projects and, as a script, on a real project (the pilot)::

    python tests/dash/crawl.py --projects-file FILE [--no-live] [--max-nodes N]
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dash_client import Client  # noqa: E402

from simmgr.dash import validate  # noqa: E402

ROUTE_SCHEMA = {"summary": "summary", "tree": "tree", "study": "study", "node": "node", "attempt": "attempt",
                "log": "log", "plans": "plans", "plan": "plan", "plan_array": "plan_array", "graph": "graph", "resources": "resources",
                "results": "results", "problems": "problems", "dimensions": "dimensions"}


def crawl(client: Client, max_nodes: int | None = None, max_attempts: int | None = None,
          tree_depth: int = 99) -> dict[str, Any]:
    """GET every route (every tree level of every hierarchy, every study, node, attempt, plan and log);
    returns ``{"requests", "errors", "invalid", "timings"}``."""
    out: dict[str, Any] = {"requests": 0, "errors": [], "invalid": [], "timings": {}}

    def get(path: str, schema: str, params: dict | None = None, ok=(200,)) -> Any:
        t = time.perf_counter()
        r = client.get(path, params)
        dt = time.perf_counter() - t
        out["requests"] += 1
        bucket = out["timings"].setdefault(schema, [0, 0.0, 0.0])
        bucket[0] += 1
        bucket[1] += dt
        bucket[2] = max(bucket[2], dt)
        if r["status"] not in ok:
            out["errors"].append((path, params, r["status"], (r["json"] or {}).get("error")))
            return None
        if r["status"] == 200:
            errs = validate.errors(schema, r["json"])
            if errs:
                out["invalid"].append((path, params, errs[:3]))
        return r["json"]

    top = get("/api/projects", "projects")
    get("/api/queue", "queue")
    get("/api/problems", "problems")
    get("/api/changed", "changed")
    for row in (top or {}).get("projects", []):
        if not row["readable"]:
            continue
        pid = row["id"]
        base = f"/api/p/{pid}"
        summary = get(f"{base}/summary", "summary")
        get(f"{base}/dimensions", "dimensions")
        get(f"{base}/plans", "plans")
        get(f"{base}/resources", "resources")
        get(f"{base}/results", "results")
        get(f"{base}/problems", "problems")
        studies: set[str] = set()
        nodes: set[str] = set()
        attempts: set[str] = set()
        for h in (summary or {}).get("hierarchies", []):
            stack = [[]]
            while stack:
                path = stack.pop()
                level = get(f"{base}/tree", "tree", {"by": ",".join(h["by"]), "unit": h["unit"],
                                                     "path": json.dumps(path), "limit": 5000})
                if level is None:
                    continue
                if len(path) < min(tree_depth, len(h["by"])):
                    stack += [path + [c["key"]] for c in level["children"]]
                for leaf in level["leaves"] or []:
                    if "attempt_id" in leaf and "study" not in leaf:
                        attempts.add(leaf["attempt_id"])
                        nodes.add(leaf["node"])
                    else:
                        nodes.add(leaf["node"])
                        if leaf["study"]:
                            studies.add(leaf["study"])
                        if leaf["latest_attempt"]:
                            attempts.add(leaf["latest_attempt"]["attempt_id"])
        for sid in sorted(studies):
            get(f"{base}/study/{sid}", "study")
        for nid in sorted(nodes)[:max_nodes]:
            node = get(f"{base}/node/{nid}", "node")
            for a in (node or {}).get("attempts", []):
                attempts.add(a["attempt_id"])
        for aid in sorted(attempts)[:max_attempts]:
            att = get(f"{base}/attempt/{aid}", "attempt")
            for stream in (att or {}).get("streams", []):
                if stream["available"]:
                    get(f"{base}/log", "log", {"attempt": aid, "stream": stream["stream"], "tail": 50})
        for plan in (get(f"{base}/plans", "plans") or {}).get("plans", []):
            detail_plan = get(f"{base}/plan/{plan['plan_id']}", "plan")
            for wave in (detail_plan or {}).get("waves", []):
                for array in wave["arrays"]:
                    get(f"{base}/plan/{plan['plan_id']}/array/{array['array_id']}", "plan_array")
        if nodes:
            get(f"{base}/graph", "graph", {"where": f"ancestors-of={sorted(nodes)[0]} or node={sorted(nodes)[0]}"})
        out.setdefault("counts", {})[pid] = {"studies": len(studies), "nodes": len(nodes), "attempts": len(attempts)}
    return out


def main() -> int:
    import argparse

    from simmgr.dash.projects import Projects
    from simmgr.dash.server import create_app
    from simmgr.dash.slurmwatch import SlurmWatch

    parser = argparse.ArgumentParser()
    parser.add_argument("--projects-file", required=True)
    parser.add_argument("--no-live", action="store_true")
    parser.add_argument("--max-nodes", type=int)
    args = parser.parse_args()
    slurm = None if args.no_live else SlurmWatch()
    projects = Projects.from_file(args.projects_file, slurm, live=not args.no_live)
    app = create_app(projects, token="crawl")
    t = time.perf_counter()
    result = crawl(Client(app, "crawl"), args.max_nodes)
    total = time.perf_counter() - t
    print(json.dumps({"requests": result["requests"], "seconds": round(total, 2), "errors": result["errors"][:20],
                      "invalid": result["invalid"][:20], "counts": result.get("counts"),
                      "timings": {k: {"n": v[0], "mean_ms": round(1000 * v[1] / v[0], 1), "max_ms": round(1000 * v[2], 1)}
                                  for k, v in sorted(result["timings"].items())},
                      "slurm_calls": [c[0] for c in slurm.calls] if slurm else []}, indent=1, default=str))
    return 1 if result["errors"] or result["invalid"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
