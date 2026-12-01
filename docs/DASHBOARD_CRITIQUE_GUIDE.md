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
- reload or bookmark an address.

## What would help most

- What you looked for and did not find, or found only after a hunt.
- Anything that says something wrong, or says it in a way you would not.
- What you used in the old dashboard that you miss (decision S6).
- Look and density: sizes, colors, how much is on a screen, light against dark.

Notes in any form work. A list of "page: what is wrong, what you expected" is easiest to act on.

## Points I would like your view on

These are design choices, not bugs. Each could go either way.

1. **Hash ids.** Leaves of the tree, problem chips and plans name nodes and studies by digest. The
   labels give scenario, sweep and draw at the group levels. Should leaf rows show the study's
   labels instead, with the id on hover?
2. **Finding any node.** Nodes with a problem are three clicks away; any other node needs the
   filter (`node=<prefix>`) or more clicks. Add a "go to id" box in the top bar (a node, study,
   attempt or Slurm job id)?
3. **Links to files on the cluster.** The pilot's card links to the verification report and
   reader bundle by path, which a laptop browser cannot open, so they show a copy button. Should
   the dashboard serve exactly the files a card or panel names, or should such links point at the
   progress site?
4. **"Ended, not collected."** These 47 nodes are listed on the Problems page as notes, not
   counted. Would they read better on the Now line ("47 ended, run collect")?
5. **`collect` from the page.** The live overlay already shows what collect would record. Do you
   want a collect button before the rest of version 2 (decision S1)?
6. **Header.** The full project header appears only above the tree; other pages get one line of
   it. Is that right, or should it be the same everywhere?
7. **Verdicts count every attempt,** including ones a retry superseded (the pilot shows
   "timeout 1 (0 nodes)"). Should they count only each node's latest attempt?
8. **The tree's time column** is the sum of the nodes' elapsed times. Would CPU hours, or the
   longest node, be more useful?
9. **Squares or bar.** A row draws one square per child up to 24 children, else a bar. Is that
   threshold right?
10. **Export size.** The pilot's export is about 7 MB with every panel. The full run (about 2,000
    nodes) would be about 50 MB. Keep every panel, or only nodes with problems (as the design
    first said)?
11. **Grid view** of a sweep against replicates (planned for version 2, E2): wanted soon?

The open decisions S1 to S7 of `dashboard_design.md` section 11 stand at their defaults until you
say otherwise. The old dashboard (`simmgr dashboard-old`) is removed only once you accept this
one (S4).
