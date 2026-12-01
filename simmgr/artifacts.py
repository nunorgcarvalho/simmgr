"""The artifact store: any node kind's output, with an atomic completion marker.

A node's artifact is the directory ``nodes/<id>/artifact/`` and the file
``nodes/<id>/artifact/artifact.json`` is its completion marker (integration design, 6.2).
The marker is the only definition of "complete". It records the node's identity (``node_id``,
``digest``, ``spec_digest``), kind, tool, tool version, every file with its size and sha256,
a small tool-supplied ``summary``, and provenance (owner, timing).

Atomicity. A build happens in a private work directory ``nodes/<id>/work-<token>/`` next to
the final location. After the tool returns, the marker is written into the work directory
last, and then the whole directory is renamed to ``artifact/``. The rename is the single step
that makes the artifact visible, so ``artifact/`` either does not exist or is complete and
carries its marker; an interrupted build leaves only a ``work-*`` directory, which the next
owner of the node's claim deletes. This carries over the population store's rule (meta file
written last, partial builds never reusable) without relying on a particular file name inside
the tool's output. Consequence for tools: an artifact is built in a directory other than the
one it ends in, so it must not store absolute paths to its own files.

A tool supplies the summary either as the return value of ``run`` (a mapping) or as a file
``summary.json`` in its output directory. ``artifact.json`` is reserved.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from . import __version__
from .atomic_io import atomic_write_json
from .canonical import canonical_json, check_canonical, loads_strict
from .identity import Node
from .nodestore import ARTIFACT_DIR, MARKER_FILE, artifact_dir, marker_path, node_dir, read_node
from .time_utils import utc_now
from .tool import Artifact

MARKER_SCHEMA = "simmgr.artifact/1"
SUMMARY_FILE = "summary.json"
MAX_SUMMARY_BYTES = 64 * 1024
WORK_PREFIX = "work-"


class ArtifactError(ValueError):
    """A tool's output cannot be published as an artifact (it fails validation)."""


class AlreadyPublished(ArtifactError):
    """Another process published a complete artifact for the node first."""


@dataclass(frozen=True)
class Check:
    """Result of inspecting a node's artifact: ``ok`` and, when not, ``reason``."""

    ok: bool
    reason: str = ""

    def __bool__(self) -> bool:
        return self.ok


def new_work_dir(nodes_dir: str | Path, node_id: str, token: str | None = None) -> Path:
    work = node_dir(nodes_dir, node_id) / f"{WORK_PREFIX}{token or uuid.uuid4().hex}"
    work.mkdir(parents=True)
    return work


def clean_work_dirs(nodes_dir: str | Path, node_id: str) -> list[str]:
    """Delete leftover work directories (call only while holding the node's claim)."""
    removed = []
    base = node_dir(nodes_dir, node_id)
    if base.is_dir():
        for child in base.iterdir():
            if child.name.startswith(WORK_PREFIX):
                shutil.rmtree(child, ignore_errors=True)
                removed.append(child.name)
    return removed


def check_artifact(nodes_dir: str | Path, node_id: str, verify: str = "size") -> Check:
    """Is the node's artifact complete and consistent with its spec?

    ``verify``: ``"marker"`` only reads the marker; ``"size"`` (default) also checks that every
    listed file exists with its recorded size; ``"full"`` re-hashes every file.
    """
    if verify not in ("marker", "size", "full"):
        raise ValueError(f"verify must be 'marker', 'size' or 'full', got {verify!r}")
    marker = marker_path(nodes_dir, node_id)
    try:
        data = loads_strict(marker.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Check(False, "no completion marker")
    except (OSError, ValueError) as exc:
        return Check(False, f"unreadable marker: {exc}")
    if not isinstance(data, dict) or data.get("schema") != MARKER_SCHEMA:
        return Check(False, "marker has an unknown schema")
    if data.get("node_id") != node_id:
        return Check(False, f"marker belongs to node {data.get('node_id')!r}")
    try:
        node = read_node(nodes_dir, node_id)
    except (OSError, ValueError) as exc:
        return Check(False, f"node spec unavailable: {exc}")
    if data.get("digest") != node.digest:
        return Check(False, "marker digest does not match the node's identity")
    if verify == "marker":
        return Check(True)
    root = artifact_dir(nodes_dir, node_id)
    for rel, info in (data.get("files") or {}).items():
        path = root / rel
        try:
            size = path.stat().st_size
        except OSError:
            return Check(False, f"missing file {rel}")
        if size != info.get("size"):
            return Check(False, f"file {rel} has size {size}, marker says {info.get('size')}")
        if verify == "full" and _sha256(path) != info.get("sha256"):
            return Check(False, f"file {rel} does not match its digest")
    return Check(True)


def is_complete(nodes_dir: str | Path, node_id: str, verify: str = "size") -> bool:
    return bool(check_artifact(nodes_dir, node_id, verify))


def read_marker(nodes_dir: str | Path, node_id: str) -> dict[str, Any]:
    return loads_strict(marker_path(nodes_dir, node_id).read_text(encoding="utf-8"))


def artifact_digest(marker: Mapping[str, Any]) -> str:
    """A digest of an artifact's content: its file names, sizes and sha256 sums."""
    from .canonical import canonical_digest

    return canonical_digest(dict(marker.get("files") or {}))


def stale_inputs(nodes_dir: str | Path, node_id: str) -> list[str]:
    """Parents whose artifact no longer matches the one this node's artifact was built from.

    A ``--force`` rebuild of a parent keeps its children (design: identity covers behavior, so a
    correct rebuild gives the same content). If the rebuild differs anyway (a nondeterministic
    tool, or a repaired artifact), the children built from the old content are listed here.
    A parent without a complete artifact is listed too; markers from before ``inputs`` was
    recorded have nothing to compare and report nothing.
    """
    recorded = read_marker(nodes_dir, node_id).get("inputs") or {}
    stale = []
    for parent, digest in sorted(recorded.items()):
        if not is_complete(nodes_dir, parent, "marker") or artifact_digest(read_marker(nodes_dir, parent)) != digest:
            stale.append(parent)
    return stale


def open_artifact(nodes_dir: str | Path, node_id: str, verify: str = "size") -> Artifact:
    """The :class:`Artifact` handed to tools, or ``ArtifactError`` if the node is not complete."""
    result = check_artifact(nodes_dir, node_id, verify)
    if not result:
        raise ArtifactError(f"node {node_id} has no complete artifact: {result.reason}")
    marker = read_marker(nodes_dir, node_id)
    return Artifact(node_id=node_id, kind=marker["kind"], path=artifact_dir(nodes_dir, node_id), summary=marker["summary"])


def collect_summary(work: Path, returned: Any) -> dict[str, Any]:
    """The tool's summary: the mapping ``run`` returned, else ``summary.json``, else empty."""
    if returned is not None:
        if not isinstance(returned, Mapping):
            raise ArtifactError(f"run() returned {type(returned).__name__}; it may return a summary mapping or None")
        summary: Any = dict(returned)
    elif (work / SUMMARY_FILE).is_file():
        try:
            summary = loads_strict((work / SUMMARY_FILE).read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ArtifactError(f"{SUMMARY_FILE} is not strict JSON: {exc}") from exc
        if not isinstance(summary, dict):
            raise ArtifactError(f"{SUMMARY_FILE} must hold a JSON object")
    else:
        summary = {}
    try:
        check_canonical(summary)
    except (TypeError, ValueError) as exc:
        raise ArtifactError(f"the summary is not canonical JSON: {exc}") from exc
    if len(canonical_json(summary).encode("utf-8")) > MAX_SUMMARY_BYTES:
        raise ArtifactError(f"the summary exceeds {MAX_SUMMARY_BYTES} bytes; keep it small and put data in files")
    return summary


def publish(
    nodes_dir: str | Path,
    node: Node,
    work: Path,
    summary: Mapping[str, Any],
    *,
    tool_name: str,
    tool_version: str | None,
    owner: Mapping[str, Any] | None = None,
    elapsed_seconds: float | None = None,
    replace: bool = False,
    input_digests: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Write the marker into ``work`` and rename it to ``artifact/``; return the marker.

    ``input_digests`` (parent node id to :func:`artifact_digest`) is recorded as ``inputs`` so
    that :func:`stale_inputs` can tell later that a parent was rebuilt with different content.

    Raises :class:`ArtifactError` if the output is invalid, or if a complete artifact already
    exists and ``replace`` is false (somebody else finished first; the caller discards ``work``).
    """
    if (work / MARKER_FILE).exists():
        raise ArtifactError(f"{MARKER_FILE} is reserved for simmgr; the tool must not write it")
    files = {}
    for path in sorted(p for p in work.rglob("*") if p.is_file()):
        files[path.relative_to(work).as_posix()] = {"size": path.stat().st_size, "sha256": _sha256(path)}
    if not files and not summary:
        raise ArtifactError("the tool wrote no files and returned no summary")
    marker = {
        "schema": MARKER_SCHEMA,
        "node_id": node.id,
        "digest": node.digest,
        "spec_digest": _spec_digest(node),
        "kind": node.kind,
        "tool": tool_name,
        "tool_version": tool_version,
        "simmgr_version": __version__,
        "files": files,
        "inputs": dict(input_digests or {}),
        "summary": dict(summary),
        "created_at": utc_now(),
        "elapsed_seconds": elapsed_seconds,
        "owner": dict(owner) if owner else None,
    }
    atomic_write_json(work / MARKER_FILE, marker)  # last write inside the work directory
    final = artifact_dir(nodes_dir, node.id)
    if final.exists():
        if is_complete(nodes_dir, node.id) and not replace:
            raise AlreadyPublished(f"node {node.id} already has a complete artifact")
        aside = final.with_name(f"{ARTIFACT_DIR}.replaced-{uuid.uuid4().hex}")
        try:
            os.rename(final, aside)  # an incomplete leftover, or the artifact being replaced by --force
        except OSError as exc:
            raise ArtifactError(f"cannot move the existing artifact of node {node.id} aside: {exc}") from exc
        shutil.rmtree(aside, ignore_errors=True)
    try:
        os.rename(work, final)
    except OSError as exc:  # another process published between the check and the rename
        raise AlreadyPublished(f"node {node.id}: could not publish the artifact: {exc}") from exc
    return marker


def _spec_digest(node: Node) -> str:
    from .canonical import canonical_digest

    return canonical_digest(dict(node.spec))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()
