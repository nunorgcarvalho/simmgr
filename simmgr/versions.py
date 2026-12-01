"""Nodes built by another version of their tool.

A node's identity is its spec; the tool's code is not part of it, so after the tool changes, nodes
built by the older code still count as done. The tool may expose a ``version`` (attribute or
method; for popstatgensim the package version and the git commit of the imported source). The
completion marker records the version that built the artifact (``tool_version``), and the planner
lists the done nodes of its closure whose recorded version differs from the tool's current one;
``simmgr plan --rebuild-other-versions`` schedules them as forced rebuilds. A marker without a
version (written before the tool had one) differs from any current version. A tool without a
version is never compared.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Mapping

from .artifacts import read_marker
from .frontier import Graph
from .noderun import tool_version
from .tool import ToolHandle


def other_version_nodes(
    graph: Graph, node_ids: Iterable[str], nodes_dir: str | Path, handles: Mapping[str, ToolHandle]
) -> dict[str, tuple[str | None, str]]:
    """``{node_id: (recorded version or None, current version)}`` for done nodes of another version.

    A node is done here when its marker is readable and names the node (the planner's own test is
    the registry or the marker; this reads only markers, once per node).
    """
    current = {ref: tool_version(handle) for ref, handle in handles.items()}
    out: dict[str, tuple[str | None, str]] = {}
    for node_id in node_ids:
        want = current.get(graph.nodes[node_id].tool)
        if want is None:
            continue
        try:
            marker = read_marker(nodes_dir, node_id)
        except (OSError, ValueError):
            continue  # no complete artifact: nothing to rebuild for a version
        if marker.get("node_id") != node_id:
            continue
        if marker.get("tool_version") != want:
            out[node_id] = (marker.get("tool_version"), want)
    return out
