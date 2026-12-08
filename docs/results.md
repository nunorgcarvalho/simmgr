# Results, selection, diff-sheet and gc

## Selection
`simmgr select [--where EXPR] [--sheet S] [--studies]` lists nodes (or studies). The same
expressions drive `export-results --where`. Grammar: terms joined by `and`, `or`, `not`, parentheses
(`not` binds tightest, then `and`, then `or`). A term is `field op value`, `op` in `= != < <= > >=`;
quote values with spaces. Values are read as JSON when they parse, else as text; ordering compares
numbers only.

| field | meaning |
|---|---|
| `kind` | node kind |
| `status` | derived node status or group (`failed`, `pending`, `active`, `not_succeeded`, `any`) |
| `sheet` | sheet name or id prefix |
| `set` | collection path, including everything nested below it |
| `axis.<path>` | axis value of a study, e.g. `axis.population.founders.n>=2000` |
| `replicate.<kind>` | replicate index of a kind at a study |
| `params.<path>` | field of the node's complete spec |
| `node` | node id prefix |
| `descendants-of`, `ancestors-of` | transitive closure over the graph (the anchor excluded; id prefix allowed) |

The unit is the pair (study, node), so shared nodes are selected for every study that uses them.
Implementation: `simmgr/selection.py` (`select`, `select_nodes`).

## export-results
`simmgr export-results [--sheet S] [--where EXPR] -o results.jsonl`. A complete node artifact
holding `records.jsonl` (or `records.json`) contributes its records. One row per (study, node,
record), sorted by collection path, study id, node id, record position, with schema
`simmgr.result/1`: `sheet_id, study_id, collection_path, axes, replicates, node_id, node_kind,
node_status, local_names, study_nodes, parents, artifact, record` (the record untouched). Counts
of selected nodes without a complete artifact or without records go to standard error.

Rows whose record carries an N_eff block also have `neff`, the standard N_eff record (next section);
`--neff-only` writes just those rows. The counts on standard error include `neff_rows`.

A selected node that failed (any `failed_*` status) or is blocked contributes one **error row** per
study that uses it, with the same fields and `node_status` set to the node's status; its `record` is
`{"schema": "simmgr.node_error/1", node_id, kind, status, reason, parents_not_succeeded, spec}`
(`reason` is the last real attempt's exit reason; `spec` is the node's complete spec, which tells a
tool's reader what the node was meant to produce). A tool that knows how to read the spec turns an
error row into its own error lines (popstatgensim: one `psgs.measurement_error/1` per request).
`error_rows` is in the counts on standard error.

## N_eff record (`simmgr.neff/1`)
Effective sample sizes are computed by falconer (`falconer.fam_impute.neff`) and written by
popstatgensim into its records; simmgr does no N_eff arithmetic (decision D-0084; field names from
`notes/fam_impute/neff_design.md` section 6; the unit is trio-equivalents). `simmgr/neff.py` finds the
tool's N_eff block in a record (`record.neff`, `record.provenance.neff` or `record.diagnostics.neff`),
re-keys it into one flat record, and `export-results` attaches it as `row["neff"]`. The row's `record`
is untouched; a row with no recognizable block has no `neff` key. A non-finite number becomes `null`;
a block of an unknown shape is skipped. Nothing is recomputed, so the QC flag and the
realized/predicted ratio are the tool's own.

Every record has the same keys. `kind` is `gwas` (the `neff_summary` of one trait of a GWAS) or `rdr`
(`diagnostics["neff"]` of an RDR fit, under the null).

| key | meaning |
|---|---|
| `schema`, `kind`, `record_id` | `simmgr.neff/1`; `gwas` or `rdr`; the id of the record that carried the block |
| `unit` | `trio`: unrelated trios giving the same sampling variance |
| `estimator` | gwas: `pooled_m1`, `sibdiff`, `population`; rdr: the estimator row's method (`he`, `reml`) |
| `design`, `r` | gwas: `trio`, `sib_difference` or `population`; the sibling residual correlation of the values (0). `null` for rdr |
| `N`, `Theta` | probands, and the sum of theta_perp over them |
| `available`, `reason` | false (with the reason) when the tool could not report, e.g. an imputation with no theta_perp |
| `neff_dir`, `neff_ntc`, `neff_pop`, `neff_dir_pred`, `neff_dir_tan` | gwas: the median over sites (the headline) of the realized direct, average NTC and population N_eff, the a-priori direct N_eff, and the direct N_eff in Tan et al.'s unit; `null` where the design has none |
| `harmonic_mean` | the same five columns, harmonic mean over sites |
| `n_sites`, `pred`, `ratio`, `qc_flag` | gwas: sites summarized; the a-priori `delta`, `alpha`, `beta`; realized/predicted direct N_eff; true when the ratio is off 1 by more than 10% |
| `neff_v_o`, `neff_v_p`, `neff_c` | rdr: N_eff of each variance component under the null (`v_p` leads); `null` where not fitted |
| `model`, `ncomp`, `source`, `estimable`, `labels` | rdr: `null`; 2 or 3 matrices; `a priori from theta_perp` or `falconer.rdr.fit`; per-component flags; the matrix label of each |
| `log` | the tool's one-line summary, verbatim |

An estimator quantity gives one row per component (`var[o]`, `var[p]`, ...); each carries the same
block, so group by `node_id` to count a run once.

## diff-sheet
`simmgr diff-sheet --sheet EDITED.yaml [--profile P] [--against SHEET_ID] [--list]` expands the
file (nothing is written) and compares with the latest sheet registered from the same file (or
`--against`). Studies are compared by content (collection path, axes, replicates, spec digest).
Nodes: `added` (new to the registry), `kept`, `shared` (used by other sheets only), `orphaned`
(used by the baseline, no longer needed, and not used by any other current sheet).

## gc
`simmgr gc [--keep-sheet ID ...] [--list] [--delete]`. A dry run unless `--delete`. Sheets
registered from the same source file form a lineage; its newest is current, older ones are
superseded (`--keep-sheet` keeps one current). Live nodes: used by a current sheet, an ancestor of
a live node, or active (running attempt or claim directory). Everything else is an orphan.
`--delete` removes orphan nodes (registry rows, `nodes/<id>/`) and superseded sheets (rows,
`sheets/<id>/`). It deletes only directories named by registry ids directly inside the nodes and
sheets directories, never follows symlinks, and only reports unregistered directories.
