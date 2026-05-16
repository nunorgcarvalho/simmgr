from __future__ import annotations

import json
from typing import Any

from ...dashboard_data import attempt_rows, run_rows
from .models import AttemptFilters, RunFilters, TableResponse


def filtered_runs(config: dict[str, Any], filters: RunFilters) -> TableResponse:
    data = run_rows(config)
    if filters.status:
        wanted = set(filters.status)
        if "any" not in wanted:
            include_not_succeeded = "not_succeeded" in wanted
            explicit = wanted - {"not_succeeded"}
            data = [
                row
                for row in data
                if row.get("status") in explicit or (include_not_succeeded and row.get("status") != "succeeded")
            ]
    if filters.manifest_id:
        data = [row for row in data if row.get("first_manifest_id") == filters.manifest_id or row.get("last_manifest_id") == filters.manifest_id]
    if filters.replicate_min is not None:
        data = [row for row in data if int(row.get("replicate") or 0) >= filters.replicate_min]
    if filters.replicate_max is not None:
        data = [row for row in data if int(row.get("replicate") or 0) <= filters.replicate_max]
    if filters.search:
        needle = filters.search.lower()
        data = [row for row in data if needle in json.dumps(row, sort_keys=True, default=str).lower()]
    total = len(data)
    return TableResponse(rows=data[filters.offset : filters.offset + filters.limit], total=total, limit=filters.limit, offset=filters.offset)


def filtered_attempts(config: dict[str, Any], filters: AttemptFilters) -> TableResponse:
    data = attempt_rows(config)
    if filters.status:
        wanted = set(filters.status)
        if "any" not in wanted:
            include_not_succeeded = "not_succeeded" in wanted
            explicit = wanted - {"not_succeeded"}
            data = [
                row
                for row in data
                if row.get("status") in explicit or (include_not_succeeded and row.get("status") != "succeeded")
            ]
    if filters.plan_id:
        data = [row for row in data if row.get("plan_id") == filters.plan_id]
    if filters.failed_only:
        data = [row for row in data if str(row.get("status", "")).startswith("failed")]
    if filters.succeeded_only:
        data = [row for row in data if row.get("status") == "succeeded"]
    if filters.search:
        needle = filters.search.lower()
        data = [row for row in data if needle in json.dumps(row, sort_keys=True, default=str).lower()]
    total = len(data)
    return TableResponse(rows=data[filters.offset : filters.offset + filters.limit], total=total, limit=filters.limit, offset=filters.offset)


def single_run(config: dict[str, Any], run_id: str) -> dict[str, Any]:
    matches = [row for row in run_rows(config) if row["run_id"] == run_id]
    if not matches:
        raise KeyError(run_id)
    attempts = [row for row in attempt_rows(config) if row["run_id"] == run_id]
    return {"run": matches[0], "attempts": attempts}


def single_attempt(config: dict[str, Any], attempt_id: str) -> dict[str, Any]:
    matches = [row for row in attempt_rows(config) if row["attempt_id"] == attempt_id]
    if not matches:
        raise KeyError(attempt_id)
    return matches[0]
