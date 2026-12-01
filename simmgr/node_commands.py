"""The ``run-node`` and ``run-node-group`` subcommands.

Both resolve the tool from ``--tool module:object`` or, when that is absent, from the
registry (every node row records the tool reference it was registered with; all requested
nodes must agree). Exit codes of ``run-node``: 0 built or skipped, 1 failed, 3 blocked
(a parent has no artifact), 75 claimed by another process (``EX_TEMPFAIL``: try again later).
``run-node-group`` exits 0 when every node ended built or skipped, else with the worst code
of its nodes (1 over 3 over 75).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Sequence

from .claims import DEFAULT_STALE_AFTER
from .config import configured_path, load_project_config, registry_path
from .grouprun import run_group
from .noderun import BLOCKED, CLAIMED, FAILED, NodeOutcome, run_node
from .registry import connect, row
from .tool import ToolHandle, resolve_tool

EXIT_CODES = {"built": 0, "skipped": 0, FAILED: 1, BLOCKED: 3, CLAIMED: 75}
_SEVERITY = {0: 0, 75: 1, 3: 2, 1: 3}


def exit_code(outcomes: Sequence[NodeOutcome]) -> int:
    codes = [EXIT_CODES[o.outcome] for o in outcomes]
    return max(codes, key=_SEVERITY.__getitem__, default=0)


def _tool_for(config: dict, node_ids: Sequence[str], reference: str | None) -> ToolHandle:
    if reference:
        return resolve_tool(reference)
    references = set()
    with connect(registry_path(config)) as conn:
        for node_id in node_ids:
            record = row(conn, "SELECT tool FROM nodes WHERE id = ?", (node_id,))
            if record is None:
                raise SystemExit(f"node {node_id} is not in the registry; pass --tool module:object")
            references.add(record["tool"])
    if len(references) != 1:
        raise SystemExit(f"the nodes belong to several tools {sorted(references)}; run them separately with --tool")
    return resolve_tool(references.pop())


def run_node_command(
    project_config: str | Path | None,
    node_id: str,
    tool: str | None = None,
    force: bool = False,
    stale_after: float = DEFAULT_STALE_AFTER,
    global_config: str | Path | None = None,
) -> int:
    config = load_project_config(project_config, global_config)
    handle = _tool_for(config, [node_id], tool)
    outcome = run_node(configured_path(config, "nodes_dir"), node_id, handle, force=force, stale_after=stale_after)
    print(json.dumps(outcome.as_dict(), sort_keys=True))
    return exit_code([outcome])


def run_node_group_command(
    project_config: str | Path | None,
    node_ids: Sequence[str],
    tool: str | None = None,
    force: bool = False,
    stale_after: float = DEFAULT_STALE_AFTER,
    cache_size: int = 2,
    group_log: str | Path | None = None,
    global_config: str | Path | None = None,
) -> int:
    config = load_project_config(project_config, global_config)
    handle = _tool_for(config, list(node_ids), tool)
    result = run_group(configured_path(config, "nodes_dir"), node_ids, handle, cache_size=cache_size, force=force,
                       stale_after=stale_after, group_log=group_log)
    for outcome in result.outcomes:
        print(json.dumps(outcome.as_dict(), sort_keys=True))
    print(json.dumps({"counts": result.counts(), "cache_hits": result.cache_hits, "cache_loads": result.cache_loads}, sort_keys=True),
          file=sys.stderr)
    return exit_code(result.outcomes)
