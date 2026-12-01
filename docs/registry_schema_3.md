# Registry schema 3

The registry (`registry/simmgr.sqlite`, `PRAGMA user_version = 3`) is a graph of content-addressed
nodes. It is written only by the controller; workers never write it. The authoritative definitions are
`simmgr/registry_schema.py` (tables), `simmgr/identity.py` (node identity), `simmgr/status.py`
(statuses) and `simmgr/migrations.py` (versions). Complete specs are files, not columns:
`nodes/<node_id>/spec.json`.

## Node identity

`id` = the first 16 hexadecimal digits of the sha256 of the canonical JSON (`simmgr/canonical.py`)
of `{"kind", "schema", "behavior", "spec", "inputs"}`, where `inputs` maps input names to parent node
ids. The full digest is stored beside the id. The tool's name and git description are not part of
identity; schema strings are namespaced by the tool (`psgs.population/1`).

## Tables

| table | columns |
|---|---|
| `nodes` | `id`, `digest`, `kind`, `tool`, `schema`, `behavior`, `status` (derived), `attempt_count`, `best_attempt_id`, `artifact_path`, `summary_json`, `first_seen_at`, `updated_at` |
| `edges` | `child`, `input_name`, `parent` |
| `sheets` | `sheet_id`, `tool`, `name`, `source_path`, `sheet_json` (the sheet as written), `created_at` |
| `studies` | `study_id`, `sheet_id`, `collection_path`, `axis_values_json`, `replicates_json`, `spec_digest`, `created_at` |
| `study_nodes` | `study_id`, `local_name`, `node_id` |
| `attempts` | `attempt_id`, `node_id`, `attempt`, `status`, plan/group/array/Slurm ids, allocation, timestamps, `elapsed_seconds`, `max_rss_gb`, `max_rss_source`, `exit_code`, `exit_reason` |
| `plans` | `plan_id`, `plan_path`, `created_at`, `submitted_at`, `status`, `selection_summary`, `resource_model_id`, `notes` |
| `registry_metadata` | `key`, `value` |

The three hierarchies: collections are `studies.collection_path`; the graph is `edges`; packing is
`attempts.plan_id / group_id / array_id`.

## Statuses

One vocabulary, in `simmgr/status.py`. Attempts: `submitted`, `running`, `succeeded`, `failed_oom`,
`failed_timeout`, `failed_node`, `failed_simulator_error`, `failed_validation`, `failed_unknown`,
`not_started_due_to_group_failure`, `submission_failed`. A node's status is derived from its
attempts and parents: `succeeded` if any attempt succeeded, else the latest attempt's status, else
`blocked` (a parent failed or is blocked), `waiting` (a parent is not done), or `ready`.
Selection groups: `any`, `not_succeeded`, `pending` (`waiting`, `ready`, `blocked`), `active`, `failed`.

## Versions

New registries are created at version 3. Registries of schema 1 or 2 are not migrated and are refused
with an explanatory error. Future steps are added to `MIGRATIONS` in `simmgr/migrations.py`.
