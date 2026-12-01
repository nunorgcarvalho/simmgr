# The simmgr dashboard: design

Status: design only, nothing here is implemented. Written 2026-12-01 against simmgr `v2` at
394aaff, popstatgensim (psgs) `integration` at 78b9363, and the full-size pilot project at
`/n/scratch/users/n/nur479/psgw_pilot/project` (8 sheets, 126 studies, 264 nodes, 9 plans, 265
attempts), which was only read.

This document is in the simmgr repository because it describes simmgr code and three small
simmgr file formats; it should travel with them. It replaces the three older dashboard documents
(`SimMgr_dashboard_pseudospec.md`, `SimMgr_dashboard_react_fastapi_spec.md`,
`dashboard_user_guide.md`), which describe a dashboard for the registry before schema 3.

Words used throughout:

- **project**: one simmgr project root (a registry, node directories, plans, logs).
- **node**: one unit of work with a content-derived id (a population, a set of traits, a
  measurement, ...). **Study**: one requested simulation, made of a few nodes; nodes are shared
  between studies. **Sheet**: the file that asked for a set of studies. **Attempt**: one try at
  building a node. **Plan**: one round of submission, packed into **arrays** (Slurm job arrays) of
  **groups** (one array task each, running a few nodes in sequence), in **waves** (wave 1 waits
  for wave 0).
- **collect**: the simmgr command that updates the registry from Slurm and the logs. Only it
  changes what the registry says about attempts.
- **lens**: one way of grouping the same nodes into a hierarchy.
- **label**: a name and value attached to a study from outside simmgr (for example
  `scenario: am_from_rm`), so that studies can be grouped by what they are for.

---

## 0. The design in one page

**What it is.** One web page, served from the cluster and viewed through VS Code's port
forwarding, that shows every simmgr project the user has, and lets them descend from "all
projects" to a single log line without losing their place.

**The central idea.** A simmgr project has several hierarchies over the same nodes: what was
asked for (sheet, set, study, node), how it was submitted (plan, wave, array, group, attempt),
and what it is for (scenario, sweep, replicate, which only the tool that wrote the sheet knows).
The old dashboard had one page per registry table. The new one has one **tree** whose levels the
user chooses from a list of dimensions, with the same status bar at every level. "By design",
"By submission" and "By purpose" are three presets of that one tree; any other order of levels
is one click away. That is where both the "hierarchical levels of detail" and the "more
flexibility" of the request come from.

**The levels.**

```
all projects ─ project ─ groups, as deep as the chosen levels ─ study ─ node ─ attempt ─ log
     L0          L1                    L2                         L3     L4      L5      L6
```

Each level is one line per child with a status bar, counts, time and memory, and the count of
problems below it. A node opens in a side panel with its place in the graph, its attempts, a
timeline of its events, and its logs.

**Live, without writing.** The dashboard never writes to a project in its first version. The
registry is only as fresh as the last `collect`, so the dashboard overlays what Slurm, the group
logs and the completion markers already show (using collect's own rules in a dry run) and marks
those states as "not yet collected". It asks Slurm at most once every 30 seconds, whatever the
number of open tabs.

**Read-only first.** Every action the old dashboard had as a button (collect, plan, submit) is
shown in version 1 as the exact command to copy. Running commands from the page is version 2,
behind a launch flag, with a check of every job against the user's ceiling (9 hours, 128 GB).

**Integration.** The filter box takes the same expressions as `simmgr select --where`. Tools
describe purpose and results through two small files that simmgr defines and does not interpret:
labels (psgs writes scenario, sweep and replicate from its requirements) and panels (psgs writes
a verification summary with links into the verification report and the web reader). The progress
site's Runs view is fed by the dashboard's snapshot and links into the dashboard for detail.

**Architecture.** A new package `simmgr/dash/`: a data layer of pure functions over one project,
a thin FastAPI server (already a dependency), and an interface of plain scripts with Preact
vendored, so a fresh checkout runs with Python alone and nothing generated is committed. The
same interface also runs from a static export. The old `simmgr/dashboard/` is deleted when the
new one is accepted.

**Order of work** (section 10). Seven tasks to a working dashboard on the pilot, four of which
start at once. Then the user's critique, command execution, and the progress site's adoption.

**Decisions I need from the user** are in section 11 (seven, each with a default).

---

## 1. Purpose and principles

### 1.1 The questions the dashboard answers

In the order the user is likely to ask them:

1. Is everything all right? (per project: one bar, and a count of problems)
2. What is running, what is waiting, and why is it waiting?
3. What failed, why, and what do I type to fix it?
4. How far is this particular scenario, sweep or replicate?
5. Were the allocations right? What should the next run ask for?
6. What happened to this node: when, on which job, with how much memory, and what did it print?
7. Are the results in, and what do they say? (answered by the tool, through a panel)

### 1.2 Principles

1. **One vocabulary, one picture.** The same six status groups, colors and bar appear at every
   level, from the list of projects to a single group of a plan.
2. **Hierarchy is chosen, not fixed.** Levels are dimensions the user orders (section 2.3).
3. **Never lose the place.** Detail opens beside the tree, not instead of it. The whole view is
   in the address, so any view can be linked, bookmarked, or opened from the reader or the
   progress site.
4. **Say how fresh.** Every number is either from the registry (as of the last collect) or live
   (as of a stated time), and the page says which.
5. **Read-only until asked.** Version 1 changes nothing. Later, anything that changes state names
   the command it runs, and anything that submits is checked against a ceiling and confirmed.
6. **simmgr stays generic.** The dashboard knows nothing about popstatgensim. Tools speak to it
   through labels and panels.
7. **Everything shown can be reproduced on the command line.** Filters are `--where`
   expressions; suggested fixes are commands; ids copy with one click.
8. **Be a good cluster citizen.** Slurm is asked on a timer, never per page view, and only with
   query commands.

### 1.3 Kept, dropped and new, against the current dashboard

| current dashboard | in the new one |
|---|---|
| Overview: counts, latest plan and model, recent failures | Kept, as the project page (3.2), per project and across projects |
| Runs browser with filters and detail | Becomes the tree and the node panel; "run" is now "node" and "study" |
| Attempts browser | Inside the node panel, and as a table when the unit is attempts |
| Plans: predictions, groups, arrays, submissions | Kept and extended with waves, dependencies and Slurm state (4.3) |
| Resources: models, diagnostics, prediction plots | Kept, organized by node kind, with the assessment verdicts (4.5) |
| Logs with safe file access | Kept, reached from the node and the array, not as a page of its own |
| Commands, safely, with a command log | Version 1: copyable commands. Version 2: execution in tiers (section 6) |
| Query builder | The filter box, with the CLI's grammar |
| Copyable ids | Kept everywhere |
| Manifests pages; build-manifest and ingest commands | Dropped: manifests were replaced by sheets and studies |
| Results placeholder | Replaced by tool panels (8.4) |
| Docs page | Dropped: a link to the documentation |
| React, TypeScript, Vite, a committed `dist/` | Dropped: no build step (7.3) |
| One project per server | Many projects |
| nothing | New: lenses and chosen levels; study and graph views; waves and chaining; live overlay; queue with pending reasons and fairshare; problems with suggested commands; per-node memory and its source; tool versions; error rows; labels and panels; static export; access token |

---

## 2. Concepts

### 2.1 The unit

As in `simmgr select`, the unit is the pair (study, node): a node shared by five studies counts
under each of them. A group's numbers count distinct nodes inside the group, so a parent's count
can be smaller than the sum of its children; the tree shows a "shared" mark where that happens.
The "By submission" lens uses attempts as the unit instead, since packing is a property of
attempts.

### 2.2 Status groups

simmgr's statuses (`simmgr/status.py`) are shown in six groups. The exact status is always
available one level down.

| group | simmgr statuses | meaning |
|---|---|---|
| done | `succeeded` | the artifact is complete |
| running | `running` | an attempt is running |
| queued | `submitted` | submitted to Slurm, not started |
| pending | `ready`, `waiting` | not submitted; `waiting` has a parent that is not done |
| blocked | `blocked` | a parent failed or is blocked |
| failed | every `failed_*`, `not_started_due_to_group_failure`, `submission_failed` | the latest real attempt failed |

The **status bar** is a stacked bar of these six, in this order, with counts on hover. For up to
about sixty children the same information is drawn as a row of small squares, one per child, as
the progress site's Runs view does for array tasks.

### 2.3 Dimensions

A dimension is anything a (study, node) pair or an attempt has a value for. A hierarchy is an
ordered list of dimensions.

| dimension | values come from |
|---|---|
| `sheet` | the sheet's name |
| `set`, `set.1`, `set.2`, ... | the study's collection path, whole or by segment |
| `study` | the study id |
| `axis.<path>` | the study's axis values |
| `replicate.<kind>` | the study's replicate indices |
| `label.<name>` | the labels files (8.3) |
| `kind`, `tool`, `tool_version` | the node and its completion marker |
| `status`, `status.exact` | the group and the exact status |
| `plan`, `wave`, `array`, `group` | the attempt (the node's latest attempt when the unit is nodes) |
| `verdict` | the resource assessment (`ok`, `over_allocated`, `ram_tight`, ...) |

Presets, which a project card (8.2) can extend and reorder:

- **By design**: `sheet › set › study › kind`
- **By submission**: `plan › wave › array › group` (unit: attempts)
- **By kind**: `kind › status.exact`
- **By purpose**: whatever the project card declares, for example
  `label.scenario › label.sweep › replicate.population › kind`

On the pilot, "By design" alone is unhelpful: its sheets were generated from psgs's requirements
and name each study by a digest. That is the case labels exist for.

### 2.4 The live overlay

The registry changes only when `collect` runs. Between collects the dashboard shows what collect
would conclude, without writing it. simmgr core gains a dry run of collect that returns the
updates it would make (task D1); the dashboard applies them to its in-memory copy and marks each
affected node with a small "live" dot. Examples: an attempt the registry calls `submitted` whose
group log has a start line is shown running; one whose completion marker exists is shown done;
one whose Slurm job has ended with nothing else known is shown as "ended, awaiting collect".

Using collect's own code for this, and not a second implementation of its rules, is the point:
the dashboard and the registry cannot come to disagree about what the evidence means.

The top bar always shows two ages: "registry: collected 12 min ago" and "live: 20 s ago". When
the overlay holds anything, the first turns amber, gives the count ("47 not collected") and
opens the collect command. Being behind is a matter of freshness, not a problem: it is not
counted or listed among the problems.

---

## 3. The levels of detail

### 3.1 L0: all projects

One row per project: title, where it lives, the status bar over all its nodes, studies and nodes
counted, jobs running and pending now, problems, CPU hours used, last activity, linked thesisMgr
tasks. Above the rows, one line for the queue as a whole: my running and pending jobs across
everything, and my fairshare.

Projects are listed in a file (8.1). A project whose registry is older than schema 3 is listed
as "old format, not readable" and nothing more.

### 3.2 L1: a project

```
┌──────────────────────────────────────────────────────────────────────────────────────────┐
│ Projects › psgw pilot                 registry 12 min ago · live 20 s ago ⟳      🔍   ⋯   │
├──────────────────────────────────────────────────────────────────────────────────────────┤
│ psgw pilot: one population replicate of every scenario                                   │
│ task-20261201-121001 · Verification report · Web reader                                  │
│                                                                                          │
│ ██████████████████████████████████████████████▓▓▓░░░░░░░░░░░░   216 done · 7 running ·   │
│                                                                 41 queued · 0 failed     │
│                                                                                          │
│ Now            7 running (longest 1 h 52 m of 3 h) · 41 queued (40 wait on array 61433645)│
│ Problems  1    1 timeout, retried and now queued                                        │
│ Used           14.2 CPU h of 53.3 allocated · largest peak 6.1 GB of 16                   │
│                                                                                          │
│ [By purpose] By design  By submission  By kind      + level     filter: status=failed    │
│ ┌──────────────────────────────────────────────────────────────────────────────────────┐ │
│ │ scenario           status                       done  run  fail   time     peak     │ │
│ │ ▸ rm               ████████████████▓░░░          310   2    0     5.1 h   6.1 GB   │ │
│ │ ▾ am_from_rm       ██████▓▓░░░░░░░░░░░            14   3    0     3.9 h   2.4 GB   │ │
│ │    ▸ sweep: none                ████▓░             2   1    0     1.3 h   2.4 GB   │ │
│ │    ▸ sweep: Large-Me            ▪▪▪▪▪              5   0    0     0.4 h   1.1 GB   │ │
│ │    ▸ sweep: Moderate-AM         ▪▪▫▫               2   2    0     0.2 h   0.9 GB   │ │
│ │ ▸ relatives_rm     ███▓░                           3   1    0     2.0 h   2.0 GB   │ │
│ └──────────────────────────────────────────────────────────────────────────────────────┘ │
└──────────────────────────────────────────────────────────────────────────────────────────┘
```

(The layout is the point of this sketch; its numbers are illustrative, not read from the pilot.)

The top bar's search box jumps to a node by id prefix, a Slurm job id, a sheet name or a study
id.

Above the tree: the title, description and links of the project card; the status bar; three
lines that answer questions 1 to 3 and 5 of section 1.1 ("Now", "Problems", "Used"), each of
which opens the corresponding page; then the tree.

### 3.3 L2: groups

The tree is a table whose rows open into their children. Its levels are shown as a row of chips
above it; a chip can be removed, dragged to another place, or added from the list of dimensions.
The filter box narrows the whole tree with a `--where` expression (the CLI's grammar, extended
with `label.<name>`, `plan`, `wave` and `verdict`), and three quick filters cover the common
cases: failed, running, not done.

Columns at every level: name, status bar, done of total, running, failed, CPU time (the summed
elapsed time of attempts, including the time so far of those running), largest memory peak, last
change, problems below. Columns sort.

**Names.** A node or a study is named by what distinguishes it, not by its id: its kind, then
the label and replicate values that its ancestors in the current tree do not already fix
("measure · draw traits 17"), then the short id in gray. The same name is used in problem lists
and wherever a node is mentioned.

When a level's children cross two dimensions cleanly (a sweep value by a replicate, say), the
level can be shown as a grid of cells with one status mark each; that is version 2.

### 3.4 L3: a study

A study's row opens to its nodes, and its panel shows what the study is: its axis values,
replicate indices and labels; its nodes drawn as the small graph they form (population, then
traits, then the measurement), each with its status; the other studies that share each node; the
records it has produced and any error rows.

### 3.5 L4: a node

The node panel, beside the tree:

- **Identity**: id, kind, tool, schema, behavior, tool version of the artifact.
- **Status, explained**: not only `waiting`, but "waiting for population `1bd3f4cc`, which is
  running"; not only `blocked`, but which ancestor failed and how.
- **Neighbors**: parents and children as a small graph, each clickable; the studies that use it.
- **Spec**: the complete spec as a collapsible tree, with the paths that are axes of its study
  marked.
- **Result**: the tool's summary, the artifact's files with sizes, when it was built and how
  long it took. The dashboard never opens an artifact's data files.
- **Attempts**: a table, newest first (L5).
- **Timeline**: the node's events (`claimed`, `started`, `parent_loaded`, `succeeded`, a tool's
  own events) with the attempts' submit, start and end times, on one line of time.
- **What to type**: the commands that apply to its state, each with a copy control: run it
  locally, retry it, retry it with more memory, cancel its job, show its directory. Commands
  name the config of the project's entry in the projects file, never a default found in the
  root. A project may be planned with several configs (the pilot has one per cost class, each
  with its own Slurm setup and resource fallbacks); a command that plans or submits then says
  that the config must be the one its sheet was planned with, and names the sheet. Once
  `simmgr plan` records its config in `plan.json` (version 2), the command takes it from the plan
  of the node's latest attempt.

### 3.6 L5 and L6: an attempt and its logs

An attempt row: number, plan, array and task, Slurm job id, state, the allocation and the use of
time and of memory as two small bars, where the memory figure came from (`worker`, `slurm`,
`group_peak`), exit code and reason, and the assessment's verdict.

Opened, it shows the lines of the group log that belong to it and the tail of the array task's
standard output and error, with search. Because the error file belongs to the whole group, the
panel says so and names the other nodes of the group.

---

## 4. The other pages

Each is a different entry to the same nodes, and each row leads into the tree or a node panel.

### 4.1 Problems

A list, across projects or for one, of things that need a decision. Each row says what happened,
where, and what to type.

| problem | evidence | suggested command |
|---|---|---|
| out of memory, timeout | the latest attempt's status | `simmgr plan --retry-policy oom` (or `timeout`) for these nodes |
| at the ceiling | failed at `max_ram_gb` or the time limit | none: raise the limit or change the node |
| simulator or validation error, unknown | status, with the last lines of the error file | `simmgr plan --retry-failed`, after looking |
| attempts exhausted | `retry.max_attempts` reached | as above, explicitly |
| blocked | a failed ancestor, named | fix the ancestor; the count of nodes it holds back |
| finished with errors | a node summary with `n_errors` above zero | open the node |
| plan partly submitted | plan status | plan and submit that selection again |
| stale claim | a claim whose heartbeat is old | `simmgr run-node` will break it |
| pending for long | a queued job and Slurm's reason | none |
| built by another version | the marker's tool version | `simmgr plan --rebuild-other-versions` |
| time capped | the plan's flag | raise the limit or split the node |

### 4.2 Queue

What Slurm says now, for me: jobs by project, plan and array, with state, pending reason,
elapsed against the limit, the node, and Slurm's estimated start for pending jobs. My fairshare.
Jobs that belong to no listed project appear in one closed group, "other jobs" (decision S5).
Read-only.

### 4.3 Plans

The list of plans (id, when, status, selection, nodes, arrays, CPU hours allocated and used,
flags). One plan opens as **lanes by wave**: each array is a card with its job id, its request
(time, memory, CPUs), one square per task colored by state, the longest elapsed time against the
limit, the largest peak against the request, the arrays and jobs it waits on, and its pending
reason. This is the progress site's Runs view, which the user already has, with one more level:
an array opens to its groups and their node attempts. The plan's skipped nodes and their
reasons, and its `sbatch` commands, are closed sections.

### 4.4 Graph

For a selection small enough to draw (a study, a node's neighborhood, the ancestors of a failed
node), the nodes and edges laid out by kind from left to right, colored by status. It is a view
of a selection, not of a project; a project of thousands of nodes is never drawn whole.

### 4.5 Resources

The pilot's own question, as a page. Per node kind:

- predicted against observed time, and predicted against observed memory, as two scatter plots
  on logarithmic axes with the line of equality and the allocation;
- the assessment's verdicts as counts (`ok`, `over_allocated`, `ram_tight`, `time_tight`, `oom`,
  `timeout`), each count opening the tree filtered to those nodes. Each node is counted once, by
  its latest real attempt; earlier attempts are a separate line ("1 earlier timeout, since
  retried");
- CPU hours allocated against used;
- **what the next run should ask for**: a `resources.kinds.<kind>` block to copy into a project
  config. Its `time_minutes` and `ram_gb` are predictions, which the planner itself multiplies by
  the safety factors, so the block holds the observed 95th percentile and not that figure times
  the factors. Beside the block the page shows what the next plan would then request (the
  percentile times the factor, rounded as the planner rounds, capped at the ceiling). With fewer
  than twenty observations of a kind the maximum is used in place of the percentile, and the
  count is shown. A kind with an out-of-memory or timeout attempt is censored: its suggestion is
  never below the allocation that failed, and is marked "at least". Memory uses `worker` and
  `slurm` figures; a `group_peak` is only an upper bound and is used, marked, when a kind has
  nothing else. If the project's `max_job_time_minutes` or `max_ram_gb` exceeds
  `dashboard.limits` (default 9 hours and 128 GB), the page says so in a separate line; the
  ceiling is read from the configuration, never written into the code;
- the learned resource models: kind, when fitted, on how many attempts.

Memory figures state their source, since a `group_peak` is an upper bound and not a measurement
of one node. A `slurm` figure from an attempt shorter than twice the accounting interval
(`slurm.sacct_memory_trusted`) is not a measurement either: Slurm's sampler misses short tasks
and reports about a megabyte. Such a figure is drawn hollow and gray, marked "not trusted", and
is left out of the suggested block and of every "largest peak".

### 4.6 Results

Per node kind and per group of the current tree: records exported and error rows, from the node
summaries. Below that, the panels that tools have written (8.4), drawn as given. For a psgs
verification project that is the verification summary, with links into the report and the web
reader.

---

## 5. Live and static

| | live server | static export |
|---|---|---|
| started by | `simmgr dashboard` | `simmgr dashboard export -o DIR` |
| data | read on demand, cached, refreshed on a timer | one snapshot, taken at export |
| tree | any levels, any filter | the presets, to full depth |
| node panels, logs | all | nodes with problems only; no logs |
| Slurm | queried on a timer | as of the export |
| use | the user, day to day | sharing; the progress site; a record of a finished run |

The interface is the same files in both. It reads through one small function that either asks
the server or looks the answer up in the export, and it hides what an export cannot do.

**Freshness and polling.** The server keeps, per project, a fingerprint made of the registry
file's size and modification time, the newest plan directory and the newest group log. The page
asks every 15 seconds while it is visible whether the fingerprint changed (a conditional request
that usually returns nothing) and reloads only what is on screen. It stops asking when the tab
is hidden.

**Slurm.** One background refresher, shared by all pages and projects:

| query | at most every | used for |
|---|---|---|
| `squeue -u $USER` | 30 s | queue, pending reasons, the overlay |
| `sacct` for jobs of plans not yet final | 2 min | ended jobs between collects |
| `squeue --start` | 5 min | estimated starts |
| `sshare -U` | 10 min | fairshare |

The refresh control forces one round, no more often than every 10 seconds. No other command is
ever run in version 1, and the list is fixed in one module.

---

## 6. Read-only and commands

**Version 1 changes nothing**, in any project or on Slurm. Where the old dashboard had a button,
the new one shows the command, complete with the project's config path and the current
selection, and a control to copy it. This is enough to act on everything the dashboard shows,
it is safe when an agent rather than the user is looking at the page, and it keeps the user's
rule that jobs are submitted only with permission entirely outside the dashboard.

**Version 2 adds execution, in tiers, each enabled by a launch flag:**

| tier | commands | flag | safeguards |
|---|---|---|---|
| 1 | `collect`, `learn-resources`, `export-results` | `--allow collect` | the controller lock; the command log |
| 2 | `plan` (writes a plan directory, submits nothing) | `--allow plan` | as above; the plan is shown before anything else can happen |
| 3 | `submit`, cancel a job of this project | `--allow submit` | a preflight table (jobs, largest time and memory, total CPU hours, fairshare); refusal if any job exceeds `dashboard.limits` (default 9 hours and 128 GB, the user's ceiling); the user types the plan id to confirm; dry run first |

In every tier a command calls the same Python function as the CLI, never a shell line; it is
recorded in `logs/dashboard_commands/commands.jsonl` with its arguments, times, result and
output, as the old dashboard did; and the page shows the equivalent CLI line.

---

## 7. Architecture

### 7.1 Code

```
simmgr/dash/
  projects.py        the projects file; opening a project read-only
  facts.py           the (study, node) and attempt tables in memory, per registry fingerprint
  tree.py            grouping by dimensions, with roll-ups
  detail.py          node, study, attempt, plan, array view models
  overlay.py         the live overlay, from collect's dry run
  problems.py        the catalogue of 4.1
  resources.py       the assessment, aggregated
  slurmwatch.py      the refresher and its cache; the fixed list of queries
  sidecars.py        project card, labels, panels
  files.py           safe access to logs and markers
  snapshot.py        the static export and the progress site's snapshot
  server.py          FastAPI routes, the token, conditional responses
  schemas/           a JSON Schema per response and per file format
  web/
    index.html
    app.js, data.js, tree.js, node.js, plans.js, queue.js, resources.js, problems.js, parts.js
    style.css
    vendor/          preact, preact hooks and htm, pinned, as plain scripts
tests/dash/          data-layer tests on synthetic registries; interface tests with Playwright
```

The data layer (`projects` to `snapshot`) has no dependency on FastAPI and is what the tests,
the export and the server all call.

### 7.2 Reading a project

- The registry is opened read-only (`file:...?mode=ro`), in short connections, with a busy
  timeout; the dashboard never holds a lock the controller could wait on.
- The fact tables are built once per fingerprint and kept in memory: per (study, node) the ids,
  kind, status, sheet, collection path, axis values, replicates, labels and the latest attempt's
  fields; per attempt its row. Grouping is done in Python over these. For the sizes in view (the
  full verification run is about 780 studies and under two thousand nodes) this is immediate; the
  acceptance check asks for a tree response within one second on a synthetic registry of 100,000
  nodes once the tables are built.
- Plan directories, group logs, node `spec.json`, `artifact.json` and `events.jsonl` are read
  when a view needs them.
- A project that several configs share (the pilot has one config per cost class and one root) is
  one project: identified by its root, opened with any of its configs.

### 7.3 The interface

Plain scripts, no build step: Preact with hooks and `htm` (three small vendored files), which
gives components and state without a compiler. The scripts are classic scripts on one namespace,
so the static export opens from disk. Types are JSDoc comments checked by the editor.

Reasons for not keeping React, TypeScript and Vite: a fresh checkout should run with Python
alone; a committed `dist/` goes stale and conflicts in merges; and agents should edit the files
that are served.

Charts are drawn as SVG by small components of the dashboard's own (the status bar, squares,
use-against-allocation bars, the two scatter plots, the timeline, the small graph). No chart
library.

The view is in the address after `#`: project, page, levels, opened path, filter, selected
node. Light and dark themes from tokens.

### 7.4 The API

Responses are view models, shaped for the page, not table dumps. All are `GET` in version 1.

| route | returns |
|---|---|
| `/api/projects` | L0 rows and the queue line |
| `/api/p/{pid}/summary` | the project page's header, bar and three lines |
| `/api/p/{pid}/tree?by=&unit=&where=&path=&sort=` | one level of the tree under `path` |
| `/api/p/{pid}/study/{id}`, `/node/{id}`, `/attempt/{id}` | the panels of 3.4 to 3.6 |
| `/api/p/{pid}/log?attempt=&stream=&tail=` | the tail of one log |
| `/api/p/{pid}/plans`, `/plan/{id}` | 4.3 |
| `/api/p/{pid}/graph?where=` | 4.4, refused above a size |
| `/api/p/{pid}/resources`, `/results`, `/problems` | 4.5, 4.6, 4.1 |
| `/api/queue`, `/api/problems` | across projects |
| `/api/p/{pid}/dimensions` | the dimensions available, with their values, for the chips and the filter box |
| `/api/changed?since=` | which projects' fingerprints changed |

One level of the tree, which is the response the interface is built around:

```
{"by": ["label.scenario", "label.sweep", "replicate.population", "kind"],
 "unit": "node", "where": null, "path": ["am_from_rm"],
 "fingerprint": "...", "registry_as_of": "...", "live_as_of": "...",
 "here": {"key": "am_from_rm", "dimension": "label.scenario", "counts": {...}},
 "children": [
   {"key": "Large-Me", "dimension": "label.sweep", "label": "Large-Me",
    "counts": {"done": 5, "running": 0, "queued": 0, "pending": 0, "blocked": 0, "failed": 0,
               "total": 5},
    "live": 0,                      # how many of these come from the overlay
    "studies": 5, "shared": 0,
    "elapsed_seconds": 1440, "allocated_cpu_hours": 2.5, "peak_rss_gb": 1.1,
    "last_change": "...", "problems": 0, "has_children": true,
    "squares": ["done", "done", "done", "done", "done"]     # when few enough to draw
   }, ...],
 "leaves": null}                    # at the last level: node rows
```

### 7.5 Access and safety

- The server binds to `127.0.0.1`. On a shared compute node that is not private: any user on
  the node can reach the port. The server therefore creates a random token at launch, prints the
  address with it, and requires it (as a cookie after the first visit) on every route.
- Logs are served only from paths the server builds itself from registry and plan ids inside the
  project's directories, and only their tail.
- Artifact data files are never read. The marker `artifact.json`, `spec.json`, `events.jsonl`,
  plan files and logs are.

---

## 8. Data contracts

### 8.1 What the dashboard reads, and the projects file

It reads what simmgr already writes: registry schema 3, `plans/plan_NNN/*`, `logs/groups/`,
`logs/slurm/`, `nodes/<id>/{spec.json, artifact/artifact.json, events.jsonl, claim/}`,
`resource_models/`, the project config. It adds three optional files beside a project, described
below, and one file listing projects:

```yaml
# ~/.config/simmgr/dashboard.yaml          (schema simmgr.dashboard_projects/1)
projects:
  - id: psgw_pilot
    root: /n/scratch/users/n/nur479/psgw_pilot/project
    config: .../verification/pilot/configs/light.yaml    # default: <root>/project_config.yaml
    card:   .../dashboard/card.yaml                      # default: <root>/dashboard/card.yaml
    labels: [.../dashboard/labels.jsonl]                 # default: <root>/dashboard/labels/*.jsonl
    panels: [.../dashboard/verification.json]            # default: <root>/dashboard/panels/*.json
```

`simmgr dashboard add ROOT` appends an entry. The three sidecar files may live outside the
project, so a project that must not be touched (the pilot, for this design) can still be
described.

A card's links that are paths on the cluster are shown with a copy control. From version 2 an
entry may also list directories for the server to serve read-only under the token, `serve:
[{name: report, dir: ...}]`, and a link into one of them then opens in the browser. Only the
projects file can name such a directory, because the user writes it; a card cannot, because
tools write cards.

### 8.2 The project card (`simmgr.project_card/1`)

```yaml
schema: simmgr.project_card/1
title: psgw pilot
description: One population replicate of every scenario, to size the full run.
tasks: [task-20261201-121001]
links:
  - {label: Verification report, href: ...}
  - {label: Web reader, href: ...}
hierarchies:
  - {name: By purpose, by: [label.scenario, label.sweep, replicate.population, kind]}
default_hierarchy: By purpose
link_templates:
  label.scenario: ".../report/index.html#scenario-{value}"
```

Everything is optional. `link_templates` turns a label value in the tree into a link to another
tool.

### 8.3 Labels (`simmgr.labels/1`)

One JSON object per line. A row names what it matches by exactly one key and gives labels:

```
{"schema": "simmgr.labels/1", "match": {"spec_digest": "9be55012..."},
 "labels": {"scenario": "am_from_rm", "replicate": 0, "sweep": null}}
```

`match` keys: `spec_digest`, `study_id`, `sheet`, `set` (a collection path and everything below
it), `node`. A later row overrides an earlier one label by label. A value may be a list, and the
study then appears under each value (a study can serve two scenarios). Labels never enter a
node's identity, and simmgr does not interpret them: they are grouping keys and text.

psgs writes this file from its requirements, which already record each study's roles
(`scenario`, `replicate`, `sweep`) by spec digest.

### 8.4 Panels (`simmgr.panel/1`)

A tool's own summary of results, which the dashboard draws without understanding:

```
{"schema": "simmgr.panel/1", "title": "Verification", "updated_at": "...",
 "source": "popstatgensim check judge, plan 5368eb47",
 "tiles":  [{"label": "claims confirmed", "value": 63, "status": "done"}, ...],
 "tables": [{"title": "By scenario", "columns": ["scenario", "holds", "inconclusive", ...],
             "rows": [[{"text": "rm", "href": "..."}, 41, 12, ...], ...]}],
 "links":  [{"label": "Full report", "href": "..."}]}
```

A cell is a number, a string, or `{text, href, status}`; `status` is one of the six groups or
`attention`, and only selects a color.

### 8.5 The snapshot (`simmgr.dashboard_snapshot/1`)

`simmgr dashboard snapshot --project ROOT -o FILE` writes, for one project: the summary of 3.2;
the tree for each preset to a stated depth; the plans with their arrays and per-task Slurm
states, elapsed times, limits, peaks, dependencies and pending reasons; and the problems list.
This is what the progress site's Runs view needs, and what the static export is built from.

### 8.6 Schemas

Every response of 7.4 and every file format of this section has a JSON Schema in
`simmgr/dash/schemas/`. The tests validate real responses against them, and the interface tests
run on fixtures that are valid by the same schemas, which is what lets the data layer and the
interface be built at the same time.

---

## 9. Integration with the rest

| with | how |
|---|---|
| simmgr core | The dashboard uses `selection.py` for filters (extended with `label.`, `plan`, `wave`, `verdict`), `collect.py` in a dry run for the overlay, `slurm.py` for parsing, `versions.py` and `nodestore.py` for markers. Three additions to core: collect's dry run; the label and packing fields in selection; and nothing else. |
| Slurm | The four queries of section 5, read-only, on a timer. |
| psgs, as a tool | No dependency in either direction. psgs writes a labels file from `check plan` and a verification panel from `check judge` or `check report` (task D6). |
| the verification report and the web reader | By links: the panel's cells and the card's `link_templates` point at report items and reader addresses; in the other direction, the reader's "not yet run" cards can link to the dashboard's tree filtered to a scenario, since every dashboard view has an address. |
| the progress site | The dashboard **feeds** it and it **links** here: its `runs.py`, which queries Slurm and reads plan files on its own, is replaced by reading the snapshot of 8.5, and each run gets a link into the dashboard. That change belongs to the agent that owns the site (decision S3). |
| thesisMgr | A card's `tasks` are shown as ids that link to the progress site's task cards. Nothing in thesisMgr is read. |

---

## 10. Implementation tasks

As for the reader: a working version quickly, on the pilot, then the user's critique. Sonnet by
default, Opus where the judgment is about design. Each task works in its own worktree off `v2`
and quotes the output of its acceptance checks. The pilot project is opened read-only by every
task; tests that write use synthetic registries built with the helpers already in `tests/`.

### 10.1 Version 1: a working dashboard on the pilot

```
 start ──┬── D1 core additions (Sonnet) ─────────┐
         ├── D2 data layer and API (Opus) ───────┼── D4 plans, queue ────┐
         ├── D3 interface on fixtures (Opus) ────┤   D5 resources,       ├── D7 assembly ── critique
         └── D6 labels and panel from psgs ──────┘      problems, results┘
```

**D1. Core additions** (Sonnet). A dry run of `collect` that returns the updates it would make
and writes nothing; `label.<name>`, `plan`, `wave` and `verdict` as selection fields; the readers
for the projects file, the card, labels and panels, with their JSON Schemas.
*Accept:* on a synthetic project with attempts in every state, the dry run's updates equal the
registry changes a real `collect` then makes, and the registry file is byte-identical before and
after the dry run; `simmgr select --where "label.scenario=rm and status=failed"` works; malformed
sidecar files are reported with the line and do not stop a project from loading; the existing
test suite passes.

**D2. Data layer and API** (Opus, large). Sections 2, 5, 7.1, 7.2, 7.4, 7.5 and 8.5:
`projects`, `facts`, `tree`, `detail`, `overlay` (on D1's dry run), `slurmwatch`, `files`,
`snapshot`, `server` with the token. First step, before anything else: the JSON Schemas and one
fixture per response, committed, so that D3 can start.
*Accept:* every response validates against its schema; tree counts for the three built-in
presets equal counts obtained by direct SQL on a synthetic registry and on the pilot; a
100,000-node synthetic registry answers a tree request within one second once loaded; with a
fake `squeue` on the path, ten page loads in a minute cause at most two Slurm calls; no route
answers without the token; a log request for a path outside the project is refused; the pilot's
registry file is unchanged after a full crawl of the API.

**D3. The interface** (Opus). Sections 3 and 7.3 on D2's fixtures: the frame, L0, the project
page, the tree with its level chips, filter box and quick filters, the study and node panels
with attempts, timeline and logs, the copyable commands, addresses, themes.
*Accept:* a scripted Playwright run on the fixtures: descend from the list of projects to a log
tail and return by the breadcrumb; reorder two levels and see the tree regroup; apply a filter
and copy it as a `simmgr select` command; reload an address and get the same view; screenshots
of each level at 1600 and 1200 px in both themes; no network request other than to the API.

**D4. Plans and queue** (Sonnet; after D2, with D3's parts). Sections 4.2 and 4.3.
*Accept:* on the pilot, each of the nine plans shows its arrays in the right waves with the
dependencies of `plan.json`; task squares agree with the registry's attempt statuses; the queue
page on a fake `squeue` output shows pending reasons and groups jobs by project.

**D5. Resources, problems, results** (Sonnet; after D2, with D3's parts). Sections 4.1, 4.5
and 4.6.
*Accept:* on the pilot, the verdict counts equal those of the plans' `resource_assessment.tsv`
files; the suggested `resources.kinds` block is valid YAML for a project config and its numbers
are reproduced by a stated formula; a synthetic project containing one instance of each problem
of 4.1 lists each with its command; a panel fixture is drawn as given.

**D6. Labels and the verification panel** (Sonnet; psgs). `check plan --labels FILE` from the
requirements' roles; a panel from the judged records (verdict counts by scenario, the attention
list, links to the report). A card for the pilot. All three are written outside the pilot
project and named in the projects file.
*Accept:* every one of the pilot's 126 studies receives a scenario label; the panel validates
against `simmgr.panel/1`; psgs imports nothing from simmgr's dashboard and its tests pass.

**D7. Assembly and review** (Opus). The dashboard on the pilot (and on the full run's project if
it exists by then), with D6's sidecars: a pass over every page with screenshots against the
questions of 1.1 and the principles of 1.2; `docs/dashboard.md` (how to start it, the pages, the
sidecar formats); the static export; `simmgr dashboard` switched to the new package.
*Accept:* each of the seven questions of 1.1 is answered in at most three clicks from the list
of projects, shown by screenshots; the export opens from disk and shows the presets; the
address, the token and the exact start command are in the report. **This is the dashboard the
user critiques.** The old `simmgr/dashboard/`, its tests and its three documents are deleted in
the same task if decision S4 stands.

### 10.2 Version 2

| task | content | model | accept |
|---|---|---|---|
| E1 | Command execution in tiers (section 6) | Opus | With a fake `sbatch`: a job over the ceiling is refused; nothing is submitted without the typed confirmation; every command appears in the command log; without the flags no route that writes exists. |
| E2 | The grid view of a level (3.3) and the graph page (4.4) | Sonnet | A sweep by replicate level of the pilot draws as a grid; a study's graph matches its edges. |
| E3 | The progress site reads the snapshot and links here | the site's agent | The Runs view shows the same task states as the dashboard at the same instant. |
| E4 | `labels` inside a sheet, written to the labels file at expansion | Sonnet | A sheet with labels gives the same tree as the same labels in a file. |
| E5 | `diff-sheet` and `gc` as read-only views (what a re-expansion would add, keep, orphan) | Sonnet | Counts equal the CLI's `--list` output. |
| E6 | The export in parts: trees and summaries in one file, panels in 256 files by id prefix, loaded on demand. Needed before the full run is exported (the pilot's export is 6.6 MB for 264 nodes). | Sonnet | An export of a 2,000-node synthetic project loads its first view from under 2 MB and opens any node panel. |
| E7 | `simmgr plan` records its config path in `plan.json`; commands take the config from the plan of the node's latest attempt. Directories served from the projects file (8.1). | Sonnet | On a project planned with two configs, each node's retry command names the config of its own plan; a path outside the listed directories is refused. |

---

## 11. Decisions for the user

| id | question | default if unanswered |
|---|---|---|
| S1 | Version 1 is read-only: every action is shown as a command to copy, and nothing is submitted, cancelled or collected from the page. Running commands from the page comes in version 2, behind a launch flag, with each job checked against 9 hours and 128 GB. Is that the right order, or do you want some buttons (for example `collect`) in the first version? | Read-only first. |
| S2 | Which projects should it list to begin with? | The pilot, and the full verification run when it exists. Others are added with one command. |
| S3 | The progress site's Runs view: should the dashboard feed it and the site link here for detail (one implementation of run status), or should the site keep its own? | Feed and link; the site's agent makes the change. |
| S4 | May the old dashboard (`simmgr/dashboard/`, its tests and three documents) be deleted when the new one is accepted? | Yes. |
| S5 | Should the queue page also show your Slurm jobs that belong to no simmgr project, as one closed group? | Yes. |
| S6 | What did you use most, like, or dislike in the current dashboard? Those become requirements. | Nothing beyond section 1.3. |
| S7 | It runs on the cluster, bound to the local address with an access token, and you open it through VS Code's port forwarding. Is that how you want to reach it? | Yes. |

---

## 12. What this design does not settle

- The visual language (sizes, colors, the drawing of the bar and squares). The design fixes
  structure and vocabulary; the look is tuned in D3, D7 and at the critique.
- Estimated time to completion. It needs a model of queue waits that simmgr does not have; the
  page shows predicted remaining CPU hours and Slurm's own start estimates instead.
- Projects of other users, and more than one person using one server.
- Registries older than schema 3. They are refused by simmgr `v2` itself.
