# simmgr back-end inventory (2026-11)

Read-only survey of the simmgr back end at `main` (commit `b22b88e`, package version 0.1.0), written as
input to the architecture design of the spec-sheet rewrite. All `file:line` references are to
`simmgr/` unless they start with `demos/`, `docs/` or `tests/`. The dashboard (`simmgr/dashboard/`,
`dashboard_data.py`) is out of scope; section 8 lists only what the back end exposes to it. No code was
changed and no data files were opened; only code, schemas, configs and docs were read.

## 0. Summary in one page

simmgr is about 3,900 lines of Python with no runtime dependencies declared (`pyproject.toml:11`), though in
fact it needs numpy and scipy (`resources.py:8-10`, `suggest_pilot.py:8`) and PyYAML (`run_local.py:49`).
It contains **two disjoint pipelines that share only helpers**:

1. **The registry pipeline** (the original design, spec in `docs/SimMgr_specification.md`):
   `build-manifest` -> `ingest-manifest` -> SQLite registry -> `plan-jobs` -> `submit-jobs` ->
   `run-group`/`run-one` -> `collect-status`. One flat grid of parameter sets; one run = one subprocess call
   to a user script; **no notion of populations, stages, or reuse**. This is what the dashboard shows.
2. **The two-stage local pipeline** (added in the last four commits, `aae1c6e`..`b22b88e`): `run-local --spec`
   builds populations once, then trait runs over them, then writes a generation manifest for h2est.
   It **never touches the registry, Slurm, attempts or resource modeling**, runs serially in-process
   (`run_local.py:86-115`), and parses a different spec dialect with a different YAML loader
   (`run_local.py:78` PyYAML versus `mini_yaml.load_yaml` everywhere else).

The hierarchy the user values ("hierarchical grouping and chaining of runs") exists in two incompatible
forms: the Slurm packing hierarchy of pipeline 1 (run -> attempt -> group -> array, a resource-packing
concept with no data dependency) and the population -> trait-run hierarchy of pipeline 2 (a data-dependency
concept with no Slurm support). The rewrite's main job is to unify these. Population reuse works only in
pipeline 2, only locally and serially, and its consumer side (what happens after a trait run) is a single
hard-wired JSON file for one downstream tool (h2est).

## 1. Data model

### 1.1 Layers and the files that hold them

| Layer | Where it lives | Identity | Defined at |
|---|---|---|---|
| Project | `project_config.yaml` in the project root | `project_name` (a label only) | `config.py:102-107`, template `config.py:142-160` |
| Global config | `global_config.yaml` (repo root or `~/.simmgr/`) | none | `config.py:78-89` |
| Spec | `simulation_spec.yaml` (registry pipeline) or any `--spec` file (two-stage) | sha256 of file bytes | `build_manifest.py:39`, `run_local.py:78` |
| Manifest | `manifests/manifest_NNN.tsv`, immutable, one per `build-manifest` call | counter in `state/simmgr_state.json` | `build_manifest.py:17-29,36-37,75-77`, `state.py:28-32` |
| Parameter set | `param_sets` table | `param_set_id` = first 16 hex of sha256 of canonical JSON of the full parameter dict | `ids.py:7-12`, `canonicalize.py:7-8` |
| Run (logical, per replicate) | `runs` table | `run_id` = `<param_set_id>_r<k>` | `ids.py:15-16`, `registry_schema.py:40-56` |
| Replicate | an integer column on `runs`; `UNIQUE(param_set_id, replicate)` | part of `run_id` | `registry_schema.py:43,52` |
| Attempt | `attempts` table, one per submission | `attempt_id` = `<run_id>_a<n>` | `ids.py:19-20`, `registry_schema.py:58-87`, created at `submit_jobs.py:125-156` |
| Plan | `plans/plan_NNN/` directory plus `plans` table row | counter in state file | `plan_jobs.py:69-71,101-106`, `registry_schema.py:104-113` |
| Resource model | `resource_models/resource_model_NNN.json` | counter in state file | `resources.py:78-79,116-117` |
| Population (two-stage only) | `populations/<population_id>/` directory | `pop_` + 16-hex hash of population params | `ids.py:44-53`, `population_store.py:36-47` |
| Trait run (two-stage only) | `populations/<pid>/traits/<trait_run_id>/` | `<pid>_t_<hash(trait params)>_r<k>` | `ids.py:56-61`, `run_local.py:181` |
| Generation manifest (two-stage only) | `generation_manifests/generation_<ts>.json` and `generation_latest.json` | timestamp | `generation_manifest.py:143-150` |

### 1.2 Registry schema (SQLite, `registry_schema.py`, schema version 2)

Seven tables: `registry_metadata` (key/value), `manifest_files`, `param_sets`, `runs`, `attempts`,
`manifest_runs` (many-to-many manifest-to-run membership, so overlapping manifests do not duplicate runs),
`plans` (`registry_schema.py:9-113`). Notes:

- `runs.status` is a **derived summary** of the attempts: `refresh_run_summary` takes the last succeeded
  attempt else the last attempt (`registry.py:168-186`). It is recomputed at `collect-status`
  (`collect_status.py:61`) and written directly at submit (`submit_jobs.py:157-160`), so two writers
  maintain it.
- Schema evolution is by hand-written in-place migration of one table on every `connect()`
  (`registry.py:43-61`, rebuild at `64-131`). There is no migration framework and the full `attempts`
  DDL is duplicated in `registry_schema.py:58-87` and `registry.py:74-103`.
- There is **no table, column or foreign key for populations, stages, parent/child runs, estimators or
  derived quantities**. A run is exactly (param set, replicate).
- `attempts` mixes three concerns in one row: scheduling (plan/group/array/slurm ids, allocation),
  telemetry (elapsed, max RSS and its source), and outcome (status, exit code/reason).
- Run status vocabulary is spread over three places with no single definition: the strings written at
  `collect_status.py:73-112`, `slurm.py:59-73`, and the set `NON_COMPLETED_STATUSES` (`query_runs.py:24-37`);
  the dashboard overview hard-codes a subset (`dashboard_data.py:41-72`).

### 1.3 Manifest schema (TSV, `build_manifest.py:17-29`)

Columns: `manifest_id, simulation_set_name, param_set_id, run_id, replicate, params_json, created_at,
spec_path, spec_hash, simmgr_version, notes`. One row per (param set, replicate). `params_json` is the
**fully expanded** canonical parameter dictionary, so the manifest is self-contained and the registry copy
(`param_sets.params_json`, `UNIQUE`) is what runs actually read at execution (`run_one.py:27-34`). This
property (a frozen, fully explicit parameter dictionary per run, content-addressed) is the strongest part
of the data model.

Rows within one manifest are deduplicated by `run_id` (`build_manifest.py:56-59`); across manifests,
ingest uses `INSERT OR IGNORE` and records membership (`ingest_manifest.py:70-115`). The `spec_hash` and
`spec_path` are recorded only on `manifest_files` from the **first row** (`ingest_manifest.py:45-67`),
which is fine today because they are constant per manifest.

### 1.4 How a spec is expanded and where defaults come from

Registry pipeline (`build_manifest.py:32-77`), spec shape in `demos/popstat_demo_project/simulation_spec.yaml`:

- `default_parameters` is a flat dict (`build_manifest.py:42`); the key `replicates` is popped out of it as
  the default replicate count (`:43`). A set may override `replicates` (`:49`).
- Each `simulation_sets[i]` has an optional `name` (auto `set_NNN` if absent, `:45`) and a `grid` mapping
  parameter -> list (scalars are wrapped as one-element lists, `:48`). The cross product is taken with
  `itertools.product` (`:50`); each combination is `dict(defaults)` updated with the combination (`:51-52`).
  There is no nesting, no conditional parameters, no derived parameters, no zipped (non-product) axes, no
  per-set defaults, no type or range validation, and unknown keys are accepted silently.
- `spec.get("resource_model")` is a second, unrelated section read from the same file by
  `resources.py:46-47` and `suggest_pilot.py:30-31` (feature configuration for the regression); the
  spec file is therefore both the parameter spec and the resource-model configuration.
- Parameter-set identity is the hash of the **whole** merged dict, so changing a default value
  re-identifies every run (spec section 5.5 acknowledges this, `docs/SimMgr_specification.md:574`).
  A spec change cannot be expressed as "same runs, new default".

Two-stage dialect (`run_local.py:16-26,127-196`, `demos/twostage_demo/twostage_spec.yaml`):

- `populations: [{name, params}]`: **no grid, no defaults, no replicates** at the population level
  (the demo file itself notes "Phase 1", `demos/twostage_demo/twostage_spec.yaml:7-9`).
- `traits: [{name, over: [pop names], defaults, grid, replicates}]`: grid expansion with defaults
  (`run_local.py:187-196`, a copy of the logic in `build_manifest.py:46-52`), crossed with the listed
  populations and replicates (`:160-183`).
- "Defaults" exist in five unrelated places: Python dicts `DEFAULT_GLOBAL_CONFIG` and
  `DEFAULT_SIMULATION_SPEC` (`config.py:10-75`), `global_config.yaml`, the per-project config (which
  repeats all of them, e.g. `demos/popstat_demo_project/project_config.yaml:3-43`, because
  `init_project` copies them in, `config.py:142-160`), and the simulator script's own `params.get("N", 500)`
  style fallbacks (`demos/twostage_simulator.py:36-39,75-79`). The values that matter for reproducibility
  (what `N` was actually simulated if the spec omitted it) live only in the script. This is the exact
  problem a spec-with-defaults design must close.
- Config merging: `_deep_update` of file over the built-in dict (`config.py:87,134-139`) for the global
  file only; project config is loaded raw with no defaults applied (`config.py:102-107`), so a project
  config missing `paths.populations_dir` is tolerated in one place (`population_store.py:37`) and a hard
  `KeyError` in another (`configured_path`, `config.py:114-115`).

### 1.5 Seeds

`seed = first 8 hex of sha256("<project_seed>:<run_id>")` (`ids.py:23-25`), used at `run_one.py:35`.
Population and trait seeds are the same function over `population_id` and `trait_run_id`
(`ids.py:71-76`). Seeds are therefore content-addressed and deterministic per run, a good property; the
32-bit range is small but adequate. The seed is not stored in the registry (recomputed at run time).
In the two-stage path it is stored in the population meta (`population_store.py:80-85`).

## 2. The hierarchy: grouping and chaining

### 2.1 What "hierarchy" means in registry pipeline: resource packing only

`docs/SimMgr_specification.md:1727-1740` defines run -> attempt -> group -> Slurm job/array task -> Slurm
array. Implementation:

- **Group** = an ordered list of runs executed *sequentially inside one Slurm array task*
  (`run_group.py:42-47`). Groups are formed by bucketing predictions on `(allocated_ram_gb, allocated_cpus)`
  and filling each group until summed predicted time would exceed `max_job_time_minutes`
  (`plan_jobs.py:133-160`). `--one-run-per-group` bypasses packing (`:134-138`). Group time is the rounded
  sum of member predictions (`:165-166`).
- **Array** = groups with identical `(time, ram, cpus)`, split at `max_array_size` (`plan_jobs.py:182-208`);
  one `sbatch --array=1-N --wrap=...` per array (`:211-244`, duplicated at `submit_jobs.py:71-101`).
- Plan state is a directory of TSVs: `selected_runs.tsv`, `resource_predictions.tsv`, `groups.tsv`,
  `arrays.tsv`, `sbatch_commands.sh`, `plan_summary.txt` (`plan_jobs.py:83-100`), later `submission.tsv`
  (`submit_jobs.py:51-52`) and `resource_assessment.tsv` (`collect_status.py:216-235`).
- Groups are **only a packing device**. Members share nothing in memory or on disk: each `run_one` call is a
  fresh subprocess that reads its own params (`run_one.py:56-58`). A group failure leaves later members
  unstarted and later labelled `not_started_due_to_group_failure` by comparing the group log against the
  attempt rows (`collect_status.py:159-179,73-74`). This efficiency (many short runs amortizing queue and
  startup cost; one job time limit shared) is what the user values; it is clean but orthogonal to chaining.
- Group identity is **plan-scoped and positional** (`group_00001` per plan, `plan_jobs.py:164`); it is not
  stable across plans and carries no meaning (a run's group changes every time it is re-planned).

### 2.2 What "hierarchy" means in the two-stage pipeline: population -> trait runs

- Stage 1 builds `populations/<pid>/population.pkl` (+`truth.json`, `population.params.json`,
  `population.meta.json`) once per `population_id` (`run_local.py:86-97,201-220`,
  `population_store.py`). Existence check = pickle present AND meta says `status == "complete"`;
  meta is written last by simmgr, only after the subprocess exits 0 (`population_store.py:49-59,93-123`).
  This completion-marker protocol is sound and should be kept in some form.
- Stage 2 runs once per (trait params x population x replicate) and loads the saved pickle in the
  subprocess (`run_local.py:223-247`; subprocess side `demos/twostage_simulator.py:64-129`). Its output
  directory is nested under the population (`run_local.py:181`).
- Identity encodes the hierarchy in the string: `<pid>_t_<hash>_r<k>` with a regex parser
  (`ids.py:47-68`). The parent is recoverable from the child id by parsing, not by a lookup. Fine for
  two fixed levels; it does not extend to a third level, to multiple parents, or to siblings.
- The hierarchy is **exactly two levels, fixed in code**: `populations` and `traits` are hard-coded keys
  (`run_local.py:129,155`); `over` can only name populations (`:163-166`). There is no way to say "an
  estimator over a trait run over a population", nor "this population derives from that population"
  (the multi-generation or admixture chaining a later simulator may want).
- Failure semantics are weak: a failed population raises `SystemExit` and aborts the whole invocation
  (`run_local.py:216-218`); a failed trait run is recorded and the loop continues (`:112-114`). No
  retry, no resume beyond "population exists, skip"; trait runs are **always rerun** (no existence or
  completion check for trait outputs, `run_local.py:99-115`), so re-invoking with an unchanged spec
  recomputes every trait run and silently overwrites its outputs.
- Concurrency is nil: the loop is serial in one Python process. Two concurrent invocations would race on
  the population directory (the `.tmp-<pid>` atomic writes protect individual files,
  `atomic_io.py:9-14`, `population_store.py:150-155`, but nothing claims a population being built).

### 2.3 What is shared between stages, concretely

| Shared item | Mechanism | Notes |
|---|---|---|
| Population state | pickle file `population.pkl`, loaded by `pickle.load` in each trait subprocess | simmgr's `load_population` also exists (`population_store.py:126-131`) but `run_local` never calls it; only the subprocess unpickles. The pickle is the whole coupling between stages. |
| Population params and truth | `population.params.json`, `truth.json` | `truth.json` is written by the *simulator*, schema owned by the simulator, read by simmgr in generation_manifest |
| Seed independence | population seed vs trait seed (`ids.py:71-76`); the trait subprocess reseeds because "RNG determinism does NOT travel with the pickle" (`demos/twostage_simulator.py:69-71`) | an alpha limitation (pickled `np.random` state); beta design removes pickling entirely |
| Log stream | `logs/populations/<pid>.jsonl`, `logs/trait_runs/<id>.jsonl` (`run_local.py:205,227`) | different directories and different event names (`population_started`, `trait_run_finished`) than the attempt logs |
| Index for downstream | generation manifest (section 2.4) | |

### 2.4 Generation manifest and sample lists (`generation_manifest.py`)

A two-level JSON (`populations[] -> trait_runs[]`) with absolute paths, built after a local run from the
in-memory `summary` plus a scan of the filesystem (`generation_manifest.py:45-61`). Its fields are
dictated by one consumer, h2est (docstring `:1-12`, "field spec is h2est's"). It:

- invents a short alias `sim<A|B><6 hex>` for IID namespacing (`:31-38`, paradigm from `dgp_mode`
  `:27-28,69`);
- writes a headerless `FID<TAB>IID` list `SIM_<pid>.txt` using IIDs `alias_1..alias_N` "matching
  popstatgensim's .psam" (`:123-140`), i.e. **simmgr regenerates sample identifiers by assuming the
  simulator's numbering rule** instead of reading them from the simulator's output;
- probes for files that only exist after popstatgensim's bundle writer: `genotypes/chr*.pgen`,
  `variants.tsv`/`variants.base.tsv`, `ibd_pairs.tsv` (two possible locations) (`:85-103`), `pheno.tsv` or
  `phenotype.tsv`, `truth.json`, `genetic_values.tsv` (`:106-120`);
- reads simulator-written keys from `truth.json`: `dgp_mode`, `generation_analyzed`, `generations`, `N`,
  `M`, `M_causal`, `M_typed` (`:69,79-83`) and `popstatgensim_commit` from meta (`:78`), which simmgr never
  writes (grep: only read);
- is written to a hard-coded `generation_manifests/` that is **not** in the `paths` config
  (`generation_manifest.py:144`), unlike every other directory (`config.py:42-52`), and is not created by
  `init` (`init_project.py:21-33`; `populations_dir` is also missing from that list).

It is a manifest of *outputs for one consumer*, not a general index; and it is not in the registry.

## 3. Execution

### 3.1 Registry pipeline, end to end

1. `init` (`init_project.py:12-41`): makes dirs, writes project config and a default spec, creates the
   registry, an empty pilot file.
2. `build-manifest` (`build_manifest.py:32`): spec -> manifest TSV (section 1.4).
3. `ingest-manifest` (`ingest_manifest.py:30`): TSV -> registry, in one `BEGIN IMMEDIATE` transaction
   (`registry.py:134-143`). New runs start `pending`.
4. `suggest-pilot` (`suggest_pilot.py:20`): maximin sample over standardized features, picking the lowest
   unfinished replicate per param set (`:42-70,73-104`); writes `pilot_sets/pilot_NNN.tsv`, refusing to
   overwrite a non-empty one (`:112-129`).
5. `learn-resources` (`resources.py:44-118`): ridge regression of log runtime on (log) parameters, plus a
   censored log-linear memory model (`:278-315`) using exact (Slurm MaxRSS), upper (success) and lower (OOM)
   bounds. Feature set is configured in the spec (`resources.py:186-212`).
6. `plan-jobs` (`plan_jobs.py:52`): select runs by status, a restricted `where` expression, and/or a pilot
   file (`:110-117`, `query_runs.py:23,91-126`: `field op value` only, with `params.<key>` lookups),
   predict resources (`resources.py:121-183`), bucket (`plan_jobs.py:133-208`), write plan files and a
   `plans` row. Retry policies `oom`/`timeout` multiply the previous allocation (`resources.py:149-154`).
7. `submit-jobs` (`submit_jobs.py:28`): one `sbatch` per array, then **only after sbatch succeeds** create
   attempt rows `submitted` and set runs `submitted` (`:44-48,104-175`). Attempts exist only for
   submitted work, so a run's attempt history is a trustworthy submission record. If sbatch fails midway
   (`:45-46`), earlier arrays are submitted with rows created but `submission.tsv` is not written and the
   plan remains `created`: a partial-submission state with no recovery command.
8. On the compute node: `run-group` (`run_group.py:13-49`) -> `run_one` per attempt (`run_one.py:17-70`)
   -> the project simulator via `subprocess.run` (`:58`). Each attempt appends JSONL events to
   `logs/attempts/<attempt_id>.jsonl` (`attempt_metadata`, `attempt_finished`).
   Workers **read** the registry but never write it (design principle 2.7, spec `:148-160`); this is a
   good, SQLite-on-shared-filesystem-safe rule.
9. `collect-status` (`collect_status.py:14-65`): reads attempt logs, group logs, `sacct`, and Slurm stderr
   text to classify each attempt (`:68-112`), then updates attempts and run summaries in one transaction
   and writes `resource_assessment.tsv`.
10. `export-registry` (`export_registry.py:13-27`): dumps tables to TSV.

Local runs of the registry pipeline (no Slurm) are only the `run-group`/`run-one` commands invoked by hand;
there is no `run-plan-locally` command (the test at `tests/test_workflow.py:28-88` does it by
monkeypatching).

### 3.2 Logging events

Everything is JSONL via `append_jsonl`, which prepends `timestamp` (`logging_utils.py:10-15`). Files:
`logs/attempts/`, `logs/groups/`, `logs/slurm/` (sbatch stdout/stderr), `logs/populations/`,
`logs/trait_runs/`, `logs/dashboard_commands/`. Event names in use: `attempt_metadata`, `attempt_finished`,
`group_started/group_run_started/group_run_finished/group_finished` (`run_group.py:32-48`), `population_*`,
`trait_run_*` (`run_local.py:206-245`), `dashboard_command`. The simulator is expected to emit
`simulator_finished` with `status` (`collect_status.py:88,99-107`; spec section 8.4). **Contract drift**:
`demos/twostage_simulator.py:153-155` emits `simulator_done` instead, which the registry classifier would not
recognize (harmless today only because that script never goes through the registry). Mid-run resource
usage is read from events with `resource_usage_source == "slurm"` (`collect_status.py:83-86`), a field no
simmgr component writes (leftover from an earlier design).

### 3.3 Retries and status

Retry is manual: re-plan runs matching `--status not_succeeded` (`query_runs.py:72-77`), optionally with
`--retry-policy oom|timeout` which scales the previous allocation (`resources.py:149-154`). A new attempt gets
`attempt = MAX+1` (`submit_jobs.py:125-127`). Status derivation order in `_classify` (`collect_status.py:68-112`)
is a long, branchy function whose precedence is: missing log -> sacct/stderr; terminal event with
Slurm-failure override only if the terminal event is not a success; simulator terminal event; else sacct or
`failed_unknown`. It is tested (`tests/test_workflow.py:230-340`) but is the most tangled function in the
repo. `max_rss` is trustworthy only for single-run groups (`:101-103,140-147`) because `sacct` MaxRSS is
per job step, not per run in a group; the code handles this honestly (`max_rss_source`).

### 3.4 Local execution

Only the two-stage `run-local` (section 2.2), serial, subprocess per stage, no attempt records. For the
registry pipeline there is none except calling `run-one` directly.

## 4. How simmgr calls popstatgensim today

**simmgr itself never imports popstatgensim.** The coupling is entirely in (a) the user-supplied simulator
script that simmgr launches as a subprocess, and (b) simmgr's assumptions about that script's outputs.

### 4.1 The subprocess contract

`config["simulator"]` has `script` and `python_executable` (`run_one.py:86-87`, `run_local.py:250-253`),
absolute paths hard-coded in project configs (e.g. `demos/popstat_demo_project/project_config.yaml:14-15`,
including a venv path, `.venv_py13` under the nuno tree).

- Registry-pipeline contract (`run_one.py:77-109`, spec section 8): `python script --params-json <json>
  --seed <int> --log-path <jsonl>`, plus optional flags toggled in config (`run-id`, `param-set-id`,
  `replicate`, `attempt-id`, `attempt`, `output-dir`). Parameters travel as one JSON command-line
  argument, so very large parameter dictionaries would hit the argument-length limit. The script owns
  the outputs (`--output-dir` is `outputs/<run_id>/<attempt_id>/`, `run_one.py:37`).
- Two-stage contract (`run_local.py:28-40`): the same script is called with `--stage population|trait` and
  a stage-specific set of flags, so a simulator must implement both interfaces (the demo does,
  `demos/twostage_simulator.py:132-145`).
- The only machine-readable result channel is the exit code plus JSONL events; there is no result schema,
  so downstream code finds results by convention (file names).

### 4.2 Alpha-API usage (in the demo scripts; simmgr proper has none)

`demos/twostage_simulator.py`: `psgs.Population(n, m, params={"keep_past_generations": k}, seed=...)`
(`:42`), `.simulate_generations(g)` (`:43`), `pop.p`, `pop.M`, `pop.G`, `pop.get_Gpar()` (`:55,77,90`),
`psgs.traits.generate_genetic_effects(...)` (`:82-91`), `pop.add_trait(name=, effects=, var_Eps=)`
(`:92-96`), `pop.traits[name]` with `.y`, `.y_`, `.effects["A"].j_causal`, `.effects_standardized`,
`.get_h2(method="additive_variance")` (`:97-126`), plus `np.random.seed` to reseed (`:71`) and
`pickle.dump/load` of a `Population` (`:47-48,72-73`).
`demos/popstat_demo_simulator.py`: one-stage population + trait in one process (`:43-56`).

### 4.3 Assumptions about the simulator embedded in simmgr proper

| Assumption | Where |
|---|---|
| A population is one pickle file named `population.pkl` | `population_store.py:30,45-46,75`, `generation_manifest.py:85` |
| Pickles are portable between processes/versions of the simulator | whole of `population_store.py`, `run_local.py:223-247` |
| Simulator writes `truth.json` with keys `N, M, M_causal, M_typed, dgp_mode, generation_analyzed/generations` | `generation_manifest.py:67-83` |
| Simulator writes meta field `popstatgensim_commit` (never written by simmgr) | `generation_manifest.py:78` |
| `dgp_mode` in {`stylized`, `real_founder`} maps to paradigms B/A | `generation_manifest.py:27-28`, `run_local.py:219` |
| Sample IDs are `<alias>_1..<alias>_N`, FID = alias, matching the simulator's `.psam` | `generation_manifest.py:31-38,123-140` |
| Bundle layout: `genotypes/chr<k>.pgen`, `variants.tsv` or `variants.base.tsv`, `ibd_pairs.tsv` at root or in `ibd/` | `generation_manifest.py:85-103` |
| Trait output files `pheno.tsv` or `phenotype.tsv`, `truth.json`, `genetic_values.tsv` in the trait-run directory | `generation_manifest.py:106-120` |
| One trait per trait run; trait params include names like `h2`, `m_causal`, `r`, `var_A_par_frac` (that is in the demo only, simmgr does not look at them) | `demos/twostage_simulator.py:75-79` |
| One analyzed generation per population | `generation_manifest.py:79` |
| Parameter names `N`, `num_variants` are numeric resource predictors | `demos/popstat_demo_project/simulation_spec.yaml:14-21` (config, not code) |
| Exit code 0 means success, and for the registry pipeline a terminal `simulator_finished` event | `run_one.py:60`, `collect_status.py:88,99` |

### 4.4 Which of these the beta rewrite invalidates

From `popstatgensim-beta/docs/architecture/beta_design.md`: pickling is dropped (`save`/`load` writes a
directory with `manifest.json` and `.npz` files, `:630-631,705-712`); `keep_past_generations` is gone
(`:966-1010`); `export_bundle` defines the file layout (`genotypes` per chromosome, `samples.tsv`,
`phenotype.tsv`, `components.tsv`, `variants.tsv`, `ibd_pairs.tsv`, `truth.json`, `bundle.json`, `:719-723`);
IDs are `<prefix><global index>` with FID by sibship (`:713`), not `alias_i`; analyses are cohorts and
estimators on a loaded population (`:725-966`). So the entire "population = one pickle" convention and
the simmgr-side regeneration of sample lists and hash-derived aliases are obsolete, and the new
`bundle.json`/`manifest.json` should replace the path-probing in `generation_manifest.py`. The simulator's
streams being a pure function of (seed, name, key) removes the "reseed after load" workaround.

## 5. Population reuse: what exists, and where it is ad hoc

### 5.1 What exists

1. **Content-addressed identity** that makes "same population" decidable without a registry:
   `population_id = pop_ + hash(population params)`; trait-level changes cannot change it
   (`ids.py:28-53`, tested in `tests/test_ids.py:30-61`).
2. **A durable artifact store with an atomic completion marker** (`population_store.py:49-59,93-123`,
   tests `tests/test_population_store.py`).
3. **A skip rule**: a complete population is reused unless `--force` (`run_local.py:87`), asserted by
   `tests/test_run_local.py:99-120`.
4. **Fan-out inside one process**: one population, many trait runs (`run_local.py:160-183`).
5. **A fan-in index** (generation manifest) that tells a downstream tool which trait runs belong to which
   population (`generation_manifest.py:45-94`).

### 5.2 What is missing or ad hoc (the "hodge-podge")

- **Sharing is not available to the Slurm path at all.** The registry pipeline has no population concept;
  every run regenerates its own population inside the one subprocess call (`demos/popstat_demo_simulator.py:43-44`).
  The only way to share today is `run-local`, serially, on whatever node the user is on.
- **One level of consumers, hard-wired to "trait draw".** What gets fanned out is called a trait run
  (`run_local.py:146-184`); there is no first-class "estimator run" or "derived-quantity run" over a trait
  run or population. Fanning an estimator out means writing another stage into the simulator script with a
  new `--stage` value, a new hand-rolled loop, and a new directory convention. In the h2est workflow the
  estimator side lives in a different project that consumes the generation manifest after the fact, with no
  simmgr tracking of its jobs, status, retries or resources.
- **No Slurm, attempts, retries or resource modeling for stage 1 or stage 2** (all of section 3.1 steps 6-9
  is registry-only). A one-hour population build and a one-second trait draw cost the same to the scheduler
  planner because nothing plans them.
- **No dependency tracking.** "Trait run needs population X complete" is enforced by loop order in one
  process (`run_local.py:86-115`). Under Slurm this would need either `--dependency=afterok`, an array of
  trait runs launched after the population finishes, or polling `population_exists`; none is implemented.
- **No claim or lock on a population being built.** Two jobs that both find it missing would both build and
  race to write the same directory (see 2.2).
- **No registry representation.** Populations and trait runs are invisible to `collect-status`,
  `export-registry`, `query`, the dashboard (section 8), and `learn-resources`. Their status exists only
  as files plus the transient `summary` dict returned from `run_local` (`:84,122`).
- **Reuse is not recorded as a relationship**: which trait runs consumed which population is encoded in
  an ID prefix string and in the nested output path (`ids.py:39-42`, `run_local.py:181`), and in the
  generation manifest JSON, not in a queryable table; a trait run cannot name two populations.
- **The reuse unit is the pickle**: reuse requires the consumer to deserialize the whole population in
  each job (`demos/twostage_simulator.py:72-73`), with the memory and time cost per consumer, and the
  pickle ties consumers to the exact simulator code version (the meta field that would record the commit
  is never written).
- **Garbage collection, invalidation and provenance** are absent: no record of which popstatgensim version
  built a population, no staleness check against the spec, no cleanup.
- **Naming of the sample is simmgr's problem** (`SIM_<pid>.txt`), i.e. the shared "sample" object the user
  wants to feed to many estimators is currently a text file synthesized by simmgr, not a simulator-owned
  artifact.

## 6. Environment and configuration coupling

- Absolute paths are baked into committed project configs (`project_root`, `script`, `python_executable`;
  `demos/*/project_config.yaml`), and `global_config.yaml:1` points `default_project_config` at
  `demos/demo2/project_config.yaml`, which does not exist in the repo (only `popstat_demo_project` and
  `twostage_demo` do).
- Slurm submission builds a shell string `PYTHONPATH=<repo>:$PYTHONPATH <python> -m simmgr.cli ...`
  (`runner.py:7-11`) so compute nodes re-import simmgr from the checkout and re-read the project config;
  the python used is the simulator's interpreter (`runner.py:8`), so simmgr's dependencies (numpy, scipy)
  must be present in that environment.
- `account` is added to `sbatch` but there is no setting for `--qos`, constraints, modules, environment
  activation, or per-job-type resources (cpus come from one `slurm.cpus_per_task`, `resources.py:177`).
- No logging of simmgr's own git commit (only `__version__` = "0.1.0", `registry.py:33`, manifest column).

## 7. Tests (what pins current behavior)

`tests/test_workflow.py` (12 tests) covers manifest/ingest/plan/submit-ish/collect for the registry
pipeline including the group-failure and OOM/stderr paths; `test_ids.py`, `test_population_store.py`,
`test_run_local.py` pin the two-stage identity, store and reuse semantics (with a fake simulator, not
popstatgensim, `tests/test_run_local.py:12-45`); `test_dashboard_*` test the API; `test_mini_yaml.py` one
case. No test touches Slurm (tests monkeypatch `subprocess`). The two-stage tests are a good executable
specification of the reuse semantics worth carrying into the rewrite.

## 8. What the back end exposes to the dashboard (note only)

`dashboard_data.py` is the facade; it calls back-end modules in-process and re-implements some
aggregation (`overview`, `run_rows`, `plan_rows`, `resource_model_rows`, `dashboard_data.py:29-296`).
It reads the SQLite tables directly (`registry_table`, `:33`), plan directories and TSVs, logs
(`list_log_files`, `:226`), and runs back-end commands in-process capturing stdout/stderr
(`run_dashboard_command`, `:304-331`, duplicated in `dashboard/backend/command_runner.py:23-57`). It exposes
no populations, trait runs, stages or generation manifests. The registry schema, the plan-directory TSV
layout and the log file layout are therefore a de-facto public API that the dashboard depends on.

## 9. Clean and worth keeping

1. **Content-addressed, fully explicit parameter sets**: canonical JSON -> hash -> `param_set_id`, with the
   full merged dictionary stored (`canonicalize.py`, `ids.py`, `build_manifest.py:51-54`). Immutable,
   self-contained manifests with overlap membership (`ingest_manifest.py:98-115`).
2. **Logical run versus attempt separation**, with attempts created only on successful submission
   (`submit_jobs.py:44-48,125-156`) and run status derived from attempts (`registry.py:168-186`).
3. **Workers read, controller writes** the registry; no SQLite writes from compute nodes
   (spec `:148-160`; `run_one.py`/`run_group.py` only SELECT, though `connect()` itself may run the schema migration, `registry.py:20`).
4. **Plan as an inspectable directory of TSVs** between selection and submission (`plan_jobs.py:83-100`,
   `submit_jobs.py:28-53`): a natural audit and dry-run point (`--dry-run`, `:41-43`).
5. **Group-and-array packing** of heterogeneous short runs into a few Slurm allocations by a resource
   ladder, with honest handling of what is unknowable (per-run RSS in a multi-run group,
   `not_started_due_to_group_failure`, `collect_status.py:101-103,159-179`). This is the computational-
   efficiency feature the user values; the algorithm (`plan_jobs.py:133-208`) is short and separable.
6. **Resource modeling**: pilot sampling plus log-linear runtime and censored memory regression, with
   retry multipliers and caps recorded as `resource_limit_status` (`resources.py`, `suggest_pilot.py`).
   Independent of the simulator; reusable as is, provided "run kind" becomes a feature.
7. **Population-store completion-marker protocol and atomic writes** (`atomic_io.py`,
   `population_store.py:49-59,93-123`).
8. **Identity split with seed independence** between population and trait stages (`ids.py:28-76`) and
   the tests that pin it; the idea (changing a downstream parameter cannot re-identify the upstream
   artifact) is exactly what the multi-estimator design needs, generalized.
9. **Append-only JSONL event logs** and timestamping helper (`logging_utils.py`), and the status
   vocabulary for failures (OOM/timeout/node/simulator/unknown) with `sacct` and stderr fallbacks
   (`slurm.py`).
10. **Small modules, one responsibility each**; most files under 250 lines; stdlib-only helper layer
    (`tsv.py`, `atomic_io.py`, `time_utils.py`).

## 10. Tangled, or to be replaced

1. **Two pipelines, one concept missing.** `run_local.py` duplicates grid expansion
   (`:187-196` vs `build_manifest.py:46-52`), identity (`ids.py` two schemes), logging, seeds, and
   execution, and shares nothing with the registry. The two-stage design bypassed the registry because the
   registry's schema had no place for a parent/child relation; fixing the schema is the real fix.
2. **Flat, single-level run model.** (param set, replicate) cannot represent stage, parent, kind, or a
   many-to-one consumer relation (section 1.2).
3. **Spec dialects and defaults scattered** over five places (section 1.4), two YAML loaders, no
   validation, replicate counts popped out of the parameter dict (`build_manifest.py:43`), and
   `resource_model` configuration living in the parameter spec.
4. **Whole-dict hashing means any default change re-identifies all runs**, with no concept of a
   spec version or of an explicitly stated default (section 1.4).
5. **Simulator coupling by convention, not contract**: script path in config, CLI flags toggled by
   booleans (`config.py:11-22`, `run_one.py:106-109`), parameters as one JSON argv, results found by file
   name, `simulator_finished` vs `simulator_done` drift (section 3.2). The registry pipeline's contract is
   documented (spec section 8); the two-stage one exists only in the `run_local.py` docstring.
6. **Pickle-based population sharing and simmgr-synthesized sample IDs/aliases** (sections 2.4, 4.3, 5.2);
   obsolete under the beta simulator.
7. **`generation_manifest.py`**: consumer-specific schema built by probing paths, hard-coded output dir
   outside the config, reads fields nobody writes.
8. **Slurm submission code duplicated** between `plan_jobs._sbatch_commands` (`:211-244`) and
   `submit_jobs._build_sbatch_command` (`:71-101`), including `_slurm_time` (`plan_jobs.py:247-249`,
   `submit_jobs.py:185-187`); the plan's `sbatch_commands.sh` is informational and can drift from what
   `submit-jobs` really runs. No dependency (`--dependency`) or job-type notion in either.
9. **`collect_status._classify`** (`:68-112`): five-way precedence logic mixing three evidence sources and
   a per-group-size special case. Works and is tested, but is the hardest function to extend.
10. **Registry maintenance**: hand-rolled single-table migration with duplicated DDL
    (`registry.py:43-131`), multiple writers of `runs.status` (`submit_jobs.py:157-160`,
    `registry.py:168-186`), `plans.status` only ever set to `created`/`submitted`, never completed.
11. **Dependency declaration**: `dependencies = []` while code imports numpy, scipy, yaml; `mini_yaml`
    claims dependency-freedom (`mini_yaml.py:15-19`) but `run_local.py` and `resources.py` do not honor it.
12. **Hierarchical position encoded in IDs and paths** (regex parse at `ids.py:47-68`; nested directory at
    `run_local.py:181`), which does not generalize past two levels.
13. **Selection language**: `query_runs._matches` supports one comparison on a row or `params.<key>`
    (`query_runs.py:23,91-126`); no hierarchy-aware selection ("all trait runs of this population", "all
    estimators over these samples"), no `and`/`or`, no `in`.
14. **Hard-coded absolute paths and stale default** in committed configs (section 6).

## 11. Mapping the user's goals to current state (for the design)

| Goal | Today | Gap |
|---|---|---|
| Spec sheets with defaults that expand to a complete spec | defaults dict + grid, partly (`build_manifest.py:42-52`) | defaults not versioned or recorded as a complete spec; no schema; two dialects; simulator-side fallbacks |
| Keep and extend hierarchical grouping/chaining | Slurm packing hierarchy (registry) and a 2-level data hierarchy (local) | unify; make levels data (n-level, DAG) rather than hard-coded keys; keep content-addressed ids |
| Share one population/sample across many estimators/derived quantities as parallel Slurm jobs | locally one population -> many trait runs serially | no Slurm, dependencies, registry rows, claim/lock, estimator kind, resource model per kind |
| Tailored to popstatgensim but API any simulator could implement | subprocess + flags + file-name conventions | define a stage contract (inputs, outputs, status, provenance) that replaces pickle, `truth.json` key probing and `.psam` ID guessing; beta `bundle.json`/`manifest.json` are the natural carriers |
| Back end only (dashboard later) | dashboard reads registry/plan/log layout directly | keep registry tables and plan files as the stable surface, or version them |

## 12. Open questions for the architecture design

1. Is a run node (with a `kind`, `parent_run_ids`, `spec`) the unit, with the registry as a table of nodes
   plus edges, or do populations/samples stay a separate artifact store with its own status?
2. What does "ready" mean for a shared artifact under Slurm (marker file, registry state, `afterok`
   dependency), and who builds it exactly once when many jobs want it?
3. How are defaults versioned: hashed into identity (current behavior) or stored beside identity so a
   changed default can be seen without re-identifying runs?
4. Does the Slurm packing layer (groups/arrays) operate on a DAG level (all ready nodes of one kind), and
   how does it combine with chaining (a group whose members share an in-memory population)?
5. Retain SQLite plus TSVs as the store, or key the layout to the beta `bundle.json`/`manifest.json`?
