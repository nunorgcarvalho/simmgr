# The simmgr dashboard: user guide

The dashboard is one web page, served from the cluster, that shows every simmgr project you list
and lets you go down from "all projects" to a single log line without losing your place. It reads
projects and never changes them: every action is shown as a command for you to copy and run.
The design behind it is in `dashboard_design.md`; this guide is about using it.

The previous dashboard (React and FastAPI, for registries before schema 3) is still available as
`simmgr dashboard-old` and is described in `SimMgr_dashboard_pseudospec.md` and
`SimMgr_dashboard_react_fastapi_spec.md`. All three go once the new dashboard is accepted.

## 1. Start it on the cluster and open it on your laptop

The dashboard runs on a cluster node and you look at it through VS Code's port forwarding, so
nothing is exposed beyond the node. It needs the `v2` branch of simmgr (or a later one) and the
default Python environment. simmgr is not installed in that environment, so you run it with
`python -m simmgr.cli` from the root of a checkout.

**Once:** make a checkout of `v2`, if you do not have one yet, and list your projects:

```bash
git -C /n/groups/price/nuno/simmgr worktree add --detach /n/groups/price/nuno/worktrees/simmgr-v2 v2
mkdir -p ~/.config/simmgr
cp /n/scratch/users/n/nur479/dash_sidecars/dashboard.yaml ~/.config/simmgr/dashboard.yaml
```

The checkout is detached so it does not lock the `v2` branch; to update it later, run
`git -C /n/groups/price/nuno/worktrees/simmgr-v2 checkout --detach v2`.

The second step makes the pilot (with its card, labels and verification panel) the default list.
To add other projects later, see section 6. You can also skip the copy and pass
`--projects-file FILE` each time.

**Each time:**

1. In VS Code, connected with Remote-SSH, open a terminal on the node you are working on (the
   same machine VS Code's window is connected to), and run:

   ```bash
   cd /n/groups/price/nuno/worktrees/simmgr-v2
   source ~/alkes_nuno/.venv_py13/bin/activate
   python -m simmgr.cli dashboard
   ```

   With the projects file left where it is, the last line is instead
   `python -m simmgr.cli dashboard --projects-file /n/scratch/users/n/nur479/dash_sidecars/dashboard.yaml`.

2. It prints its address with a fresh access token:

   ```
   simmgr dashboard: http://127.0.0.1:8765/?token=Xq3...
     1 project(s): psgw_pilot. From a laptop: forward port 8765 in VS Code's Ports panel, ...
   ```

3. Open the address on your laptop. VS Code usually notices the address in the terminal and
   offers "Open in Browser", and Ctrl-click (Cmd-click) on the address also works. If it does not,
   open the **Ports** panel, choose **Forward a Port**, and enter `8765`. Then open
   `http://localhost:8765/?token=...` in your browser, with the token that was printed. If VS Code
   gives the forwarded port another local number, use that number and keep `?token=...`.

4. After the first visit the token is kept as a cookie, so later addresses (bookmarks, links
   copied from the page) work without it until the server is restarted.

**Stop it** with Ctrl-C in that terminal. Each start makes a new token. To keep one token across
restarts (so bookmarks keep working), set it in the environment before starting:
`export SIMMGR_DASH_TOKEN=<some long random text>`. The token is never taken on the command line,
where other users of the node could read it.

**Why a token:** the server listens only on the node's local address (`127.0.0.1`), but a compute
node is shared, and any user on it can reach a local port. Every request without the token is
refused.

**Port taken:** if the port is in use (another dashboard, or another user's program), the command
says so. Pick another one with `--port 8766` and forward that one instead.

**Running on another node:** port forwarding reaches only the machine VS Code is connected to.
If you start the dashboard in a separate job on another node, connect VS Code to that node, or
forward the port yourself (`ssh -L 8765:127.0.0.1:8765 <that node>`).

Other options:

| option | meaning |
|---|---|
| `--project ROOT` | show only this project (repeatable); its entry in the projects file is used if it has one |
| `--project-config CFG` | show only the project of this config (repeatable) |
| `--projects-file FILE` | the list of projects (default `~/.config/simmgr/dashboard.yaml`) |
| `--no-live` | the registry only: no live overlay, and Slurm is not asked anything |
| `--port N`, `--host H` | where to listen (default `127.0.0.1:8765`) |

## 2. What you see

**The top bar** shows where you are (the breadcrumb; every part is a link back up) and how fresh
the numbers are:

- **registry collected 4 h ago**: the registry, which changes only when `simmgr collect` runs.
  When the live overlay holds states the registry does not have yet, this turns amber and gives
  the count ("47 not collected"). Click it for the `simmgr collect` command that records them.
  Being behind is freshness, not a problem, so it is not counted among the problems.
- **live 20 s ago**: what Slurm, the group logs and the completion markers show now. A purple dot
  next to a status means it comes from this live overlay and is not yet in the registry (for
  example a job that ended since the last collect). The overlay uses collect's own rules in a dry
  run, so it says what `collect` would record.

The **search box** jumps to a node by a prefix of its id, to an attempt by its Slurm job id
(`61433685` or `61433685_1`), to a study by its id, or to a sheet by its name. One match opens at
once, and several are listed. The refresh button asks Slurm again (at most once every 10 seconds). The page also checks every
15 seconds, while it is visible, whether anything changed. The sun or moon button switches between
the light and dark themes and following the system. Times are in your browser's time zone.

**Projects (L0).** One row per project: its status bar (done, running, queued, pending, blocked,
failed, in that order and colors everywhere), studies and nodes, your jobs running and waiting, the
number of problems that need a look, and CPU hours used. Above the rows is your whole queue and
your fairshare. A project whose registry is older than schema 3 is listed as not readable.

**A project (L1).** The card's title, description, task and links, the status bar, and three lines:

- **Now**: what is running (and the longest against its limit) and what is queued. It opens the
  queue.
- **Problems**: what needs a decision. Notes for information, such as nodes that ended but are not
  collected yet, are named but not counted. It opens the problems page.
- **Used**: CPU hours used against allocated, and the largest memory peak. It opens the resources
  page.

Links in the card that point to files on the cluster (a report, a reader bundle) cannot be opened
from your laptop's browser. They show a copy button for the path instead.

**The tree.** One table whose rows open into their children:

- **Presets** choose the levels: By purpose (from the project card, for example scenario, then
  sweep, then draw, then kind), By design (sheet, set, study, kind), By submission (plan, wave,
  array, group, counting attempts), and By kind.
- **Levels:** the chips can be dragged or moved with the arrows, removed, or added with
  **+ level**, so any other hierarchy is one click away.
- **Rows:** the caret opens a row in place. A click on the name shows only that group, and the
  breadcrumb grows. Small groups are drawn as one square per child, larger ones as a bar.
- **Names:** a node is named by what tells it apart, not by its id: its kind, then the label and
  replicate values that the levels above do not already fix ("measure · profile full ·
  replicate 0"), then its short id in gray. Problem lists name nodes the same way.
- **CPU time** is the CPU time used by the group's attempts, including the time so far of those
  running. **peak** is the largest memory figure that is a measurement (see Resources).
- **Counts** are of distinct nodes, so a parent can count fewer than the sum of its children. The
  "shared" mark shows where that happens. Columns sort with a click on the header.
- **Filters:** the filter box takes the same expressions as `simmgr select --where`, for example
  `label.scenario=rm and status=failed`. The quick filters add failed, running, or not done.
  **simmgr select** copies the command that selects what the tree shows.

**Panels** open beside the tree, so you keep your place:

- A **study**: what it is, with its labels, sheet, set, axes and replicates; its nodes as a small
  graph; and the records it produced.
- A **node**: its status explained (for example which ancestor failed), its attempts, a timeline, its
  neighbors and the studies that use it, its spec and result, and the commands that apply to it.
- An **attempt**: where it ran (plan, wave, array, group, Slurm job), time and memory against the
  allocation (and where the memory figure came from), and its logs (stderr, stdout, and the
  group log, with search). The array task's output belongs to the whole group of nodes, and the
  panel names the others.

Esc closes the innermost panel.

**The other pages** of a project, under the tabs:

- **Problems**: one card per kind of problem, with its evidence, the nodes concerned (each opens
  its panel), "Open in the tree", and the command to type.
- **Plans**: every plan with its progress and CPU hours. A plan opens as lanes by wave, one card
  per array with its request, one square per task, its longest time and largest peak against the
  request, what it waits on, and Slurm's state. An array opens to its groups and node attempts.
- **Queue**: your Slurm jobs for this project, with state, pending reason, elapsed time against
  the limit, node, and estimated start. The queue of all projects is at **Queue** on the list of
  projects, where jobs that belong to no listed project are one closed group.
- **Resources**: the assessment's verdicts per node kind, each node counted once by its latest
  attempt that ran, with earlier attempts (since retried) on a line of their own. Each count opens
  the tree filtered to those nodes. Then come predicted against observed time and memory, CPU
  hours, and a `resources.kinds` block to copy into the next run's config, with what the planner
  would then request.
  - Memory figures are drawn by source: filled for a measurement, and hollow for a group peak
    (an upper bound for one node).
  - Memory figures that are hollow and gray are not trusted: Slurm's figure for a task shorter
    than twice its sampling interval, which is about a megabyte whatever the task used. These are
    left out of the suggestion and of every "largest peak".
- **Results**: records and error rows per node kind and per group of the tree, and the panels that
  tools wrote, drawn as given. For the pilot that is popstatgensim's verification panel.

**Addresses.** Everything after `#` in the address is the view: the project, the page, the levels,
the opened rows, the filter, and the panel. Any view can be bookmarked, reloaded, or sent to
someone with access.

## 3. Read-only, and what it asks Slurm

Version 1 changes nothing, in any project or on Slurm. It opens registries read-only, reads plan
files, logs, markers and specs, and never opens an artifact's data files. Logs are served only from
paths it builds itself inside the project, and only their tail. The only commands it runs are
`squeue` (at most every 30 s), `sacct` for jobs of plans not yet final (every 2 min) and `sshare`
(every 10 min), whatever the number of open pages.

Wherever the old dashboard had a button, this one shows the command with the project's config path,
for you to copy and run.

**Which config.** Commands name the `config` of the project's entry in the projects file (default
`<root>/project_config.yaml`). A project can be planned with several configs. The pilot, for
example, has one per cost class, each with its own Slurm setup, code path and resource fallbacks.
A command that plans, submits or runs nodes then carries an amber line: use the config the sheet
was planned with. The line names the sheet and the config the nodes' latest plan used. That config
is read from the plan's `sbatch_commands.sh` until `simmgr plan` records it itself (version 2,
E7). `collect` is safe with any of the project's configs.

## 4. Static export and snapshot

```bash
python -m simmgr.cli dashboard export -o DIR [--projects-file FILE | --project ROOT ...]
python -m simmgr.cli dashboard snapshot --project ROOT -o FILE.json
```

- **The export** writes the page and a copy of everything it shows into `DIR`. Open
  `DIR/index.html` from disk (or serve the directory). It holds every preset of the tree to full
  depth, the panels (every node up to 5,000 nodes, beyond that only the nodes with problems), the
  plans, problems, resources, results and the queue, as of the export. It cannot show logs, custom
  levels or the filter, and says so. The pilot's export is about 7 MB.
- **The snapshot** is one JSON file for one project (`simmgr.dashboard_snapshot/1`): the summary,
  the presets' trees to `--depth` levels, the plans with their arrays, the problems and the queue.
  It is what the progress site reads.

Neither is ever written inside a project.

## 5. The projects file and the sidecar files

The dashboard reads what simmgr writes, plus four small files that you or a tool write beside a
project. Their JSON Schemas are in `simmgr/schemas/` and are checked on reading. A malformed line is
reported, with its file and line, on the project page, and the rest still loads.

**The projects file** (`~/.config/simmgr/dashboard.yaml`, `simmgr.dashboard_projects/1`):

```yaml
schema: simmgr.dashboard_projects/1
projects:
  - id: psgw_pilot
    root: /n/scratch/users/n/nur479/psgw_pilot/project
    config: ...            # default <root>/project_config.yaml
    card: ...              # default <root>/dashboard/card.yaml
    labels: [...]          # default <root>/dashboard/labels/*.jsonl
    panels: [...]          # default <root>/dashboard/panels/*.json
```

The sidecar files may live outside the project, so a project that must not be touched can still be
described.

**The project card** (`simmgr.project_card/1`, YAML; everything optional): `title`, `description`,
`tasks`, `links` (label and href), `hierarchies` (named lists of levels, shown as presets),
`default_hierarchy`, and `link_templates` (turn a label value into a link to another tool, for
example `label.scenario: ".../report.html#scenario-{value}"`).

**Labels** (`simmgr.labels/1`, one JSON object per line): attach names and values to studies so
that the tree can group by purpose.

```json
{"schema": "simmgr.labels/1", "match": {"spec_digest": "9be55012..."}, "labels": {"scenario": "am_from_rm", "sweep": null}}
```

- `match` takes exactly one of `spec_digest`, `study_id`, `sheet`, `set` or `node`.
- A later row overrides an earlier one label by label.
- A list value puts the study under each value.
- Labels are also filter fields (`label.scenario=rm`) in the dashboard and in `simmgr select`.
- popstatgensim writes them with `check plan --labels FILE`.

**Panels** (`simmgr.panel/1`, JSON): a tool's own summary of results, drawn as given. It has
`title`, `source`, `updated_at`, `tiles`, `tables` (cells are numbers, text, or
`{text, href, status}`) and `links`. popstatgensim writes one with `check panel`.

## 6. Adding a project

```bash
python -m simmgr.cli dashboard add ROOT [--id ID] [--config CFG] [--card FILE] [--labels FILE ...] [--panels FILE ...]
```

This appends an entry to the projects file (creating it if needed), keeping its comments, and
refuses an id or a root that is already listed. Restart the server to see the new project.

## 7. Tests

`pytest tests/dash` covers the data layer, the server, the export and the command. The interface
tests drive Chromium with Playwright, which is not a simmgr dependency. Point `PLAYWRIGHT_DIR` at a
directory whose `node_modules` has the `playwright` package (with its Chromium), and have Node on
the path. Without them those tests are skipped. The acceptance runs can also be started by hand
on a running dashboard or on an export, for example
`node tests/dash/web/acceptance_d7.mjs --base http://127.0.0.1:8765 --token T` or
`... --export DIR`. They write screenshots to `tests/dash/web/screens_d7/`.
