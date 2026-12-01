from __future__ import annotations

import operator
import re
from collections import Counter
from pathlib import Path
from typing import Any

from .canonical import parse_params_json
from .canonical import canonical_json
from .config import configured_path, load_project_config, registry_path
from . import status as st
from .nodestore import read_spec
from .registry import connect, rows
from .tsv import write_tsv

OPS = {
    "==": operator.eq,
    "!=": operator.ne,
    ">=": operator.ge,
    "<=": operator.le,
    ">": operator.gt,
    "<": operator.lt,
}

QUERY_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\s*(==|!=|>=|<=|>|<)\s*(.+?)\s*$")


def query_runs(
    project_config: str | Path | None = None,
    where: str | None = None,
    status: str | None = None,
    output: str | Path | None = None,
    global_config: str | Path | None = None,
) -> list[dict[str, Any]]:
    config = load_project_config(project_config, global_config)
    with connect(registry_path(config)) as conn:
        data = node_rows(conn, config)
    status = effective_status(status)
    if status:
        data = [r for r in data if status_matches(r["status"], status)]
    if where:
        data = [r for r in data if _matches(r, where)]
    if output:
        write_tsv(output, data, list(data[0].keys()) if data else ["node_id"])
    return data


def node_rows(conn, config: dict[str, Any]) -> list[dict[str, Any]]:
    """One dict per node: id as ``node_id``, kind, tool, status, attempt roll-up and its spec as ``params_json``."""
    data = rows(
        conn,
        """
        SELECT n.id AS node_id, n.kind, n.tool, n.status, n.attempt_count, n.best_attempt_id, n.first_seen_at, n.updated_at
        FROM nodes n ORDER BY n.id
        """,
    )
    nodes_dir = configured_path(config, "nodes_dir")
    for item in data:
        item["params_json"] = canonical_json(read_spec(nodes_dir, item["node_id"]))
    return data


def effective_status(status: str | None) -> str:
    return status or st.ANY


def status_matches(actual: str, requested: str) -> bool:
    return st.matches(actual, requested)


def status_summary_text(data: list[dict[str, Any]], label: str = "selected runs") -> str:
    counts = Counter(str(row.get("status", "")) for row in data)
    pieces = [f"{status}={count}" for status, count in sorted(counts.items())]
    summary = ", ".join(pieces) if pieces else "none"
    return f"Status summary for {label}: {summary}"


def should_print_status_summary(status: str | None) -> bool:
    return effective_status(status) in {st.ANY, st.NOT_SUCCEEDED}


def _matches(row: dict[str, Any], expr: str) -> bool:
    match = QUERY_RE.match(expr)
    if not match:
        raise ValueError(f"Unsupported query expression: {expr}")
    key, op, raw_value = match.groups()
    actual = _lookup(row, key)
    if actual is None and op not in {"==", "!="}:
        return False  # a path the row does not have never satisfies an ordering
    expected = _coerce(raw_value, actual)
    if key == "status" and op in {"==", "!="} and expected in st.GROUPS:
        matched = status_matches(str(actual), str(expected))
        return matched if op == "==" else not matched
    return bool(OPS[op](actual, expected))


def _lookup(row: dict[str, Any], key: str) -> Any:
    if key.startswith("params."):
        value: Any = parse_params_json(row["params_json"])
        for part in key.split(".")[1:]:
            value = value.get(part) if isinstance(value, dict) else None
        return value
    return row.get(key)


def _coerce(text: str, actual: Any) -> Any:
    text = text.strip()
    if text[:1] in {"'", '"'} and text[-1:] == text[0]:
        return text[1:-1]
    if isinstance(actual, int):
        return int(text)
    if isinstance(actual, float):
        return float(text)
    if text.lower() in {"true", "false"}:
        return text.lower() == "true"
    try:
        if "." in text:
            return float(text)
        return int(text)
    except ValueError:
        return text
