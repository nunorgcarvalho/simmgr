"""Selection by label, plan, wave and verdict (the dashboard's additions to ``simmgr select``)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from simmgr.cli import main
from simmgr.selection import SelectionError, select_nodes
from simmgr.sidecars import registry_labels, load_labels
from simmgr.tsv import write_tsv

from test_results import Project, built, proj  # noqa: F401


def label_rows(path: Path, rows: list[tuple[dict, dict]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps({"schema": "simmgr.labels/1", "match": m, "labels": l}) + "\n" for m, l in rows))


def studies_by_replicate(exp) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for s in exp.studies:
        out.setdefault(s.collection_path, []).append(s.study_id)
    return out


def test_label_terms_on_the_command_line(built, tmp_path: Path, monkeypatch, capsys) -> None:
    proj, exp = built
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # no projects file: the default location beside the project is used
    sets = studies_by_replicate(exp)
    outer, inner = sets["n_axis"], sets["n_axis/big_cohort"]
    labels = proj.root / "dashboard" / "labels" / "run.jsonl"
    label_rows(labels, [({"set": "n_axis"}, {"scenario": "rm", "sweep": "n"}),
                        ({"set": "n_axis/big_cohort"}, {"scenario": ["rm", "am"]}),
                        ({"study_id": inner[0]}, {"sweep": None, "rep": 3})])
    with labels.open("a") as handle:
        handle.write("this line is not json\n")
    est = [n.id for n in exp.nodes if n.kind == "estimate"]
    for node in est:
        proj.set_status(node, "failed_oom")

    def selected(where: str) -> list[str]:
        assert main(["select", "--project-config", proj.cfg, "--studies", "--where", where]) == 0
        return [line.split("\t")[0] for line in capsys.readouterr().out.splitlines()[1:]]

    assert set(selected("label.scenario=rm")) == set(outer + inner)
    assert set(selected("label.scenario=am")) == set(inner)
    assert set(selected("label.scenario=rm and status=failed")) == set(outer + inner)
    assert set(selected("label.sweep=n")) == set(outer + inner) - {inner[0]}  # removed by the null row
    assert selected("label.rep>=3") == [inner[0]] and selected("label.rep<3") == []
    assert set(selected("label.scenario!=am")) == set(outer)  # a missing value never matches !=
    assert selected("label.nothing=1") == []
    capsys.readouterr()
    # the malformed line is a warning with its line number; the lines before it were used
    assert main(["select", "--project-config", proj.cfg, "--where", 'label.scenario=rm and status=failed']) == 0
    cap = capsys.readouterr()
    assert "run.jsonl:4: not valid JSON" in cap.err
    assert len(cap.out.splitlines()) == 1 + len({n for n in est})


def test_label_term_needs_a_name(built) -> None:
    proj, _ = built
    with proj.conn() as conn:
        with pytest.raises(SelectionError, match="name after the dot"):
            select_nodes(conn, "label.=x")


def test_plan_wave_and_verdict(built) -> None:
    proj, exp = built
    est = [n.id for n in exp.nodes if n.kind == "estimate"][:3]
    plans = proj.root / "plans"
    with proj.conn() as conn:
        for number, (node, plan, wave, verdict) in enumerate([(est[0], "plan_001", 0, "ok"), (est[1], "plan_002", 1, "oom"), (est[2], "plan_002", 2, "ram_tight")]):
            conn.execute("INSERT INTO attempts(attempt_id, node_id, attempt, status, plan_id, group_id, created_at, updated_at) VALUES (?, ?, 1, 'succeeded', ?, 'g', 'now', 'now')",
                         (f"a{number}", node, plan))
            (plans / plan).mkdir(parents=True, exist_ok=True)
        # an older attempt of the first node in another plan: only the latest attempt counts
        conn.execute("INSERT INTO attempts(attempt_id, node_id, attempt, status, plan_id, group_id, created_at, updated_at) VALUES ('old', ?, 0, 'failed_oom', 'plan_009', 'g', 'now', 'now')", (est[0],))
        conn.commit()
    write_tsv(plans / "plan_001" / "groups.tsv", [{"node_id": est[0], "wave": 0}], ["node_id", "wave"])
    write_tsv(plans / "plan_002" / "groups.tsv", [{"node_id": est[1], "wave": 1}, {"node_id": est[2], "wave": 2}], ["node_id", "wave"])
    write_tsv(plans / "plan_001" / "resource_assessment.tsv", [{"attempt_id": "a0", "verdict": "ok"}], ["attempt_id", "verdict"])
    write_tsv(plans / "plan_002" / "resource_assessment.tsv", [{"attempt_id": "a1", "verdict": "oom"}, {"attempt_id": "a2", "verdict": "ram_tight"}], ["attempt_id", "verdict"])

    def sel(where: str, **kw) -> list[str]:
        with proj.conn() as conn:
            return select_nodes(conn, where, plans_dir=plans, **kw)

    assert sel("plan=plan_001") == [est[0]]
    assert sorted(sel("plan=2")) == sorted(est[1:])  # a bare number is the plan's number
    assert sel("plan=plan_009") == []
    assert sorted(sel("plan!=plan_001")) == sorted(est[1:])  # never-submitted nodes have no plan, so they do not match !=
    assert sorted(sel("wave>=1")) == sorted(est[1:]) and sel("wave=0") == [est[0]]
    assert sel("verdict=oom") == [est[1]] and sel("plan=2 and verdict!=oom") == [est[2]]
    assert sel("wave=1 and verdict=ram_tight") == []
    with proj.conn() as conn:  # without a plans directory the file-backed terms match nothing
        assert select_nodes(conn, "wave>=0") == [] and select_nodes(conn, "verdict=ok") == []
        assert select_nodes(conn, "plan=plan_001") == [est[0]]
        with pytest.raises(SelectionError, match="only = and !="):
            select_nodes(conn, "verdict>ok")


def test_registry_labels_match_by_node_and_sheet(built) -> None:
    proj, exp = built
    node = next(n.id for n in exp.nodes if n.kind == "estimate")
    path = proj.root / "l.jsonl"
    label_rows(path, [({"node": node}, {"touched": True})])
    rows, problems = load_labels([path])
    with proj.conn() as conn:
        found = registry_labels(conn, rows)
        users = {r["study_id"] for r in conn.execute("SELECT study_id FROM study_nodes WHERE node_id = ?", (node,))}
    assert problems == [] and set(found) == users and all(v == {"touched": [True]} for v in found.values())


def test_study_term(built) -> None:
    """``study=<prefix>`` selects the nodes of one study, as the dashboard's filter does."""
    proj, exp = built
    study = exp.studies[0]
    with proj.conn() as conn:
        rows = conn.execute("SELECT DISTINCT node_id FROM study_nodes WHERE study_id = ?", (study.study_id,)).fetchall()
        want = sorted(r[0] for r in rows)
        assert sorted(select_nodes(conn, f"study={study.study_id[:10]}")) == want
        assert select_nodes(conn, "study=zzzz") == []
        with pytest.raises(SelectionError, match="only = and !="):
            select_nodes(conn, "study>abc")
