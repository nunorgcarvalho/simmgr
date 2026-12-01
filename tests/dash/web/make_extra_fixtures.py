"""Write the few responses the interface's acceptance run needs beyond D2's fixtures.

D2's fixtures (``tests/dash/fixtures``) descend the "By purpose" tree along am_from_rm ›
Large-Me, whose measure is queued and has no log. To descend to a log tail, the interface run
also follows am_from_rm › (none) › 0 › measure to the failed node whose node, attempt and
stderr responses D2 already wrote. This script derives those three tree levels, and the
attempt's stdout, from D2's own responses, so the numbers agree with them. Every file written
validates against D2's schemas (``test_extra_fixtures.py``).

Run from the repository root:  python tests/dash/web/make_extra_fixtures.py
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from urllib.parse import urlencode

HERE = Path(__file__).resolve().parent
BASE = HERE.parent / "fixtures"
OUT = HERE / "fixtures"
BY = ["label.scenario", "label.sweep", "replicate.population", "kind"]


def load(name: str) -> dict:
    return json.loads((BASE / name).read_text())


def key(route: str, **params) -> str:
    q = {k: v for k, v in sorted(params.items()) if v not in (None, "")}
    return route + ("?" + urlencode(q) if q else "")


def tree_key(path: list) -> str:
    return key("/api/p/demo/tree", by=",".join(BY), path=json.dumps(path, separators=(",", ":")), unit="node")


def level(template: dict, path: list, here: dict, children: list, leaves=None) -> dict:
    t = copy.deepcopy(template)
    t.update(path=path, here=here, children=children, children_total=len(children),
             leaves=leaves, leaves_total=len(leaves or []))
    return t


def as_here(row: dict) -> dict:
    return {k: row[k] for k in ("key", "dimension", "label", "counts", "live", "studies", "problems")}


def main() -> None:
    am = load("tree_purpose_am.json")
    large0 = load("tree_purpose_am_large_0.json")
    leaves_t = load("tree_purpose_leaves.json")
    node = load("node_failed.json")
    log_err = load("log_err.json")

    none_row = next(c for c in am["children"] if c["key"] is None)
    rep0 = dict(copy.deepcopy(none_row), key=0, dimension="replicate.population", label="0", shared=0)
    att = node["node"]
    a1 = node["attempts"][0]
    measure = dict(copy.deepcopy(large0["children"][0]), counts={"done": 0, "running": 0, "queued": 0, "pending": 0,
                   "blocked": 0, "failed": 1, "total": 1}, elapsed_seconds=a1["used"]["elapsed_seconds"],
                   allocated_cpu_hours=round(a1["allocated"]["time_minutes"] / 60, 3),
                   used_cpu_hours=round(a1["used"]["elapsed_seconds"] / 3600, 4), peak_rss_gb=a1["used"]["max_rss_gb"],
                   last_change=a1["ended_at"], problems=1, squares=["failed"])
    kinds = [measure] + [copy.deepcopy(c) for c in large0["children"][1:]]
    for c in kinds[1:]:
        c["last_change"] = "2026-12-01T18:18:02+00:00"
    leaf = {
        "study": "s3a0000000000003", "node": att["node"], "kind": att["kind"], "role": "measure:main",
        "status": att["status"], "state": att["state"], "live": False, "live_note": None,
        "attempts": att["attempt_count"], "latest_attempt": a1,
        "elapsed_seconds": a1["used"]["elapsed_seconds"], "peak_rss_gb": a1["used"]["max_rss_gb"],
        "peak_rss_source": a1["used"]["max_rss_source"], "last_change": a1["ended_at"], "problem": "oom",
    }

    out: dict[str, tuple[str, dict, str]] = {}
    p1 = ["am_from_rm", None]
    out[tree_key(p1)] = ("tree_purpose_am_none.json", level(am, p1, as_here(none_row), [rep0]), "tree")
    p2 = p1 + [0]
    out[tree_key(p2)] = ("tree_purpose_am_none_0.json", level(large0, p2, as_here(rep0), kinds), "tree")
    p3 = p2 + ["measure"]
    out[tree_key(p3)] = ("tree_purpose_am_none_0_measure.json", level(leaves_t, p3, as_here(measure), [], [leaf]), "tree")

    log_out = dict(copy.deepcopy(log_err), stream="out", path=log_err["path"][:-4] + ".out", size=812, lines=[
        "simmgr run-node-group: group_00007 of plan_001, 1 node",
        "node cc03msr000000003 (measure): claimed",
        "node cc03msr000000003 (measure): loading parent traits",
        "node cc03msr000000003 (measure): estimating, n_sample=2000",
    ])
    out[key("/api/p/demo/log", attempt=a1["attempt_id"], stream="out", tail=200)] = ("log_out.json", log_out, "log")

    OUT.mkdir(exist_ok=True)
    index = {"schema": "simmgr.dashboard_fixtures/1",
             "note": "extra fixtures for the interface run; written by make_extra_fixtures.py from ../../fixtures",
             "responses": {}}
    for k, (fname, body, schema) in out.items():
        (OUT / fname).write_text(json.dumps(body, indent=1) + "\n")
        index["responses"][k] = {"file": fname, "schema": schema + ".schema.json"}
    (OUT / "index.json").write_text(json.dumps(index, indent=1) + "\n")
    print(f"wrote {len(out)} fixtures to {OUT}")


if __name__ == "__main__":
    main()
