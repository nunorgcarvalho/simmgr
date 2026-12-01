"""Registry schema 3: a graph of content-addressed nodes (integration design, section 6.5).

The registry is SQLite, written only by the controller. Complete specs are *files*
(``nodes/<id>/spec.json``, see :mod:`simmgr.nodestore`), not columns.

=================  =====================================================================
``nodes``          one row per node: id, full digest, kind, tool, schema, behavior,
                   derived status, attempt roll-up, artifact path, summary
``edges``          child, input name, parent (the data dependencies)
``sheets``         a sheet as written (canonical JSON), keyed by its digest
``studies``        one row per expanded study: collection path, axis values, replicate
                   indices, digest of the complete spec
``study_nodes``    which node each named role of a study uses (many studies share nodes)
``attempts``       one row per submission of a node
``plans``          one row per plan directory
=================  =====================================================================

The three hierarchies of the design map onto it: *collections* are ``studies.collection_path``,
*the graph* is ``edges``, *packing* is ``attempts.plan_id/group_id/array_id``.

``status`` values are defined in :mod:`simmgr.status` and nowhere else.
"""

from __future__ import annotations

SCHEMA_VERSION = 3


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS registry_metadata (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nodes (
  id TEXT PRIMARY KEY,
  digest TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL,
  tool TEXT NOT NULL,
  schema TEXT NOT NULL,
  behavior INTEGER NOT NULL,
  status TEXT NOT NULL,
  attempt_count INTEGER NOT NULL DEFAULT 0,
  best_attempt_id TEXT,
  artifact_path TEXT,
  summary_json TEXT,
  first_seen_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS edges (
  child TEXT NOT NULL,
  input_name TEXT NOT NULL,
  parent TEXT NOT NULL,
  PRIMARY KEY(child, input_name),
  FOREIGN KEY(child) REFERENCES nodes(id),
  FOREIGN KEY(parent) REFERENCES nodes(id)
);

CREATE TABLE IF NOT EXISTS sheets (
  sheet_id TEXT PRIMARY KEY,
  tool TEXT NOT NULL,
  name TEXT,
  source_path TEXT,
  sheet_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS studies (
  study_id TEXT PRIMARY KEY,
  sheet_id TEXT NOT NULL,
  collection_path TEXT NOT NULL,
  axis_values_json TEXT NOT NULL,
  replicates_json TEXT NOT NULL,
  spec_digest TEXT NOT NULL,
  created_at TEXT NOT NULL,
  FOREIGN KEY(sheet_id) REFERENCES sheets(sheet_id)
);

CREATE TABLE IF NOT EXISTS study_nodes (
  study_id TEXT NOT NULL,
  local_name TEXT NOT NULL,
  node_id TEXT NOT NULL,
  PRIMARY KEY(study_id, local_name),
  FOREIGN KEY(study_id) REFERENCES studies(study_id),
  FOREIGN KEY(node_id) REFERENCES nodes(id)
);

CREATE TABLE IF NOT EXISTS attempts (
  attempt_id TEXT PRIMARY KEY,
  node_id TEXT NOT NULL,
  attempt INTEGER NOT NULL,
  status TEXT NOT NULL,
  plan_id TEXT,
  group_id TEXT,
  array_id TEXT,
  slurm_job_id TEXT,
  slurm_array_task_id TEXT,
  allocated_time_minutes INTEGER,
  allocated_ram_gb REAL,
  allocated_cpus INTEGER,
  attempt_log_path TEXT,
  created_at TEXT NOT NULL,
  submitted_at TEXT,
  started_at TEXT,
  ended_at TEXT,
  elapsed_seconds REAL,
  max_rss_gb REAL,
  max_rss_source TEXT,
  exit_code INTEGER,
  exit_reason TEXT,
  updated_at TEXT NOT NULL,
  UNIQUE(node_id, attempt),
  FOREIGN KEY(node_id) REFERENCES nodes(id)
);

CREATE TABLE IF NOT EXISTS plans (
  plan_id TEXT PRIMARY KEY,
  plan_path TEXT NOT NULL,
  created_at TEXT NOT NULL,
  submitted_at TEXT,
  status TEXT NOT NULL,
  selection_summary TEXT,
  resource_model_id TEXT,
  notes TEXT
);

CREATE INDEX IF NOT EXISTS idx_nodes_kind ON nodes(kind);
CREATE INDEX IF NOT EXISTS idx_nodes_status ON nodes(status);
CREATE INDEX IF NOT EXISTS idx_edges_parent ON edges(parent);
CREATE INDEX IF NOT EXISTS idx_studies_sheet ON studies(sheet_id);
CREATE INDEX IF NOT EXISTS idx_studies_collection ON studies(collection_path);
CREATE INDEX IF NOT EXISTS idx_study_nodes_node ON study_nodes(node_id);
CREATE INDEX IF NOT EXISTS idx_attempts_node ON attempts(node_id);
CREATE INDEX IF NOT EXISTS idx_attempts_status ON attempts(status);
CREATE INDEX IF NOT EXISTS idx_attempts_plan_id ON attempts(plan_id);
CREATE INDEX IF NOT EXISTS idx_attempts_slurm_job_id ON attempts(slurm_job_id);
"""
