# Scheduling: the frontier, packing, chaining and local runs

How simmgr turns registered nodes into Slurm arrays or local work (integration design, section
6.4). Code: `simmgr/frontier.py`, `packing.py`, `sbatch.py`, `scheduler.py`, `collect.py`,
`localrun.py`, `scheduler_cli.py`. Node directories, claims and `run-node` are in
`docs/node_directory.md`; registry tables and statuses in `docs/registry_schema_3.md`.

## Commands

```
simmgr plan    [selection] [--chain] [--force NODE ...] [--force-descendants] [--retry-failed]
               [--retry-policy oom|timeout|auto] [--resource-model latest|none|FILE]
               [--one-node-per-group] [--max-nodes-per-group N]
simmgr submit  [--plan plan_NNN|latest] [--dry-run]
simmgr collect [--plan plan_NNN]
simmgr run     [selection] [planning options]                 plan and submit once
simmgr run     ... --until-done [--poll-seconds S]            loop collect, plan, submit
simmgr run     ... --local [--jobs N] [--batch-size B]         run here in a process pool
simmgr run-plan-task --plan P --array A --index I              what one array task runs
```

Selection: `--node ID` (repeatable), `--nodes-file F` (one id per line, or a pilot set TSV),
`--kind K`, `--sheet SHEET_ID`, `--set PATH` (a collection path and everything below it),
`--descendants-of ID`. Without selection every registered node is a target. **The ancestors of
the targets are always included**, since a node cannot be built without them. A richer
selection language (S6) only has to produce node ids for `Selection.node_ids`.

## The frontier

Every node of the closure (targets plus ancestors) is classified once, parents first:

| state | when |
|---|---|
| done | its artifact is complete: recorded by `collect`, an attempt succeeded, or its marker is on disk (unless forced) |
| in flight | it has an active attempt (`submitted` or `running`) |
| planned, wave w | schedulable now (see the wave rule) |
| unavailable | `failed` (latest attempt failed; schedulable with `--retry-failed`), `blocked` (a parent is failed or blocked), `claimed` (a live process holds its claim), `active` (a local attempt is running), `waiting` (a parent is not done and chaining is off) |

**Wave rule.** Wave 0 holds the nodes whose parents are all done. With `--chain`, a node whose
parents are done, in flight or planned goes in wave `1 + max(parent waves)`, a done or in-flight
parent counting as wave -1. Without `--chain` only wave 0 is planned. This is possible before the
parents exist because resources are predicted from specs.

**A failed parent blocks only its descendants**; every other branch is planned as usual.

## Packing

Per planned node the resource model gives a predicted time, RAM and CPUs
(`resources.predict_nodes`: the latest learned model for the node's kind, else the per-kind
fallbacks `resources.kinds.<kind>.{time_minutes, ram_gb, cpus}`, else the global defaults;
retry multipliers for `--retry-policy`). A node *needs* its predicted time times
`safety_time_multiplier`.

- **Groups** (one group = one array task = nodes run in sequence by one process). A kind
  declared `packing: one_per_job` gets one group per node. That is how different estimators on
  the same population and sample run in parallel, one Slurm job each. Other nodes are bucketed by
  `(wave, tool, ram, cpus)`, ordered by `(main parent, id)` so siblings are adjacent, and a group
  is filled until the sum of needs would pass `max_job_time_minutes` (720 on `short`) or until
  `max_nodes_per_group`. A group's time is that sum rounded up on the time ladder, capped at
  the limit. A node whose own need passes the limit runs alone, capped, flagged `time_capped`.
- **Affinity.** The group runner orders a group's nodes by main parent and keeps a small cache
  of loaded parents (`tool.load`), so siblings in one group load their shared parent once.
  Packing keeps siblings contiguous, so a split costs at most one extra load per group
  boundary.
- **Arrays**: groups of one wave with the same `(time, ram, cpus)`, split at `max_array_size`.

## Chaining

Each array depends, with `--dependency=afterany`, on the arrays that hold a parent of one of its
members, and on the Slurm jobs of members' parents that were in flight when planning (dropped at
submit if they are no longer active in the registry, since Slurm may have forgotten them).
`afterany` and not `afterok`: one failed population must not hold back the other nodes of the
same array. Instead every node checks its parents' completion markers when it starts and ends
`blocked` when one is missing (`run_node`), so a failure propagates as `blocked_by_parent`
attempts down its own branch only.

## Plans and submission

`plan` writes `plans/plan_NNN/`: `plan.json` (summary), `selected_nodes.tsv`,
`skipped_nodes.tsv` (unavailable nodes and why), `resource_predictions.tsv`, `groups.tsv`,
`arrays.tsv` and `sbatch_commands.sh`, plus a `plans` row with status `created`. `groups.tsv` and
`arrays.tsv` are authoritative: `submit` and the array tasks read them, and the script is
rendered by the same function that builds `submit`'s command lines (`sbatch.sbatch_argv`).

`submit` refuses a plan that is not `created` (a plan is submitted once) or that is stale (one
of its nodes has gained an active attempt or completed since). It writes the attempt ids into
`groups.tsv` *before* calling `sbatch` (a task may start immediately), submits arrays in
dependency order, and **creates attempt rows only after `sbatch` succeeded for their array**. If
`sbatch` fails, the later arrays are not submitted, the plan becomes `partially_submitted`, and
the next plan picks up the rest (its nodes are ready or waiting on in-flight parents).

An array task (`run-plan-task`) reads its group from the plan directory, never the registry,
and runs it with the group runner. Each node's events carry its `attempt_id`, `plan_id` and
`group_id`. The group log `logs/groups/<plan>_<group>.jsonl` has `group_node_started` and
`group_node_finished` lines per attempt, and is the attempt's `attempt_log_path`.

## Collect

`collect` updates active attempts, in order of evidence: the group log's outcome (built or
skipped → `succeeded`; failed → its status; blocked → `blocked_by_parent`; claimed →
`claimed_elsewhere`); else a complete marker → `succeeded`; else, once Slurm (`sacct`) reports
the job ended, `failed_oom`/`failed_timeout`/`failed_node`/`failed_unknown` for an attempt that
started, and `not_started_due_to_group_failure` for one that never started in a group that ran.
It then records every complete artifact the registry does not know (whoever made it, for
example a manual `run-node`) and refreshes statuses, which moves the frontier.

**Failure classes.** sacct's state gives the class when it is specific (`OUT_OF_MEMORY`,
`TIMEOUT`, `NODE_FAIL`/`PREEMPTED`/`BOOT_FAIL`). When sacct has nothing, or only a generic
`FAILED`/`CANCELLED`, the array task's stderr file (`logs/slurm/<plan>_<array>.<job>_<task>.err`)
decides: `oom_kill`/`Out of memory`/`MemoryError` is OOM, `DUE TO TIME LIMIT` is a timeout,
`NODE_FAIL`/`PREEMPTION`/`BOOT_FAIL` a node failure (memory wins when several appear). stderr
belongs to the whole group, so it is applied only to the one node that had started and not
finished; a node that *finished* with a generic failure is reclassified from stderr only when
it was killed by a signal (exit code -9/137) or was the last node to start in its group, so an
early ordinary failure never inherits a later node's OOM. A group whose job ended before a node
started marks that node `not_started_due_to_group_failure`.

**Memory and the assessment.** `max_rss_gb` has three sources. `worker`: the group runner resets
the kernel's resident-set high-water mark before each node (`/proc/self/clear_refs`) and reads
`VmHWM` after it (`simmgr/memory.py`), so every node has its own peak, recorded in its
`group_node_finished` line (`peak_rss_gb`) and preferred by `collect`; it covers the worker
process and the cache of loaded parents, not child processes. `slurm`: sacct's MaxRSS for a node
alone in its task. `group_peak`: sacct's MaxRSS of the task, kept as an upper bound for each
member of a multi-node group. sacct is consulted only when the task ran at least twice the
accounting interval (`JobAcctGatherFrequency` from `scontrol show config`, default 30 s), since the
sampler misses short tasks (a ten-second task reports about a megabyte). Attempts that ended before
sacct had the figure are completed by a later collect (within 48 hours; once sacct says the job is
over without a trusted figure the attempt is marked `unavailable` and not probed again). Each
collect rewrites `plans/<plan>/resource_assessment.tsv` for the plans it touched: prediction
versus observation (time and memory ratios, use of the allocation) and a `verdict` (`oom`,
`timeout`, `ram_tight`/`time_tight` above 90% of the allocation, `over_allocated` below 25%, `ok`,
`unknown`). The allocation belongs to the group, so a multi-node group has a `group` row
(`row_type`, `group_id`, `group_size`; `node_id` is the group id) comparing the group's allocation
with the sum of its members' elapsed times and their largest peak, and its members' `node` rows
carry their own figures and predictions but no allocation (verdict `oom`/`timeout`, else
`in_group`). A node alone in its task has one `node` row judged against its allocation.

## Tool versions (`simmgr/versions.py`)

A node's identity is its spec, not the tool's code, so nodes built by an older version of a tool
still count as done. A tool may expose `version` (an attribute or a method; popstatgensim gives the
package version and the git commit of the imported source). The completion marker records it as
`tool_version`. `simmgr plan` (and `run`) lists the done nodes of the selection and its ancestors
whose marker version differs from the tool's current one (a marker without a version differs too;
a tool without a version is not compared): count, `old -> new` versions and a sample go in the
report, and `flags.other_version_nodes` in `plan.json`. `--rebuild-other-versions` plans them as
forced rebuilds (their descendants are kept; select `--descendants-of` or use `--force-descendants`
for more). The check reads one marker per node of the closure.

## Retries (`simmgr/retry.py`)

A node whose latest run failed is unavailable unless a rule lets it through (`blocked_by_parent`
and `claimed_elsewhere` are not runs and do not count). Rules, in order:

1. **Ceiling.** A `failed_oom` whose allocation was already `max_ram_gb`, or a `failed_timeout`
   already at `max_job_time_minutes`, is not retried: the request cannot grow. Raise the limit.
2. **`--retry-failed`**: every failed status.
3. **`--retry-policy oom|timeout|auto`**: nodes that failed that way (`auto`: either), each with
   the previous allocation of that resource times `oom_retry_multiplier`/`timeout_retry_multiplier`.
4. **Automatic**, no flag: `retry.auto` (default `not_started_due_to_group_failure` and
   `failed_node`), which say nothing about the node itself. Listing `failed_oom`/`failed_timeout`
   there also turns on the matching escalation.

**Cap.** `retry.max_attempts` (default 3; `null` for none) bounds the runs of one node. It always
bounds automatic retries and `run --until-done` (which passes `--retry-failed` every round and
would otherwise loop on a deterministic failure); a single `plan --retry-failed` or
`--retry-policy` ignores it. Local runs retry by the same rules.

```yaml
retry:
  max_attempts: 3
  auto: [not_started_due_to_group_failure, failed_node]
```

## Resource models per kind

`learn-resources` without `--kind` fits one model per node kind (`resource_model_NNN.json`, each
recording its kind) for every kind with at least two successful timed attempts and reports the
rest as skipped; a node is predicted with the newest model of its own kind, else the kind
fallback. Features are the tool's `features(kind, spec)` or the spec's numeric leaves.
`resources.model` sets feature options for every kind and `resources.kinds.<kind>.model`
overrides it key by key for one kind (`numeric_parameters`, `categorical_parameters`,
`include_log_terms`, `include_square_terms`, `include_pairwise_products`, `ridge_lambda`).
Memory is fitted from exact peaks (single-node attempts with a sacct figure) and censored
bounds (success: below the allocation; OOM: above it).

## Decisions

**`blocked` (exit 3) and `claimed` (exit 75) are non-runs.** Their attempts are kept as a
truthful record of the submission (`blocked_by_parent`, `claimed_elsewhere`), but status
derivation ignores them: the node's status comes from its other attempts and its parents. So a
chained node that found its parent missing becomes `blocked` while the parent is failed and
`ready` again once the parent is retried and succeeds, with nothing to reset by hand. A node
another live process was building becomes `ready` again. The frontier also never plans a node
whose claim is held by a live process (the same staleness rule as the claim itself), so a
running local build is not chased by Slurm tasks that would only exit 75. Neither non-run counts
as a failure for retry policies.

**`--force` does not invalidate descendants.** A node's identity covers its complete spec, its
parents and the tool's behavior version, so a rebuild of a correct tool produces the same
content and the descendants stay valid. A change in what a tool computes must bump `behavior`,
which gives new ids and so new descendants. `--force` is for a suspect or damaged artifact; it
replaces the artifact atomically and keeps the descendants. `--force-descendants` rebuilds the
whole subtree when that is what is wanted (in later waves with `--chain`). On Slurm a forced
node stays `succeeded` while its rebuild is in flight, since the old artifact is valid until
replaced. A failed rebuild leaves the old artifact in place.

**`not_started_due_to_group_failure` counts as failed** (S1's vocabulary) but is retried
automatically (see Retries): it says nothing about the node, so waiting for a flag would only
delay it. Descendants of such a node wait until it has run.

## Local runs

`run --local --jobs N` classifies like `plan --chain`, except that a node whose parent is in
flight on Slurm waits (a local run does not wait for Slurm). It dispatches *batches* as soon as
they are ready: a `one_per_job` node alone; ready siblings of other kinds (same tool, same main
parent) split into `min(N, n)` batches (at most `--batch-size` each), so a shared parent is
loaded once per batch while all workers stay busy. A node that ends without an artifact stops
its descendants in the run; everything else continues. The controller process records one
attempt per dispatched node (status `running`, no Slurm job) and finalizes it from the outcome;
attempts still open when the run stops are finalized as `failed_unknown` (or `succeeded` if the
marker exists). Local runs write `plans/plan_NNN/` too (`selected_nodes.tsv`,
`skipped_nodes.tsv`, `local_batches.tsv`, `plan.json`) with plan status `run_locally`.

## Configuration

```yaml
resources:
  max_job_time_minutes: 720      # the partition's limit; groups fill up to it
  min_time_minutes: 5
  default_time_minutes: 10
  default_ram_gb: 2
  safety_time_multiplier: 1.25
  safety_ram_multiplier: 1.25
  max_nodes_per_group: null      # optional cap on group size
  kinds:                         # optional per-kind fallbacks
    population: {time_minutes: 120, ram_gb: 16, cpus: 4}
  model: {}                      # learn-resources feature options (default: every numeric feature)
  # kinds.<kind>.model: {...}    # the same, for one kind only
  oom_retry_multiplier: 2.0
  timeout_retry_multiplier: 2.0
retry:
  max_attempts: 3                # runs per node bounding automatic retries and --until-done; null: none
  auto: [not_started_due_to_group_failure, failed_node]
slurm:
  partition: short
  account: ""
  max_array_size: 1000
  python_executable: null        # default: the controller's interpreter
  setup: null                    # shell run before each task, e.g. "source ~/venv/bin/activate"
  extra_args: []                 # more sbatch arguments
scheduler:
  cache_size: 2                  # loaded parents kept per group
  stale_after: 900               # seconds without a claim heartbeat before it is stale
```

## Seams for later tasks

- **S6 (selection, export).** `frontier.Selection` takes explicit node ids, so a selection
  expression only has to evaluate to ids.
