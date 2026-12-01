# Sheets

A sheet says, compactly, which studies to run. `simmgr expand-sheet --sheet S.yaml [--profile P]
[--dry-run] [--list]` expands it through the tool's `complete` and `plan` and registers the
studies and the shared nodes. The semantics are documented in the docstring of `simmgr/sheet.py`;
paths (`a.b[1].c[name=A]`) in `simmgr/paths.py`.

```yaml
schema: simmgr.sheet/1
tool: package.module:tool
base: {population: {n: 50}, cohorts: [{name: a}]}      # a partial study
profiles: {toy: {population.n: 5}}                      # chosen with --profile
sets:
  - name: n_axis
    axes: [{product: {population.n: [100, 200]}}]
    replicates: {population: 2}                         # per node kind
    sets:
      - name: big_cohort                                # inherits the axis, refines replicates
        override: {cohorts[name=a].size: 50}
        replicates: {cohort: 2}
```

Rules in short: a nested set inherits the partial study and axes of its parent and refines its
replicate counts kind by kind; a set with child sets yields studies of its own only if it declares
`override`, `axes` or `replicates` (or `own: true`); every path set must exist in the tool's
completion of the study (a typo is an error; the completion is used only for this check, overrides
are applied to the base as written and the result is completed once, so derived values follow); a replicate index goes to the kind's
`replicate_path`; `project_seed` is written at `project_seed_path`. In YAML, quote a path key that
starts with `[` or sits inside a `{...}` flow mapping.

Ids: the sheet id is the first 16 hex digits of the digest of the sheet as written; a study id
is the digest of the sheet id, profile, collection path, axis values, replicate indices and the
complete spec digest. Files: `sheets/<sheet_id>/{sheet.json, specs/, expansions/<id>.jsonl}`.
