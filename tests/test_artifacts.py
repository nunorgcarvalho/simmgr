from __future__ import annotations

import json
from pathlib import Path

import pytest

from simmgr import artifacts as art
from simmgr.nodestore import artifact_dir, marker_path, node_dir

from store_helpers import add


@pytest.fixture()
def nodes(tmp_path: Path) -> Path:
    return tmp_path / "nodes"


def build(nodes: Path, node, files: dict[str, str], summary=None, **kw):
    work = art.new_work_dir(nodes, node.id)
    for rel, text in files.items():
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text(text)
    return work, art.publish(nodes, node, work, summary or {}, tool_name="t", tool_version="v1", **kw)


def test_publish_makes_the_artifact_complete_with_a_marker(nodes: Path) -> None:
    node = add(nodes, "pop", {"n": 1})
    assert not art.is_complete(nodes, node.id)
    _, marker = build(nodes, node, {"a.txt": "hello", "d/b.txt": "x"}, {"k": 1})
    assert art.is_complete(nodes, node.id) and art.is_complete(nodes, node.id, "full")
    assert marker_path(nodes, node.id).is_file() and artifact_dir(nodes, node.id).is_dir()
    data = art.read_marker(nodes, node.id)
    assert data["node_id"] == node.id and data["digest"] == node.digest and data["kind"] == "pop"
    assert data["tool"] == "t" and data["tool_version"] == "v1" and data["summary"] == {"k": 1}
    assert set(data["files"]) == {"a.txt", "d/b.txt"} and data["files"]["a.txt"]["size"] == 5
    assert len(data["spec_digest"]) == 64
    opened = art.open_artifact(nodes, node.id)
    assert opened.path == artifact_dir(nodes, node.id) and opened.kind == "pop" and opened.summary == {"k": 1}
    assert not list(node_dir(nodes, node.id).glob("work-*")), "the work directory became the artifact"


def test_an_interrupted_build_is_never_reusable(nodes: Path) -> None:
    """Carried over from the population store: files without the marker do not count as complete."""
    node = add(nodes, "pop", {"n": 1})
    final = artifact_dir(nodes, node.id)
    final.mkdir(parents=True)
    (final / "data.txt").write_text("partial")
    assert not art.is_complete(nodes, node.id)
    assert "no completion marker" in art.check_artifact(nodes, node.id).reason
    work = art.new_work_dir(nodes, node.id)
    (work / "data.txt").write_text("half written")
    assert not art.is_complete(nodes, node.id)
    assert art.clean_work_dirs(nodes, node.id) == [work.name]
    # publishing over the incomplete leftover replaces it
    _, _ = build(nodes, node, {"data.txt": "whole"})
    assert art.is_complete(nodes, node.id) and (final / "data.txt").read_text() == "whole"


def test_a_marker_for_another_identity_is_rejected(nodes: Path) -> None:
    one, two = add(nodes, "pop", {"n": 1}), add(nodes, "pop", {"n": 2})
    build(nodes, one, {"a": "1"})
    node_dir(nodes, two.id).mkdir(exist_ok=True)
    artifact_dir(nodes, one.id).rename(artifact_dir(nodes, two.id))
    check = art.check_artifact(nodes, two.id)
    assert not check and "belongs to node" in check.reason
    data = json.loads(marker_path(nodes, two.id).read_text())
    data["node_id"], data["digest"] = two.id, "0" * 64
    marker_path(nodes, two.id).write_text(json.dumps(data))
    assert "digest" in art.check_artifact(nodes, two.id).reason


def test_corrupt_marker_and_damaged_files_are_detected(nodes: Path) -> None:
    node = add(nodes, "pop", {"n": 1})
    build(nodes, node, {"a.txt": "hello"})
    f = artifact_dir(nodes, node.id) / "a.txt"
    f.write_text("hellO")  # same size, different content
    assert art.is_complete(nodes, node.id, "size") and not art.is_complete(nodes, node.id, "full")
    f.write_text("hi")
    assert "size" in art.check_artifact(nodes, node.id).reason
    f.unlink()
    assert "missing file" in art.check_artifact(nodes, node.id).reason
    marker_path(nodes, node.id).write_text("{not json")
    assert "unreadable marker" in art.check_artifact(nodes, node.id).reason
    with pytest.raises(ValueError):
        art.check_artifact(nodes, node.id, "bogus")
    with pytest.raises(art.ArtifactError):
        art.open_artifact(nodes, node.id)


def test_publish_validation(nodes: Path) -> None:
    node = add(nodes, "pop", {"n": 1})
    work = art.new_work_dir(nodes, node.id)
    with pytest.raises(art.ArtifactError, match="no files and returned no summary"):
        art.publish(nodes, node, work, {}, tool_name="t", tool_version=None)
    (work / "artifact.json").write_text("{}")
    with pytest.raises(art.ArtifactError, match="reserved"):
        art.publish(nodes, node, work, {"k": 1}, tool_name="t", tool_version=None)
    assert not art.is_complete(nodes, node.id)


def test_a_second_publish_loses_unless_it_replaces(nodes: Path) -> None:
    node = add(nodes, "pop", {"n": 1})
    build(nodes, node, {"a": "first"})
    work = art.new_work_dir(nodes, node.id)
    (work / "a").write_text("second")
    with pytest.raises(art.AlreadyPublished):
        art.publish(nodes, node, work, {}, tool_name="t", tool_version=None)
    work = art.new_work_dir(nodes, node.id)
    (work / "a").write_text("second")
    art.publish(nodes, node, work, {}, tool_name="t", tool_version=None, replace=True)
    assert (artifact_dir(nodes, node.id) / "a").read_text() == "second"
    assert not list(node_dir(nodes, node.id).glob("artifact.replaced-*"))


def test_summary_collection(tmp_path: Path) -> None:
    work = tmp_path
    assert art.collect_summary(work, None) == {}
    (work / "summary.json").write_text('{"n": 3}')
    assert art.collect_summary(work, None) == {"n": 3}
    assert art.collect_summary(work, {"m": 1}) == {"m": 1}, "the return value wins over the file"
    with pytest.raises(art.ArtifactError, match="may return"):
        art.collect_summary(work, 7)
    with pytest.raises(art.ArtifactError, match="canonical"):
        art.collect_summary(work, {"x": float("nan")})
    with pytest.raises(art.ArtifactError, match="exceeds"):
        art.collect_summary(work, {"x": "y" * (art.MAX_SUMMARY_BYTES + 1)})
    (work / "summary.json").write_text("[1]")
    with pytest.raises(art.ArtifactError, match="object"):
        art.collect_summary(work, None)
    (work / "summary.json").write_text("{nope")
    with pytest.raises(art.ArtifactError, match="strict JSON"):
        art.collect_summary(work, None)
