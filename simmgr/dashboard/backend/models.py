from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class TableResponse(BaseModel):
    rows: list[dict[str, Any]]
    total: int
    limit: int
    offset: int


class RunFilters(BaseModel):
    status: list[str] | None = None
    manifest_id: str | None = None
    replicate_min: int | None = None
    replicate_max: int | None = None
    search: str | None = None
    limit: int = Field(default=500, ge=1, le=5000)
    offset: int = Field(default=0, ge=0)


class AttemptFilters(BaseModel):
    status: list[str] | None = None
    plan_id: str | None = None
    failed_only: bool = False
    succeeded_only: bool = False
    search: str | None = None
    limit: int = Field(default=500, ge=1, le=5000)
    offset: int = Field(default=0, ge=0)


class LogReadRequest(BaseModel):
    path: str
    max_lines: int = Field(default=300, ge=1, le=10000)
    tail: bool = True
    pretty_jsonl: bool = True


class PlanJobsRequest(BaseModel):
    where: str | None = None
    status: str | None = None
    pilot_set: str | None = None
    resource_model: str | None = None
    retry_policy: Literal["oom", "timeout"] | None = None
    generous_resources: bool = False
    one_run_per_group: bool = False


class SubmitJobsRequest(BaseModel):
    plan: str = "latest"
    dry_run: bool = True
    confirm: bool = False


class CollectStatusRequest(BaseModel):
    plan: str | None = None
    attempt: str | None = None


class IngestManifestRequest(BaseModel):
    manifest: str = "latest"


class CommandRecord(BaseModel):
    command_id: str
    command_type: str
    status: str
    project_config_path: str
    arguments: dict[str, Any]
    started_at: str
    ended_at: str | None = None
    stdout: str = ""
    stderr: str = ""
    result: Any = None
    error_message: str = ""
