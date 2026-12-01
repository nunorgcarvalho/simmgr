/* queue.js: the Queue page (design 4.2). What Slurm says now, for the user: jobs by project, plan and
 * array, each with its state, pending reason, elapsed time against the limit, the node, and Slurm's
 * estimated start for pending jobs; the user's fairshare. Jobs that belong to no listed project are
 * one closed group, "other jobs" (decision S5). Read-only: nothing here cancels or submits.
 *
 *   #/queue            across projects      SD.pages.queue_all
 *   #/p/<pid>/queue    one project's jobs   SD.pages.queue
 *
 * Slurm is asked by the server on a timer; this page only asks the server again every 30 seconds
 * while it is visible, so any number of open tabs cause no more Slurm queries than one.
 */
(function () {
  "use strict";
  const SD = (window.SD = window.SD || {});
  const { h, Fragment } = preact;
  const { useState, useEffect } = preactHooks;
  const html = htm.bind(h);
  const P = SD.parts;
  const D = SD.data;

  /** What the common pending reasons mean, in a few words. */
  const REASONS = {
    Dependency: "waiting for a job it depends on",
    DependencyNeverSatisfied: "a job it depends on failed, so this will never start",
    Priority: "waiting behind jobs with higher priority",
    Resources: "next in line, waiting for free resources",
    JobArrayTaskLimit: "the array's limit on running tasks is reached",
    BeginTime: "set to start later",
    ReqNodeNotAvail: "a requested node is unavailable (reserved or down)",
    JobHeldUser: "held by the user",
    JobHeldAdmin: "held by an administrator",
    PartitionTimeLimit: "asks for more time than the partition allows",
    PartitionDown: "the partition is not accepting jobs",
    QOSMaxJobsPerUserLimit: "the limit on your running jobs is reached",
    QOSMaxCpuPerUserLimit: "the limit on your CPUs in use is reached",
    QOSMaxMemoryPerUser: "the limit on your memory in use is reached",
  };
  function reasonText(reason) {
    if (!reason) return null;
    if (REASONS[reason]) return REASONS[reason];
    if (/^AssocGrp|^AssocMax|^QOSGrp|^QOSMax/.test(reason)) return "a limit of your account or QOS is reached";
    return "Slurm's reason";
  }

  /** Slurm's job state to the dashboard's six groups. */
  function groupOfSlurm(state) {
    if (!state) return "pending";
    if (/^(RUNNING|COMPLETING|CONFIGURING|RESIZING|SIGNALING|STAGE_OUT)/.test(state)) return "running";
    if (/^PENDING/.test(state)) return "queued";
    if (/^(FAILED|TIMEOUT|OUT_OF_MEMORY|NODE_FAIL|BOOT_FAIL|DEADLINE|CANCELLED)/.test(state)) return "failed";
    if (/^COMPLETED/.test(state)) return "done";
    return "pending";
  }

  /** "in 3 h", "in 40 min", "now": a time ahead. */
  function fmtIn(t, now) {
    const d = P.parseTime(t);
    if (!d) return null;
    const s = (d.getTime() - (now || Date.now())) / 1000;
    if (s <= 60) return "due";
    return "in " + P.fmtDur(s);
  }

  function jobsOf(group) {
    return [].concat(...group.plans.map((p) => [].concat(...p.arrays.map((a) => a.jobs))));
  }
  function countStates(jobs) {
    const n = { running: 0, pending: 0, other: 0 };
    jobs.forEach((j) => {
      const g = groupOfSlurm(j.state);
      if (g === "running") n.running++;
      else if (/^PENDING/.test(j.state)) n.pending++;
      else n.other++;
    });
    return n;
  }
  function reasonsOf(jobs) {
    const n = {};
    jobs.forEach((j) => {
      if (/^PENDING/.test(j.state) && j.reason && j.reason !== "None") n[j.reason] = (n[j.reason] || 0) + 1;
    });
    return Object.keys(n).sort().map((k) => ({ reason: k, n: n[k] }));
  }
  function Counts({ jobs }) {
    const c = countStates(jobs);
    return html`<span class="qcounts">
      <span><i class="sdot running"></i><b>${c.running}</b> running</span>
      <span><i class="sdot queued"></i><b>${c.pending}</b> pending</span>
      ${c.other ? html`<span><b>${c.other}</b> other</span>` : null}
    </span>`;
  }
  function Reasons({ jobs, now }) {
    const rs = reasonsOf(jobs);
    if (!rs.length) return null;
    return html`<span class="chiprow">${rs.map((r) => html`<span class="tag reason" key=${r.reason} data-reason=${r.reason}
      title=${reasonText(r.reason)}><span class="k">${r.reason}</span>${r.n > 1 ? " ×" + r.n : ""}</span>`)}</span>`;
  }

  /** Slurm's own state word with the dashboard's dot for its group. */
  function SlurmState({ state }) {
    const g = groupOfSlurm(state);
    return html`<span class=${"status " + g}><i class=${"sdot " + g}></i><span class="label mono">${state}</span></span>`;
  }

  function JobTable({ jobs, now }) {
    return html`<div class="tblwrap"><table class="tbl jobs">
      <thead><tr><th>Job</th><th>State</th><th>Pending reason</th><th>Elapsed / limit</th><th>Node</th><th>Estimated start</th></tr></thead>
      <tbody>${jobs.map((j) => html`<tr key=${j.job_id} data-job=${j.job_id} data-state=${j.state}>
        <td class="nowrap"><${P.IdChip} id=${j.job_id} n=${16} />${j.name ? html`<div class="faint mini">${j.name}</div>` : null}</td>
        <td class="nowrap"><${SlurmState} state=${j.state} /></td>
        <td>${j.reason && j.reason !== "None"
          ? html`<span class="tag reason" data-reason=${j.reason}><span class="k">${j.reason}</span></span> <span class="faint">${reasonText(j.reason)}</span>`
          : html`<span class="faint">–</span>`}</td>
        <td class="nowrap">${j.elapsed_seconds !== null && j.elapsed_seconds !== undefined
          ? html`<${P.UseBar} used=${j.elapsed_seconds} alloc=${j.limit_seconds} fmt=${P.fmtDur} width=${80} />`
          : html`<span class="faint">limit ${j.limit_seconds ? P.fmtDur(j.limit_seconds) : "–"}</span>`}</td>
        <td class="nowrap">${j.node || html`<span class="faint">–</span>`}</td>
        <td class="nowrap">${j.start_estimate ? html`${P.fmtTime(j.start_estimate)} <span class="faint">${fmtIn(j.start_estimate, now)}</span>` : html`<span class="faint">–</span>`}</td>
      </tr>`)}</tbody>
    </table></div>`;
  }

  function ArrayRows({ pid, plan, arr, now }) {
    const jobs = arr.jobs;
    const c = countStates(jobs);
    const longest = jobs.reduce((m, j) => (j.elapsed_seconds > m ? j.elapsed_seconds : m), 0);
    const starts = jobs.map((j) => j.start_estimate).filter(Boolean).sort();
    return html`<details class="qarray" open=${jobs.length <= 10} data-array=${arr.array || ""} data-testid="queue-array">
      <summary>
        <b>${arr.array || "no array"}</b>
        ${arr.array_job_id ? html`<span class="faint mono">${arr.array_job_id}</span>` : null}
        <${Counts} jobs=${jobs} />
        <${Reasons} jobs=${jobs} now=${now} />
        ${longest ? html`<span class="faint">longest running ${P.fmtDur(longest)}</span>` : null}
        ${starts.length ? html`<span class="faint">first estimated start ${P.fmtTime(starts[0])} (${fmtIn(starts[0], now)})</span>` : null}
      </summary>
      <${JobTable} jobs=${jobs} now=${now} />
    </details>`;
  }

  function PlanBlock({ pid, g, plan, now }) {
    const jobs = [].concat(...plan.arrays.map((a) => a.jobs));
    return html`<div class="qplan" data-plan=${plan.plan || ""}>
      <div class="qplan-head">
        ${plan.plan
          ? html`<a href=${SD.app.toHash({ view: "project", pid: g.project, page: "plans", rest: [plan.plan] })} data-testid="plan-link"><b>${plan.plan}</b></a>`
          : html`<b class="muted">not from a simmgr plan</b>`}
        <${Counts} jobs=${jobs} />
      </div>
      ${plan.arrays.map((arr, i) => html`<${ArrayRows} key=${(arr.array || "") + i} pid=${pid} plan=${plan} arr=${arr} now=${now} />`)}
    </div>`;
  }

  function ProjectBlock({ g, now }) {
    const jobs = jobsOf(g);
    const title = g.project ? html`<a href=${SD.app.toHash({ view: "project", pid: g.project, page: "tree" })}>${g.title || g.project}</a>` : html`<span>${g.title}</span>`;
    return html`<details class=${"card qgroup" + (g.closed ? " closed" : "")} open=${!g.closed} data-project=${g.project || ""} data-testid="queue-group">
      <summary>
        <span class="qtitle">${title}</span>
        <${Counts} jobs=${jobs} />
        <${Reasons} jobs=${jobs} now=${now} />
        ${g.closed ? html`<span class="tag" title="Jobs that belong to no listed project are shown as one closed group">closed group</span>` : null}
      </summary>
      <div class="qbody">
        ${g.plans.map((p, i) => html`<${PlanBlock} key=${(p.plan || "") + i} pid=${g.project} g=${g} plan=${p} now=${now} />`)}
      </div>
    </details>`;
  }

  function Tile({ label, value, sub, title, testid }) {
    return html`<div class="tile" title=${title || ""} data-testid=${testid}><span class="v">${value}</span><span class="l">${label}</span>${sub ? html`<span class="faint mini">${sub}</span>` : null}</div>`;
  }

  /** The queue, across projects (pid null) or for one project. */
  function QueueView({ pid, version }) {
    const [tick, setTick] = useState(0);
    const now = P.useNow(10000);
    useEffect(() => {
      if (!D.can("poll")) return;
      const t = setInterval(() => {
        if (!document.hidden) setTick((x) => x + 1);
      }, 30000);
      return () => clearInterval(t);
    }, []);
    const r = D.useApi(() => D.api.queue(), [version, tick]);
    if (r.error) return html`<${P.ErrorBox} error=${r.error} />`;
    if (!r.data) return html`<${P.Loading} />`;
    const q = r.data;
    const all = q.groups || [];
    const groups = pid ? all.filter((g) => g.project === pid) : all;
    const fs = q.fairshare;
    const mine = pid ? [].concat(...groups.map(jobsOf)) : null;
    const c = mine ? countStates(mine) : { running: q.totals.running, pending: q.totals.pending };
    return html`<div data-testid="queue-page">
      ${!q.available
        ? html`<div class="note" data-testid="slurm-unavailable">Slurm could not be asked (no <code>squeue</code> here, or it failed), so nothing below is current.</div>`
        : null}
      <div class="tiles card">
        <${Tile} label=${pid ? "running here" : "running"} value=${P.fmtInt(c.running)} testid="tile-running" />
        <${Tile} label=${pid ? "pending here" : "pending"} value=${P.fmtInt(c.pending)} testid="tile-pending" />
        ${pid ? html`<${Tile} label="all your running / pending" value=${q.totals.running + " / " + q.totals.pending} />` : null}
        <${Tile} label="fairshare" testid="tile-fairshare" value=${fs && fs.value !== null && fs.value !== undefined ? Number(fs.value).toFixed(3) : "–"}
          sub=${fs && fs.as_of ? "sshare " + P.fmtAgo(fs.as_of, now) : "not available"} title="sshare -U: your fair-share factor, 1 is best, 0 is worst" />
        <div class="tiles-note faint">
          <div>Slurm asked ${P.fmtAgo(q.as_of, now)}</div>
          <div>${q.starts_as_of ? "start estimates " + P.fmtAgo(q.starts_as_of, now) : ""}</div>
        </div>
      </div>
      ${groups.length === 0
        ? html`<div class="card placeholder" data-testid="queue-empty"><h2>Nothing in the queue</h2>${pid ? "None of your jobs belongs to this project right now." : "You have no jobs in the queue right now."}</div>`
        : groups.map((g) => html`<${ProjectBlock} key=${g.project || "other"} g=${g} now=${now} />`)}
      ${pid && all.some((g) => g.project !== pid && jobsOf(g).length)
        ? html`<div class="faint" style=${{ marginTop: "10px" }}>Jobs of other projects and other jobs are on the <a href="#/queue">queue of all projects</a>.</div>`
        : null}
    </div>`;
  }

  function QueueProject({ a, version }) {
    return html`<div style=${{ marginTop: "14px" }}><${QueueView} pid=${a.pid} version=${version} /></div>`;
  }
  function QueueAll({ version }) {
    return html`<div><div class="page-title"><h1>Queue</h1><span class="muted">your jobs on Slurm, by project</span></div>
      <${QueueView} pid=${null} version=${version} /></div>`;
  }

  SD.pages = SD.pages || {};
  SD.pages.queue = QueueProject;
  SD.pages.queue_all = QueueAll;
  SD.queue = { groupOfSlurm, reasonText, fmtIn };
})();
