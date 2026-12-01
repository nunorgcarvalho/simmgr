"""The sidecar readers (projects file, card, labels, panels): valid files, malformed lines, defaults."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from simmgr import sidecars as sc


def write_lines(path: Path, *lines: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return path


def label_line(match: dict, labels: dict) -> str:
    return json.dumps({"schema": "simmgr.labels/1", "match": match, "labels": labels})


STUDIES = [
    {"study_id": "s1", "spec_digest": "d1", "sheet_id": "aaaa1111", "sheet_name": "main", "collection_path": "am/small", "nodes": ["n1", "n2"]},
    {"study_id": "s2", "spec_digest": "d2", "sheet_id": "aaaa1111", "sheet_name": "main", "collection_path": "am/large", "nodes": ["n2", "n3"]},
    {"study_id": "s3", "spec_digest": "d3", "sheet_id": "bbbb2222", "sheet_name": "other", "collection_path": "rm", "nodes": ["n4"]},
]


def test_labels_malformed_lines_are_reported_with_the_line_and_the_rest_load(tmp_path: Path) -> None:
    path = write_lines(
        tmp_path / "labels.jsonl",
        label_line({"spec_digest": "d1"}, {"scenario": "am"}),
        "{not json",
        "",
        json.dumps({"schema": "simmgr.labels/1", "match": {"spec_digest": "d2", "node": "n1"}, "labels": {}}),  # two keys
        json.dumps({"schema": "simmgr.labels/2", "match": {"node": "n1"}, "labels": {}}),
        json.dumps({"schema": "simmgr.labels/1", "match": {"node": "n1"}, "labels": {"x": {"nested": 1}}}),
        label_line({"study_id": "s3"}, {"scenario": "rm"}),
    )
    rows, problems = sc.load_labels([path])
    assert [(r.match_key, r.match_value) for r in rows] == [("spec_digest", "d1"), ("study_id", "s3")]
    assert sorted({p.line for p in problems}) == [2, 4, 5, 6]
    assert all(str(path) in str(p) for p in problems)
    assert "not valid JSON" in next(p for p in problems if p.line == 2).message


def test_labels_resolve_by_every_match_key_later_rows_override_null_removes(tmp_path: Path) -> None:
    path = write_lines(
        tmp_path / "labels.jsonl",
        label_line({"sheet": "main"}, {"scenario": "am", "sweep": "n"}),
        label_line({"set": "am/large"}, {"scenario": ["am", "rm"]}),
        label_line({"spec_digest": "d1"}, {"sweep": None, "replicate": 0}),
        label_line({"node": "n4"}, {"scenario": "rm"}),
        label_line({"sheet": "bbbb"}, {"origin": "other"}),  # an id prefix
        label_line({"study_id": "nope"}, {"x": 1}),  # matches nothing
    )
    rows, problems = sc.load_labels([path])
    assert problems == []
    got = sc.resolve_labels(rows, STUDIES)
    assert got["s1"] == {"scenario": ["am"], "replicate": [0]}  # sweep removed by the later null
    assert got["s2"] == {"scenario": ["am", "rm"], "sweep": ["n"]}  # a list gives several values
    assert got["s3"] == {"scenario": ["rm"], "origin": ["other"]}
    assert "nope" not in got


def test_set_label_covers_nested_collections_and_not_prefix_lookalikes() -> None:
    rows = [sc.LabelRow("f", 1, "set", "am", {"scenario": "am"})]
    studies = STUDIES + [{"study_id": "s4", "spec_digest": "d4", "sheet_id": "x", "collection_path": "amazing", "nodes": []}]
    got = sc.resolve_labels(rows, studies)
    assert set(got) == {"s1", "s2"}


def test_card_valid_invalid_and_missing(tmp_path: Path) -> None:
    good = tmp_path / "card.yaml"
    good.write_text(yaml.safe_dump({
        "schema": "simmgr.project_card/1", "title": "t", "links": [{"label": "a", "href": "b"}],
        "hierarchies": [{"name": "By purpose", "by": ["label.scenario", "replicate.population", "kind"]}],
        "default_hierarchy": "By purpose", "link_templates": {"label.scenario": "http://x/{value}"},
    }))
    card, problems = sc.load_card(good)
    assert problems == [] and card.data["title"] == "t"

    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump({"schema": "simmgr.project_card/1", "hierarchies": [{"name": "x", "by": ["nonsense"]}], "links": [{"label": "a"}]}))
    card, problems = sc.load_card(bad)
    assert card is None and len(problems) == 2 and any("hierarchies[0].by[0]" in p.message for p in problems)

    broken = tmp_path / "broken.yaml"
    broken.write_text("title: [unclosed\nmore: 1\n")
    card, problems = sc.load_card(broken)
    assert card is None and problems[0].line is not None and "YAML" in problems[0].message

    assert sc.load_card(tmp_path / "absent.yaml") == (None, [])
    assert sc.load_card(tmp_path / "absent.yaml", required=True)[1][0].message == "file not found"


def test_panels_valid_and_invalid(tmp_path: Path) -> None:
    good = tmp_path / "good.json"
    good.write_text(json.dumps({
        "schema": "simmgr.panel/1", "title": "Verification", "updated_at": "2026-12-01T00:00:00",
        "tiles": [{"label": "confirmed", "value": 63, "status": "done"}],
        "tables": [{"title": "By scenario", "columns": ["scenario", "holds"], "rows": [[{"text": "rm", "href": "http://x"}, 41]]}],
        "links": [{"label": "Report", "href": "http://r"}],
    }))
    bad_status = tmp_path / "status.json"
    bad_status.write_text(json.dumps({"schema": "simmgr.panel/1", "title": "t", "tiles": [{"label": "a", "value": 1, "status": "green"}]}))
    truncated = tmp_path / "trunc.json"
    truncated.write_text('{"schema": "simmgr.panel/1",\n "title": "t",\n "tiles": [')
    panels, problems = sc.load_panels([good, bad_status, truncated, tmp_path / "missing.json"])
    assert [p.data["title"] for p in panels] == ["Verification"]
    assert len(problems) == 3
    assert any("tiles[0].status" in p.message for p in problems)
    assert next(p for p in problems if "valid JSON" in p.message).line == 3


def test_projects_file_defaults_bad_entries_and_relative_paths(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    (root / "dashboard" / "labels").mkdir(parents=True)
    (root / "dashboard" / "labels" / "a.jsonl").write_text("")
    (root / "dashboard" / "panels").mkdir()
    (root / "dashboard" / "panels" / "p.json").write_text("{}")
    elsewhere = tmp_path / "side"
    file = tmp_path / "dash" / "dashboard.yaml"
    file.parent.mkdir()
    file.write_text(yaml.safe_dump({"projects": [
        {"id": "one", "root": str(root)},
        {"id": "two", "root": str(tmp_path / "p2"), "config": "../cfg.yaml", "card": str(elsewhere / "card.yaml"),
         "labels": [str(elsewhere / "l.jsonl")], "panels": []},
        {"id": "one", "root": str(root)},  # a repeated id
        {"id": "three"},  # no root
        "text",
    ]}))
    result = sc.load_projects_file(file)
    assert [p.id for p in result.projects] == ["one", "two"]
    assert len(result.problems) == 3
    one, two = result.projects
    assert one.config == str(root.resolve() / "project_config.yaml") and one.card == str(root.resolve() / "dashboard" / "card.yaml")
    assert [Path(p).name for p in one.labels] == ["a.jsonl"] and [Path(p).name for p in one.panels] == ["p.json"]
    assert two.config == str((tmp_path / "cfg.yaml").resolve()) and two.panels == () and two.labels == (str(elsewhere / "l.jsonl"),)
    assert sc.load_projects_file(tmp_path / "none.yaml").projects == []

    assert sc.find_project_entry(root, file).id == "one"
    assert sc.find_project_entry(tmp_path / "unlisted", file).id == "unlisted"  # the defaults


def test_load_sidecars_collects_problems_and_keeps_going(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    side = root / "dashboard"
    write_lines(side / "labels" / "l.jsonl", label_line({"node": "n1"}, {"a": 1}), "oops")
    (side / "card.yaml").write_text("schema: simmgr.project_card/9\n")
    loaded = sc.load_sidecars(sc.default_entry(root))
    assert loaded.card is None and len(loaded.labels) == 1 and loaded.panels == []
    assert len(loaded.problems) == 2


def test_the_examples_of_the_design_document_validate() -> None:
    """Section 8 of docs/dashboard_design.md (with the elisions filled in)."""
    assert sc.validation_errors(yaml.safe_load("""
projects:
  - id: psgw_pilot
    root: /scratch/project
    config: /x/light.yaml
    card: /x/card.yaml
    labels: [/x/labels.jsonl]
    panels: [/x/verification.json]
"""), sc.PROJECTS_SCHEMA) == []
    assert sc.validation_errors(yaml.safe_load("""
schema: simmgr.project_card/1
title: psgw pilot
description: One population replicate of every scenario, to size the full run.
tasks: [task-20261201-121001]
links:
  - {label: Verification report, href: /report}
hierarchies:
  - {name: By purpose, by: [label.scenario, label.sweep, replicate.population, kind]}
default_hierarchy: By purpose
link_templates:
  label.scenario: "/report/index.html#scenario-{value}"
"""), sc.CARD_SCHEMA) == []
    assert sc.validation_errors(json.loads(label_line({"spec_digest": "9be55012"}, {"scenario": "am_from_rm", "replicate": 0, "sweep": None})), sc.LABELS_SCHEMA) == []
    assert sc.validation_errors({
        "schema": "simmgr.panel/1", "title": "Verification", "updated_at": "2026-12-01T00:00:00",
        "source": "popstatgensim check judge, plan 5368eb47",
        "tiles": [{"label": "claims confirmed", "value": 63, "status": "done"}],
        "tables": [{"title": "By scenario", "columns": ["scenario", "holds", "inconclusive"],
                    "rows": [[{"text": "rm", "href": "/r"}, 41, 12], [{"text": "am", "status": "attention"}, 3, 0]]}],
        "links": [{"label": "Full report", "href": "/report"}],
    }, sc.PANEL_SCHEMA) == []
