/* plans.js: the Plans page (design 4.3).
 *
 * #/p/<pid>/plans                      the list of plans
 * #/p/<pid>/plans/<plan>               one plan as lanes by wave: an array is a card with one square
 *                                      per array task, its request, longest time against the limit,
 *                                      largest peak against the request, what it waits on, its pending
 *                                      reason; the plan's skipped nodes and sbatch script are closed
 * #/p/<pid>/plans/<plan>/<array>       the same, with that array opened to its groups and node attempts
 * #/p/<pid>/plans/<plan>/<array>/<group>   and one group marked
 *
 * Read-only: where the old dashboard had buttons, this page shows commands to copy (design 6).
 */
(function () {
  "use strict";
  const SD = (window.SD = window.SD || {});
  const { h, Fragment } = preact;
  const { useState, useEffect, useRef } = preactHooks;
  const html = htm.bind(h);
  const P = SD.parts;
  const D = SD.data;
  const go = (...x) => SD.app.go(...x);

  /** The address of the plans page, optionally opened to a plan, an array and a group. */
  function planHref(pid, rest) {
    return SD.app.toHash({ view: "project", pid, page: "plans", rest: (rest || []).filter(Boolean) });
  }

  /** Request text of an array: "30 m · 4 GB · 1 CPU". */
  function fmtRequest(r) {
    const parts = [];
    parts.push(r.time_minutes === null || r.time_minutes === undefined ? "–" : P.fmtDur(r.time_minutes * 60));
    parts.push(P.fmtGB(r.ram_gb));
    parts.push((r.cpus === null || r.cpus === undefined ? "–" : r.cpus) + " CPU" + (r.cpus === 1 ? "" : "s"));
    return parts.join(" · ");
  }

  /** The flags of a plan as small tags; false, empty and unset flags say nothing. */
  function flagTags(flags) {
    const out = [];
    Object.keys(flags || {}).forEach((k) => {
      const v = flags[k];
      if (v === null || v === undefined || v === false) return;
      if (Array.isArray(v) && !v.length) return;
      const name = k.replace(/_/g, "-");
      out.push({ k: name, v: v === true ? null : Array.isArray(v) ? v.join(", ") : String(v) });
    });
    return out;
  }
  function Flags({ flags }) {
    const tags = flagTags(flags);
    if (!tags.length) return html`<span class="faint">none</span>`;
    return html`<span class="chiprow">${tags.map((t) => html`<span class="tag" key=${t.k}>${t.v === null ? t.k : html`<span class="k">${t.k}</span> ${t.v}`}</span>`)}</span>`;
  }

  /** Overlay and registry states in one line: "3 COMPLETED, 1 RUNNING". */
  function tally(items) {
    const n = {};
    items.forEach((x) => x && (n[x] = (n[x] || 0) + 1));
    return Object.keys(n).sort().map((k) => n[k] + " " + k);
  }

  /* ---------------- the list of plans ---------------- */

  function PlanList({ pid, version }) {
    const r = D.useApi(() => D.api.plans(pid), [pid, version]);
    if (r.error) return html`<${P.ErrorBox} error=${r.error} />`;
    if (!r.data) return html`<${P.Loading} />`;
    const plans = r.data.plans || [];
    if (!plans.length) return html`<div class="card placeholder"><h2>No plans yet</h2>Plans appear here once <code>simmgr plan</code> has written one.</div>`;
    return html`<div class="card tblwrap" data-testid="plans-list">
      <table class="tbl plans">
        <thead><tr>
          <th>Plan</th><th>Status</th><th>Selection</th><th class="num">Nodes</th><th class="num">Groups</th><th class="num">Arrays</th>
          <th>Progress</th><th>CPU hours</th><th>Flags</th>
        </tr></thead>
        <tbody>${plans.map((p) => html`<tr class="click" key=${p.plan_id} data-plan=${p.plan_id}
            onClick=${() => go({ page: "plans", rest: [p.plan_id] })}>
          <td class="nowrap"><a href=${planHref(pid, [p.plan_id])} onClick=${(e) => e.stopPropagation()}><b>${p.plan_id}</b></a>
            <div class="faint" title=${p.created_at || ""}>${p.created_at ? P.fmtTime(p.created_at) : "–"}</div></td>
          <td class="nowrap"><span class="tag">${p.status}</span></td>
          <td class="sel-cell"><code class="clip" title=${p.selection || ""}>${p.selection_text || p.selection || "all"}</code>
            ${p.resource_model_id ? html`<div class="faint">model ${p.resource_model_id}</div>` : null}</td>
          <td class="num">${P.fmtInt(p.nodes)}</td>
          <td class="num">${P.fmtInt(p.groups)}</td>
          <td class="num">${P.fmtInt(p.arrays)}${p.waves && p.waves.length ? html`<div class="faint" title="arrays in each wave">${p.waves.join(" + ")}</div>` : null}</td>
          <td><${P.StatusBar} counts=${p.counts} width=${170} height=${9} title=${p.plan_id} live=${p.live} />
            <div class="faint mini">${P.GROUPS.filter((g) => p.counts[g]).map((g) => p.counts[g] + " " + g).join(" · ") || "no nodes"}${p.live ? html` · <i class="live-dot"></i> ${p.live} live` : null}</div></td>
          <td class="nowrap"><${P.UseBar} used=${p.cpu_hours_used} alloc=${p.cpu_hours_allocated} fmt=${P.fmtCpuH} width=${70} /></td>
          <td><${Flags} flags=${p.flags} /></td>
        </tr>`)}</tbody>
      </table>
    </div>`;
  }

  /* ---------------- one plan ---------------- */

  /** One square per array task. A click opens the array to its groups and marks that group. */
  function TaskSquares({ tasks, onPick, focus }) {
    const MAX = 400;
    return html`<span class="squares tsqs" role="img" aria-label=${tasks.length + " array tasks"} data-testid="task-squares">
      ${tasks.slice(0, MAX).map((t) => {
        const label = "task " + t.index + " · " + t.group_id + " · " + t.nodes + " node" + (t.nodes === 1 ? "" : "s") + (t.slurm_state ? " · Slurm " + t.slurm_state : "");
        return html`<i class=${"sq tsq " + t.state + (t.live ? " live" : "") + (focus === t.group_id ? " focus" : "")} key=${t.index}
          data-index=${t.index} data-state=${t.state} data-group=${t.group_id} role="button" tabindex="0" aria-label=${label}
          onClick=${() => onPick && onPick(t)} onKeyDown=${(e) => (e.key === "Enter" && onPick ? onPick(t) : null)}
          onMouseMove=${(e) => P.showTip(e, html`<span class="status"><i class=${"sdot " + t.state}></i>${label}${t.live ? " · live" : ""}</span>`)}
          onMouseLeave=${P.hideTip}></i>`;
      })}
      ${tasks.length > MAX ? html`<span class="faint" style=${{ fontSize: "11px", marginLeft: "4px" }}>+${tasks.length - MAX}</span>` : null}
    </span>`;
  }

  function ArrayCard({ pid, planId, arr, open, onToggle, onPick, focus, arrayIds }) {
    const tasks = arr.task_states || [];
    const slurmTally = tally(tasks.map((t) => t.slurm_state));
    const sub = arr.submission || {};
    const waits = arr.depends_on || [];
    const jobs = arr.depends_on_jobs || [];
    const sacct = arr.slurm_job_id ? "sacct -j " + arr.slurm_job_id + " --format=JobID%18,State,Elapsed,TimeLimit,MaxRSS,ReqMem,NodeList" : null;
    const hasLive = tasks.some((t) => t.live);
    return html`<article class=${"acard" + (open ? " open" : "")} id=${"array-" + arr.array_id} data-array=${arr.array_id} data-testid="array-card">
      <header>
        <b class="aname">${arr.array_id}</b>
        ${arr.slurm_job_id ? html`<span class="faint">job</span> <${P.IdChip} id=${arr.slurm_job_id} n=${12} />` : html`<span class="tag">not submitted</span>`}
        ${sub.status && sub.status !== "submitted" ? html`<span class="tag bad" title=${sub.error || ""}>${sub.status}</span>` : null}
        ${hasLive ? html`<i class="live-dot" title="some tasks are live: from Slurm and the logs, not yet collected"></i>` : null}
      </header>
      <div class="req" data-testid="array-request">${fmtRequest(arr.request || {})}</div>
      <div class="sqrow"><${TaskSquares} tasks=${tasks} onPick=${onPick} focus=${focus} />
        <span class="faint mini">${arr.tasks} task${arr.tasks === 1 ? "" : "s"}, ${P.fmtInt(arr.counts.total)} node${arr.counts.total === 1 ? "" : "s"}</span></div>
      <div class="meters">
        <div><span class="mk">longest</span><${P.UseBar} used=${arr.longest_elapsed_seconds} alloc=${arr.limit_seconds} fmt=${P.fmtDur} width=${90} /></div>
        <div><span class="mk">peak memory</span><${P.UseBar} used=${arr.largest_peak_gb} alloc=${(arr.request || {}).ram_gb} fmt=${P.fmtGB} width=${90} /></div>
      </div>
      ${waits.length || jobs.length
        ? html`<div class="waits" data-testid="waits"><span class="mk">waits on</span>
            ${waits.map((w) => html`<a class="dep" key=${w} href=${"#array-" + w} data-dep=${w}
              onClick=${(e) => { e.preventDefault(); const el = document.getElementById("array-" + w); if (el) { el.scrollIntoView({ block: "center" }); el.classList.add("flash"); setTimeout(() => el.classList.remove("flash"), 1200); } }}>${w}</a>`)}
            ${jobs.map((j) => html`<span class="dep job" key=${j} data-dep-job=${j} title="a job outside this plan">job ${j}</span>`)}
          </div>`
        : html`<div class="waits"><span class="mk">waits on</span><span class="faint">nothing</span></div>`}
      ${arr.pending_reason ? html`<div class="waits"><span class="mk">pending</span><span class="tag">${arr.pending_reason}</span></div>` : null}
      ${slurmTally.length ? html`<div class="waits"><span class="mk">Slurm</span><span class="faint">${slurmTally.join(", ")}</span></div>` : null}
      <footer>
        <button class="btn small" aria-expanded=${open} data-testid="open-array" onClick=${onToggle}>${open ? "Close groups" : "Open groups"}</button>
        ${sacct ? html`<${P.Copy} text=${sacct} label="the sacct command for this array" />` : null}
      </footer>
    </article>`;
  }

  /** An array opened: one row per node attempt, the group's facts on its first row. */
  function ArrayGroups({ pid, planId, arrayId, focusGroup, version }) {
    const r = D.useApi(() => D.api.planArray(pid, planId, arrayId), [pid, planId, arrayId, version]);
    const [only, setOnly] = useState("all");
    const hostRef = useRef(null);
    useEffect(() => {
      if (!focusGroup || !hostRef.current) return;
      const el = hostRef.current.querySelector('tr[data-group="' + focusGroup + '"]');
      if (el) el.scrollIntoView({ block: "center" });
    }, [focusGroup, r.data]);
    if (r.error) return html`<div class="agroups"><${P.ErrorBox} error=${r.error} /></div>`;
    if (!r.data) return html`<div class="agroups"><${P.Loading} /></div>`;
    const groups = (r.data.groups || []).filter((g) => only === "all" || g.state !== "done");
    const open = (at) => SD.app.toHash({ view: "project", pid, page: "tree", node: at.node, attempt: at.attempt_id });
    return html`<div class="agroups" ref=${hostRef} data-testid="array-groups" data-array=${arrayId}>
      <div class="agroups-head">
        <b>${arrayId}</b> <span class="muted">${r.data.groups.length} groups</span>
        <span class="seg-ctl" style=${{ marginLeft: "auto" }}>
          <button aria-pressed=${only === "all"} onClick=${() => setOnly("all")}>All</button>
          <button aria-pressed=${only === "notdone"} onClick=${() => setOnly("notdone")}>Not done</button>
        </span>
        <button class="iconbtn" aria-label="Close" title="Close the groups" onClick=${() => go({ page: "plans", rest: [planId] })}><${P.Icon} name="close" /></button>
      </div>
      <div class="tblwrap"><table class="tbl groups">
        <thead><tr><th class="num">Task</th><th>Group</th><th>Node</th><th>Kind</th><th>Status</th><th class="num">Elapsed</th><th>Peak memory</th><th>Exit</th><th></th></tr></thead>
        <tbody>${groups.length === 0 ? html`<tr><td colspan="9" class="faint">Every group is done.</td></tr>` : null}
          ${groups.map((g) => (g.attempts.length ? g.attempts : [null]).map((at, i) => html`<tr key=${g.group_id + (at ? at.attempt_id : "")}
            data-group=${g.group_id} data-state=${g.state} class=${(i === 0 ? "gfirst" : "") + (focusGroup === g.group_id ? " focus" : "")}>
            <td class="num">${i === 0 ? g.index : ""}</td>
            <td class="nowrap">${i === 0 ? html`<span class="mono">${g.group_id}</span>${g.slurm_state ? html` <span class="faint">${g.slurm_state}</span>` : null}${g.live ? html` <i class="live-dot" title="live: not yet collected"></i>` : null}` : ""}</td>
            ${at
              ? html`<td class="nowrap"><a href=${open(at)} title=${at.node} data-testid="node-link"><span class="mono">${P.short(at.node, 12)}</span></a></td>
                <td>${at.kind}</td>
                <td><${P.Status} status=${at.status} group=${at.state} live=${at.live} /></td>
                <td class="num">${at.used && at.used.elapsed_seconds !== null ? P.fmtDur(at.used.elapsed_seconds) : "–"}</td>
                <td><${P.UseBar} used=${at.used ? at.used.max_rss_gb : null} alloc=${at.allocated ? at.allocated.ram_gb : null} fmt=${P.fmtGB} width=${60} /></td>
                <td class="faint">${at.exit_reason || (at.exit_code === null || at.exit_code === undefined ? "" : "exit " + at.exit_code)}</td>
                <td><a href=${SD.app.toHash({ view: "project", pid, page: "tree", node: at.node, attempt: at.attempt_id, log: "err" })} class="faint">logs</a></td>`
              : html`<td colspan="7" class="faint">no attempts recorded</td>`}
          </tr>`))}
        </tbody>
      </table></div>
    </div>`;
  }

  function PlanDetail({ pid, planId, arrayId, groupId, summary, version }) {
    const r = D.useApi(() => D.api.plan(pid, planId), [pid, planId, version]);
    if (r.error) return html`<${P.ErrorBox} error=${r.error} />`;
    if (!r.data) return html`<${P.Loading} />`;
    const d = r.data;
    const p = d.plan;
    const arrayIds = [].concat(...d.waves.map((w) => w.arrays.map((a) => a.array_id)));
    const jobIds = [].concat(...d.waves.map((w) => w.arrays.map((a) => a.slurm_job_id))).filter(Boolean);
    const commands = [];
    const collect = summary && summary.data && (summary.data.commands || []).find((c) => /collect/i.test(c.label));
    if (collect) commands.push({ label: "Update the registry from Slurm and the logs", cmd: collect.command });
    if (jobIds.length) commands.push({ label: "What Slurm records for this plan's jobs", cmd: "sacct -j " + jobIds.join(",") + " --format=JobID%18,JobName%28,State,Elapsed,TimeLimit,MaxRSS,ReqMem" });
    const toggle = (a) => go({ page: "plans", rest: arrayId === a.array_id ? [planId] : [planId, a.array_id] });
    const pick = (a) => (t) => go({ page: "plans", rest: [planId, a.array_id, t.group_id] });
    const waveOf = (w) => w.arrays.reduce((n, a) => n + (a.tasks || 0), 0);
    return html`<div data-testid="plan-detail" data-plan=${p.plan_id}>
      <section class="card phead plan-head">
        <div style=${{ display: "flex", alignItems: "baseline", gap: "12px", flexWrap: "wrap" }}>
          <a href=${planHref(pid)} class="muted" data-testid="all-plans">All plans</a>
          <h1>${p.plan_id}</h1><span class="tag">${p.status}</span>
          <span class="faint">${p.submitted_at ? "submitted " + P.fmtTime(p.submitted_at) : p.created_at ? "created " + P.fmtTime(p.created_at) : ""}</span>
        </div>
        <div class="bigbar"><${P.StatusBar} counts=${p.counts} fluid=${true} width=${900} height=${12} title=${p.plan_id} live=${p.live} /></div>
        <${P.Legend} counts=${p.counts} />
        <dl class="kv" style=${{ marginTop: "12px" }}>
          <dt>Selection</dt><dd><code title=${p.selection || ""}>${p.selection_text || p.selection || "all"}</code></dd>
          <dt>Resource model</dt><dd>${p.resource_model_id || "–"}</dd>
          <dt>Size</dt><dd>${P.fmtInt(p.nodes)} nodes · ${P.fmtInt(p.groups)} groups · ${P.fmtInt(p.arrays)} arrays in ${d.waves.length} wave${d.waves.length === 1 ? "" : "s"}</dd>
          <dt>CPU hours</dt><dd><${P.UseBar} used=${p.cpu_hours_used} alloc=${p.cpu_hours_allocated} fmt=${P.fmtCpuH} width=${110} /> <span class="faint">used / allocated</span></dd>
          <dt>Flags</dt><dd><${Flags} flags=${p.flags} /></dd>
        </dl>
      </section>
      <div class="lanes" data-testid="lanes">
        ${d.waves.map((w) => html`<section class="lane" key=${w.wave} data-wave=${w.wave} data-testid="lane">
          <div class="lane-label"><b>Wave ${w.wave}</b><span class="faint">${w.arrays.length} array${w.arrays.length === 1 ? "" : "s"} · ${waveOf(w)} tasks</span>${w.wave > 0 ? html`<span class="faint mini">waits for wave ${w.wave - 1}</span>` : null}</div>
          <div class="lane-body">
            <div class="lane-cards">${w.arrays.map((a) => html`<${ArrayCard} key=${a.array_id} pid=${pid} planId=${planId} arr=${a} arrayIds=${arrayIds}
              open=${arrayId === a.array_id} onToggle=${() => toggle(a)} onPick=${pick(a)} focus=${arrayId === a.array_id ? groupId : null} />`)}</div>
            ${w.arrays.some((a) => a.array_id === arrayId)
              ? html`<${ArrayGroups} pid=${pid} planId=${planId} arrayId=${arrayId} focusGroup=${groupId} version=${version} />`
              : null}
          </div>
        </section>`)}
      </div>
      ${arrayId && !arrayIds.includes(arrayId) ? html`<${P.ErrorBox} error=${{ message: "This plan has no array " + arrayId + "." }} />` : null}
      <div class="card pad" style=${{ marginTop: "14px" }}>
        <${P.Section} title="Skipped nodes" count=${d.skipped.length} open=${false}>
          ${d.skipped.length
            ? html`<div class="tblwrap"><table class="tbl" data-testid="skipped"><thead><tr><th>Node</th><th>Kind</th><th>Reason</th></tr></thead>
                <tbody>${d.skipped.map((s) => html`<tr key=${s.node}><td><${P.IdChip} id=${s.node} n=${14} /></td><td>${s.kind}</td><td>${s.reason}</td></tr>`)}</tbody></table></div>`
            : html`<span class="faint">The plan skipped no nodes.</span>`}
        </${P.Section}>
        <${P.Section} title="sbatch commands" open=${false}>
          ${d.sbatch_commands
            ? html`<div class="logbar"><${P.Copy} text=${d.sbatch_commands} label="the whole script" /><span class="faint">The script <code>simmgr submit</code> runs. Nothing here submits anything.</span></div>
                <pre class="log" data-testid="sbatch">${d.sbatch_commands}</pre>`
            : html`<span class="faint">No sbatch script was saved with this plan.</span>`}
        </${P.Section}>
        <${P.Section} title="Commands to copy" open=${false}>
          ${commands.length ? commands.map((c) => html`<${P.Cmd} key=${c.cmd} label=${c.label} cmd=${c.cmd} />`) : html`<span class="faint">None.</span>`}
        </${P.Section}>
      </div>
    </div>`;
  }

  /* ---------------- the page ---------------- */

  function PlansPage({ a, summary, version }) {
    const rest = a.rest || [];
    return html`<div class="plans-page" data-testid="plans-page" style=${{ marginTop: "14px" }}>
      ${rest[0]
        ? html`<${PlanDetail} pid=${a.pid} planId=${rest[0]} arrayId=${rest[1] || null} groupId=${rest[2] || null} summary=${summary} version=${version} />`
        : html`<${PlanList} pid=${a.pid} version=${version} />`}
    </div>`;
  }

  SD.pages = SD.pages || {};
  SD.pages.plans = PlansPage;
  SD.plans = { planHref, fmtRequest, flagTags };
})();
