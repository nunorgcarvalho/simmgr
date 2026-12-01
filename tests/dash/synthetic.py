"""Synthetic simmgr projects for the dashboard tests, written straight into a schema-3 registry.

Three node kinds (population -> traits -> measure), one study per measure (studies share their
population and traits), three sheets, nested sets, an axis and a replicate per study, labels in the
default labels directory (one of them a list, so a study can sit under two values), and node
statuses of every kind with consistent attempt histories (including a non-run attempt after a real
one), packed into plans with waves, arrays and groups, plan files (``plan.json``, ``arrays.tsv``,
``groups.tsv``, ``resource_assessment.tsv``) and, when ``files`` is set, group logs, Slurm logs,
specs, events and completion markers.

Written by the test, never by the dashboard: the dashboard only reads it.
"""

from __future__ import annotations

import json
import random
import sqlite3
from pathlib import Path
from typing import Any

import yaml

from simmgr import status as st
from simmgr.config import load_global_config, make_default_project_config
from simmgr.identity import make_node
from simmgr.migrations import create_schema

NOW = "2026-12-01T18:00:00+00:00"
NODE_STATUSES = [st.SUCCEEDED] * 6 + [st.RUNNING, st.SUBMITTED, st.FAILED_OOM, st.FAILED_TIMEOUT,
                                      st.FAILED_SIMULATOR_ERROR, st.WAITING, st.READY, st.BLOCKED]
ATTEMPTED = {st.SUCCEEDED, st.RUNNING, st.SUBMITTED, st.FAILED_OOM, st.FAILED_TIMEOUT, st.FAILED_SIMULATOR_ERROR}
VERDICT = {st.SUCCEEDED: "ok", st.FAILED_OOM: "oom", st.FAILED_TIMEOUT: "timeout"}


def build(root: Path, n_pops: int = 3, traits_per_pop: int = 2, measures_per_trait: int = 2, seed: int = 1,
          files: bool = True, orphan_nodes: int = 1) -> dict[str, Any]:
    """Create the project at ``root``; returns ``{"config": path, "nodes": n, "studies": n, ...}``."""
    rng = random.Random(seed)
    root.mkdir(parents=True, exist_ok=True)
    config = make_default_project_config(root, load_global_config())
    config["project_name"] = root.name
    for key in ("registry_dir", "nodes_dir", "plans_dir", "logs_dir"):
        (root / config["paths"][key]).mkdir(parents=True, exist_ok=True)
    (root / "logs" / "groups").mkdir(parents=True, exist_ok=True)
    (root / "logs" / "slurm").mkdir(parents=True, exist_ok=True)
    config_path = root / "project_config.yaml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False))
    db = root / "registry" / "simmgr.sqlite"
    conn = sqlite3.connect(db)
    create_schema(conn)
    conn.execute("INSERT INTO registry_metadata(key, value) VALUES ('updated_at', ?)", (NOW,))
    sheets = [("sheet0000000000a", "core"), ("sheet0000000000b", "sweep-a"), ("sheet0000000000c", "sweep-b")]
    conn.executemany("INSERT INTO sheets(sheet_id, tool, name, source_path, sheet_json, created_at) VALUES (?, 't', ?, NULL, '{}', ?)",
                     [(i, n, NOW) for i, n in sheets])
    nodes, edges, studies, study_nodes = [], [], [], []
    status: dict[str, str] = {}
    kind_of: dict[str, str] = {}
    parent_of: dict[str, str] = {}

    made = {}

    def node(kind: str, index: int, parent: str | None) -> str:
        made_node = make_node(kind, f"t.{kind}/1", 1, {"index": index, "size": (index * 37) % 400},
                              {"parent": parent} if parent else {})
        nid = made_node.id
        made[nid] = made_node
        s = rng.choice(NODE_STATUSES)
        if parent is not None and status[parent] != st.SUCCEEDED and s in ATTEMPTED:
            s = st.BLOCKED if status[parent] in st.FAILED or status[parent] == st.BLOCKED else st.WAITING
        status[nid], kind_of[nid] = s, kind
        nodes.append((nid, made_node.digest, kind, "t", f"t.{kind}/1", 1, s, NOW, NOW))
        if parent is not None:
            edges.append((nid, "parent", parent))
            parent_of[nid] = parent
        return nid

    t_index = m_index = s_index = 0
    for p in range(n_pops):
        pop = node("population", p, None)
        for _ in range(traits_per_pop):
            trait = node("traits", t_index, pop)
            t_index += 1
            for _ in range(measures_per_trait):
                meas = node("measure", m_index, trait)
                m_index += 1
                sheet_id, _ = sheets[s_index % 3]
                set_path = ["core", "sweep/a", "sweep/b", "sweep/a/deep"][s_index % 4]
                sid = f"s{s_index:015x}"
                studies.append((sid, sheet_id, set_path, json.dumps({"population.n": [100, 200][s_index % 2]}),
                                json.dumps({"population": p % 3}), f"digest{s_index:010d}", NOW))
                study_nodes += [(sid, "pop", pop), (sid, "traits", trait), (sid, "measure:main", meas)]
                s_index += 1
    for i in range(orphan_nodes):
        node("population", n_pops + i, None)
    conn.executemany("INSERT INTO nodes(id, digest, kind, tool, schema, behavior, status, first_seen_at, updated_at) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", nodes)
    conn.executemany("INSERT INTO edges(child, input_name, parent) VALUES (?, ?, ?)", edges)
    conn.executemany("INSERT INTO studies VALUES (?, ?, ?, ?, ?, ?, ?)", studies)
    conn.executemany("INSERT INTO study_nodes VALUES (?, ?, ?)", study_nodes)

    # attempts, packed into plans of waves (by kind), arrays (one per wave) and groups of 1 to 3
    plans = ["plan_001", "plan_002", "plan_003"]
    attempts = []
    attempted = [n for n, s in status.items() if s in ATTEMPTED]
    rng.shuffle(attempted)
    wave_of_kind = {"population": 0, "traits": 1, "measure": 2}
    packing: dict[tuple[str, int], list[str]] = {}
    for n in attempted:
        packing.setdefault((rng.choice(plans), wave_of_kind[kind_of[n]]), []).append(n)
    job = 70000000
    group_rows: dict[str, list[dict[str, Any]]] = {p: [] for p in plans}
    array_rows: dict[str, list[dict[str, Any]]] = {p: [] for p in plans}
    assessment: dict[str, list[dict[str, Any]]] = {p: [] for p in plans}
    plan_arrays: dict[str, list[dict[str, Any]]] = {p: [] for p in plans}
    group_counter = {p: 0 for p in plans}
    attempt_rows = []
    for (plan, wave), members in sorted(packing.items()):
        job += 1
        array_id = f"array_{wave + 1:03d}"
        task = 0
        i = 0
        while i < len(members):
            size = rng.randint(1, 3)
            chunk, i = members[i:i + size], i + size
            task += 1
            group_counter[plan] += 1
            gid = f"group_{group_counter[plan]:05d}"
            array_rows[plan].append({"array_id": array_id, "wave": wave, "group_id": gid, "array_task_index": task,
                                     "slurm_job_id": job})
            for order, n in enumerate(chunk, 1):
                final = status[n]
                history = []
                if final != st.SUBMITTED and rng.random() < 0.25:
                    history.append(st.FAILED_OOM)
                history.append(final)
                if final in st.FAILED and rng.random() < 0.3:
                    history.append(st.BLOCKED_BY_PARENT)  # a non-run after the real attempt
                for k, s in enumerate(history, 1):
                    aid = f"{n}_a{k}"
                    ended = s not in (st.RUNNING, st.SUBMITTED)
                    elapsed = round(rng.uniform(5, 3000), 2) if s not in (st.SUBMITTED,) and s not in st.NOT_RUN else None
                    if s == st.RUNNING:
                        elapsed = None
                    rss = round(rng.uniform(0.1, 6.0), 3) if ended and s not in st.NOT_RUN else None
                    row = (aid, n, k, s, plan, gid, array_id, str(job), str(task), 30, 4.0, 1,
                           str(root / "logs" / "groups" / f"{plan}_{gid}.jsonl"), NOW, NOW,
                           NOW if s != st.SUBMITTED else None, NOW if ended else None, elapsed, rss,
                           "worker" if rss is not None else None, 137 if s == st.FAILED_OOM else None,
                           None, NOW)
                    attempt_rows.append(row)
                    group_rows[plan].append({"group_id": gid, "wave": wave, "node_id": n, "kind": kind_of[n],
                                             "group_order": order, "attempt_id": aid})
                    if s in VERDICT:
                        assessment[plan].append({"node_id": n, "kind": kind_of[n], "attempt_id": aid, "status": s,
                                                 "verdict": rng.choice([VERDICT[s], "over_allocated"]) if s == st.SUCCEEDED else VERDICT[s],
                                                 "row_type": "node", "group_id": gid})
                    attempts.append(aid)
        plan_arrays[plan].append({"array_id": array_id, "wave": wave, "tasks": task, "time_minutes": 30, "ram_gb": 4,
                                  "cpus": 1, "depends_on": [a["array_id"] for a in plan_arrays[plan]],
                                  "depends_on_jobs": []})
    conn.executemany("INSERT INTO attempts(attempt_id, node_id, attempt, status, plan_id, group_id, array_id, slurm_job_id, "
                     "slurm_array_task_id, allocated_time_minutes, allocated_ram_gb, allocated_cpus, attempt_log_path, "
                     "created_at, submitted_at, started_at, ended_at, elapsed_seconds, max_rss_gb, max_rss_source, "
                     "exit_code, exit_reason, updated_at) VALUES (" + ",".join("?" * 23) + ")", attempt_rows)
    by_node: dict[str, list] = {}
    for r in attempt_rows:
        by_node.setdefault(r[1], []).append(r)
    conn.executemany("UPDATE nodes SET attempt_count = ? WHERE id = ?", [(len(v), k) for k, v in by_node.items()])
    for plan in plans:
        plan_dir = root / "plans" / plan
        plan_dir.mkdir(parents=True, exist_ok=True)
        waves = [sum(1 for g in group_rows[plan] if g["wave"] == w) for w in range(3)]
        (plan_dir / "plan.json").write_text(json.dumps({"plan_id": plan, "arrays": plan_arrays[plan],
                                                        "groups": group_counter[plan], "waves": waves,
                                                        "flags": {"chain": True}}))
        _tsv(plan_dir / "arrays.tsv", array_rows[plan], ["array_id", "wave", "group_id", "array_task_index", "slurm_job_id"])
        _tsv(plan_dir / "groups.tsv", group_rows[plan], ["group_id", "wave", "node_id", "kind", "group_order", "attempt_id"])
        _tsv(plan_dir / "resource_assessment.tsv", assessment[plan],
             ["node_id", "kind", "attempt_id", "status", "verdict", "row_type", "group_id"])
        conn.execute("INSERT INTO plans(plan_id, plan_path, created_at, submitted_at, status, selection_summary, "
                     "resource_model_id, notes) VALUES (?, ?, ?, ?, ?, NULL, 'fallback', '{}')",
                     (plan, str(plan_dir), NOW, NOW, st.PLAN_PARTIALLY_SUBMITTED if plan == "plan_003" else st.PLAN_SUBMITTED))
    conn.commit()
    conn.close()

    # labels (default location): scenario by sheet, a sweep for one set, a two-valued label on a few studies
    labels_dir = root / "dashboard" / "labels"
    labels_dir.mkdir(parents=True, exist_ok=True)
    lines = [{"schema": "simmgr.labels/1", "match": {"sheet": "core"}, "labels": {"scenario": "rm"}},
             {"schema": "simmgr.labels/1", "match": {"set": "sweep"}, "labels": {"scenario": "am", "sweep": "large"}},
             {"schema": "simmgr.labels/1", "match": {"set": "sweep/b"}, "labels": {"sweep": "small"}}]
    for s in studies[::7]:
        lines.append({"schema": "simmgr.labels/1", "match": {"study_id": s[0]}, "labels": {"role": ["x", "y"]}})
    (labels_dir / "labels.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))

    if files:
        for n in status:
            d = root / "nodes" / n
            d.mkdir(parents=True, exist_ok=True)
            (d / "spec.json").write_text(json.dumps(made[n].to_dict()))
            (d / "events.jsonl").write_text(json.dumps({"timestamp": NOW, "event": "claimed", "node_id": n}) + "\n")
            if status[n] == st.SUCCEEDED:
                (d / "artifact").mkdir(exist_ok=True)
                (d / "artifact" / "artifact.json").write_text(json.dumps(
                    {"schema": "simmgr.artifact/1", "node_id": n, "kind": kind_of[n], "tool": "t", "tool_version": "1.0",
                     "files": {"out.txt": {"size": 3, "sha256": "x"}}, "created_at": NOW, "summary": {"n_records": 2}}))
        for r in attempt_rows:
            aid, n, _, s, plan, gid, array_id, jobid, task = r[:9]
            log = root / "logs" / "groups" / f"{plan}_{gid}.jsonl"
            with log.open("a") as handle:
                if s != st.SUBMITTED:
                    handle.write(json.dumps({"event": "group_node_started", "attempt_id": aid, "node_id": n,
                                             "timestamp": NOW}) + "\n")
            for stream in ("out", "err"):
                (root / "logs" / "slurm" / f"{plan}_{array_id}.{jobid}_{task}.{stream}").write_text(
                    f"{stream} of {plan} {array_id} task {task}\nline two\n")
    return {"config": str(config_path), "root": str(root), "db": str(db), "nodes": len(nodes),
            "studies": len(studies), "attempts": len(attempt_rows), "status": status, "kind": kind_of}


def _tsv(path: Path, rows: list[dict[str, Any]], fields: list[str]) -> None:
    lines = ["\t".join(fields)] + ["\t".join("" if r.get(f) is None else str(r.get(f)) for f in fields) for r in rows]
    path.write_text("\n".join(lines) + "\n")
