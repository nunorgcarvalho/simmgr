# Critiquing the new dashboard

This is version 1 of the redesigned simmgr dashboard, running on the psgw pilot. It is meant for
you to try and pull apart before it replaces the old one. It takes about twenty minutes.

## Open it

- **Live** (the real thing, with logs, filters and Slurm): see `dashboard_user_guide.md`, section 1.
  In short, from a checkout of `v2`:

  ```bash
  source ~/alkes_nuno/.venv_py13/bin/activate
  python -m simmgr.cli dashboard --projects-file /n/scratch/users/n/nur479/dash_sidecars/dashboard.yaml
  ```

  Then forward the printed port in VS Code and open the printed address, with its `?token=`.
- **Static export** (no server; a snapshot of the pilot, without logs or filters): open
  `/n/scratch/users/n/nur479/simmgr_dash_critique/index.html`.
- **Screenshots** of every answer below, at 1600 and 1200 px in both themes:
  `/n/scratch/users/n/nur479/simmgr_dash_critique/screens/`.

## Try it against the questions it is built for

Start from the list of projects each time. Every answer is at most three clicks away.

1. **Is everything all right?** The project row: its bar and problem count.
2. **What is running, what is waiting, and why?** Open the project, then **Now**.
3. **What failed, why, and what do I type?** Open the project, then **Problems**.
4. **How far is a scenario or sweep?** Open the project; the tree is by scenario. Open a row.
5. **Were the allocations right, and what should the next run ask for?** Open the project, then
   **Used**.
6. **What happened to a node?** Open the project, then **Problems**, then one of the node ids.
7. **Are the results in?** Open the project, then the **Results** tab.

Then try a few things off the path:

- reorder the levels (drag a chip);
- type a filter such as `label.scenario=rm and status=failed` and copy it as `simmgr select`;
- open an attempt's logs;
- reload or bookmark an address;
- paste a node id, a Slurm job id or a sheet name into the search box at the top.

## What would help most

- What you looked for and did not find, or found only after a hunt.
- Anything that says something wrong, or says it in a way you would not.
- What you used in the old dashboard that you miss (decision S6).
- Look and density: sizes, colors, how much is on a screen, light against dark.

Notes in any form work. A list of "page: what is wrong, what you expected" is easiest to act on.

## Already settled by the design review

The design author reviewed the first build, and these changes are in what you see:

- Memory figures Slurm cannot have measured are drawn hollow and gray and left out of peaks and
  of the suggestion.
- Verdicts count each node once.
- The tree's time column is CPU time, including running attempts.
- "Not collected" moved from the problems to the registry's age, in amber.
- Commands that plan or submit say which config to use when a project was planned with several.
- Nodes are named by kind and labels instead of by id.
- There is a search box in the top bar.

## Points I would like your view on

These are design choices, not bugs. Each could go either way.

1. **Links to files on the cluster.** The pilot's card links to the verification report and
   reader bundle by path, which a laptop browser cannot open, so for now they show a copy button.
   The plan for version 2 (E7) is that the projects file, which you write, may name directories the
   server then serves read-only under the token, so such links open. Is that what you want?
2. **`collect` from the page.** The live overlay already shows what collect would record, and the
   amber age gives the command. Do you want a collect button before the rest of version 2
   (decision S1)?
3. **Header.** The full project header appears only above the tree, and other pages get one line
   of it. Is that right, or should it be the same everywhere?
4. **Squares or bar.** A row draws one square per child up to 24 children, else a bar. Is that
   threshold right?
5. **Names.** Leaves read "measure · profile full · replicate 0" with the id after it. Does that
   tell you enough, or would you rather see other values?
6. **Grid view** of a sweep against replicates (planned for version 2, E2): wanted soon?

Planned for version 2, already decided:

- **E6:** the export in parts, so that the full run's export (about 2,000 nodes) loads quickly. The
  pilot's export is 6.6 MB for 264 nodes.
- **E7:** `simmgr plan` records its config, so that every command names the right config by
  itself; and the directories served from the projects file (point 1).

The open decisions S1 to S7 of `dashboard_design.md` section 11 stand at their defaults until you
say otherwise. The old dashboard (`simmgr dashboard-old`) is removed only once you accept this
one (S4).
