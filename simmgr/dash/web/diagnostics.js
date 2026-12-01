/* diagnostics.js: the problems, resources and results pages (design 4.1, 4.5, 4.6).
 *
 *   SD.pages.problems       #/p/<pid>/problems     one project's problems
 *   SD.pages.problems_all   #/problems             the problems of every project
 *   SD.pages.resources      #/p/<pid>/resources    were the allocations right, and what to ask for next
 *   SD.pages.results        #/p/<pid>/results      records and error rows, and the tools' panels
 *
 * Every number comes from the API (`problems`, `resources`, `results`); the page only draws. Version 1
 * runs nothing: each problem shows the command to copy. Styles are in diagnostics.css.
 */
(function () {
  "use strict";
  const SD = (window.SD = window.SD || {});
  const { h, Fragment } = preact;
  const { useState, useMemo } = preactHooks;
  const html = htm.bind(h);
  const P = SD.parts;
  const D = SD.data;
  SD.pages = SD.pages || {};

  const P_ROUTE = (pid) => "/api/p/" + encodeURIComponent(pid);
  const treeHref = (a, patch) =>
    SD.app.toHash(Object.assign({ view: "project", pid: a.pid, page: "tree", by: null, unit: null, path: [], open: [], where: "", quick: [], sort: null }, patch));
  const nodeHref = (pid, node) => SD.app.toHash({ view: "project", pid, page: "tree", node });
  const pagetitle = (title, sub) => html`<div class="page-title" style=${{ marginTop: "18px" }}><h2 class="diag-h">${title}</h2>${sub ? html`<span class="muted">${sub}</span>` : null}</div>`;

  /* ====================================================================================
   * Problems
   * ==================================================================================== */

  const SEVERITY_ORDER = { error: 0, warning: 1, info: 2 };
  const SEVERITY_DOT = { error: "failed", warning: "blocked", info: "queued" };
  const NODES_SHOWN = 12;

  function ProblemCard({ p, projectLink, pid }) {
    const [all, setAll] = useState(false);
    const shown = all ? p.nodes : p.nodes.slice(0, NODES_SHOWN);
    const where = p.where;
    return html`<article class="card prob" data-testid="problem" data-code=${p.code} data-project=${p.project} data-severity=${p.severity}>
      <header>
        <span class=${"sev " + p.severity} title=${p.severity}><i class=${"sdot " + SEVERITY_DOT[p.severity]}></i>${p.severity}</span>
        <h3>${p.title}</h3>
        <span class="count num" title="how many">${P.fmtInt(p.count)}</span>
        ${projectLink ? html`<a class="tag" href=${SD.app.toHash({ view: "project", pid: p.project, page: "tree" })}>${p.project}</a>` : null}
        <span class="grow"></span>
        ${where
          ? html`<a class="btn small" data-testid="open-in-tree" href=${SD.app.toHash({ view: "project", pid: p.project, page: "tree", where })}
              title=${"Open the tree filtered to: " + where}>Open in the tree</a>`
          : null}
      </header>
      <p class="detail">${p.detail}</p>
      ${p.evidence ? html`<div class="evidence mono">${p.evidence}</div>` : null}
      ${p.nodes.length
        ? html`<div class="nodes" data-testid="problem-nodes">
            ${shown.map((n) => html`<a class="idlink" href=${nodeHref(p.project, n)} title=${"open this node, " + n}>${p.names && p.names[n] ? html`${p.names[n]} ` : null}<span class="mono faint">${P.short(n, 10)}</span></a>`)}
            ${p.nodes.length > shown.length ? html`<button class="linkbtn" onClick=${() => setAll(true)}>${p.nodes.length - shown.length} more</button>` : null}
            ${p.count > p.nodes.length ? html`<span class="faint">(${P.fmtInt(p.count)} in all; the first ${p.nodes.length} are named)</span>` : null}
          </div>`
        : null}
      ${p.command
        ? html`<${P.Cmd} label=${p.command.label + (p.command.note ? " (" + p.command.note + ")" : "")} cmd=${p.command.command} warning=${p.command.warning} />`
        : html`<div class="nocmd faint">Nothing to type: ${p.code === "at_ceiling" || p.code === "time_capped" ? "raise the limit or change the node." : "see the details above."}</div>`}
    </article>`;
  }

  function ProblemsList({ data, projectLink, pid }) {
    const [off, setOff] = useState({});
    const rows = (data.problems || []).slice().sort((x, y) => SEVERITY_ORDER[x.severity] - SEVERITY_ORDER[y.severity] || y.count - x.count);
    const codes = useMemo(() => {
      const m = new Map();
      rows.forEach((r) => m.set(r.code, (m.get(r.code) || 0) + r.count));
      return Array.from(m.entries());
    }, [data]);
    const total = rows.reduce((s, r) => s + (r.severity === "info" ? 0 : r.count), 0);
    const shown = rows.filter((r) => !off[r.code]);
    if (!rows.length)
      return html`<div class="card empty" data-testid="no-problems"><${P.Icon} name="check" size=${20} /><div><b>Nothing needs a decision.</b></div>
        <div class="muted">No failures, stale claims, capped requests or sidecar errors${projectLink ? " in any listed project" : " in this project"}.</div></div>`;
    return html`<div data-testid="problems-list">
      <div class="diag-bar">
        <span><b class="num">${P.fmtInt(total)}</b> to look at${rows.some((r) => r.severity === "info") ? html` <span class="faint">(not counting notes)</span>` : null}</span>
        <span class="chiprow" role="group" aria-label="problem types">
          ${codes.map(([c, n]) => html`<button class="qf" data-code-filter=${c} aria-pressed=${!off[c]} onClick=${() => setOff(Object.assign({}, off, { [c]: !off[c] }))}>${c.replace(/_/g, " ")} <span class="faint">${P.fmtInt(n)}</span></button>`)}
        </span>
      </div>
      <div class="prob-list">${shown.map((p, i) => html`<${ProblemCard} key=${p.project + p.code + i + (p.where || "")} p=${p} projectLink=${projectLink} pid=${pid} />`)}</div>
    </div>`;
  }

  function ProblemsPage({ a, version }) {
    const r = D.useApi(() => D.get(P_ROUTE(a.pid) + "/problems"), [a.pid, version]);
    return html`<div data-testid="problems-page">
      ${pagetitle("Problems", "things that need a decision, and what to type")}
      ${r.error ? html`<${P.ErrorBox} error=${r.error} />` : !r.data ? html`<${P.Loading} />` : html`<${ProblemsList} data=${r.data} pid=${a.pid} />`}
    </div>`;
  }
  function ProblemsAll({ version }) {
    const r = D.useApi(() => D.get("/api/problems"), [version]);
    return html`<div data-testid="problems-page">
      <div class="page-title"><h1>Problems</h1><span class="muted">across every listed project</span></div>
      ${r.error ? html`<${P.ErrorBox} error=${r.error} />` : !r.data ? html`<${P.Loading} />` : html`<${ProblemsList} data=${r.data} projectLink=${true} />`}
    </div>`;
  }
  SD.pages.problems = ProblemsPage;
  SD.pages.problems_all = ProblemsAll;

  /* ====================================================================================
   * Resources: scatter plots on logarithmic axes
   * ==================================================================================== */

  const KIND_VARS = ["var(--k1)", "var(--k2)", "var(--k3)"];
  const kindColor = (kinds, kind) => {
    const i = kinds.indexOf(kind);
    return i >= 0 && i < KIND_VARS.length ? KIND_VARS[i] : "var(--kx)";
  };
  const MAX_POINTS = 2500;
  const SMALL_SAMPLE = 20; // as in simmgr/dash/resources.py: fewer observations, the maximum is used

  function logTicks(lo, hi) {
    const out = [];
    for (let e = Math.floor(Math.log10(lo)); e <= Math.ceil(Math.log10(hi)); e++) out.push(Math.pow(10, e));
    return out;
  }
  const tickText = (v) => (v >= 1000 ? P.fmtInt(v) : String(Number(v.toPrecision(3))));

  /** One scatter: predicted (x) against observed (y), log axes, the line of equality, and the
   * allocation as a short dash at the same x. Filled marker: a measured figure; hollow: a group peak,
   * an upper bound for one node. A ring marks an attempt whose verdict is a failure or a tight fit. */
  function Scatter({ title, unit, points, kinds, hidden, xkey, ykey, akey, skey, onPick, id }) {
    const W = 520, H = 400, m = { l: 52, r: 14, t: 12, b: 42 };
    const iw = W - m.l - m.r, ih = H - m.t - m.b;
    const plotted = points.filter((p) => p[xkey] > 0 && p[ykey] > 0 && !hidden[p.kind]);
    const missing = points.filter((p) => !hidden[p.kind] && !(p[xkey] > 0 && p[ykey] > 0)).length;
    const vals = [];
    plotted.forEach((p) => {
      vals.push(p[xkey], p[ykey]);
      if (p[akey] > 0) vals.push(p[akey]);
    });
    if (!vals.length)
      return html`<div class="scatter-empty card" data-testid=${id}><b>${title}</b><div class="muted">No attempt has both a prediction and an observation${missing ? " (" + missing + " have neither)" : ""}.</div></div>`;
    let lo = Math.min.apply(null, vals) / 1.4, hi = Math.max.apply(null, vals) * 1.4;
    lo = Math.pow(10, Math.floor(Math.log10(lo)));
    hi = Math.pow(10, Math.ceil(Math.log10(hi)));
    if (hi / lo < 10) hi = lo * 10;
    const L0 = Math.log(lo), L1 = Math.log(hi);
    const X = (v) => m.l + ((Math.log(v) - L0) / (L1 - L0)) * iw;
    const Y = (v) => m.t + ih - ((Math.log(v) - L0) / (L1 - L0)) * ih;
    const ticks = logTicks(lo, hi);
    const step = plotted.length > MAX_POINTS ? Math.ceil(plotted.length / MAX_POINTS) : 1;
    const drawn = step > 1 ? plotted.filter((_, i) => i % step === 0) : plotted;
    const ring = (v) => (v === "oom" || v === "timeout" ? "var(--s-failed)" : v === "ram_tight" || v === "time_tight" ? "var(--s-blocked)" : null);
    const tip = (e, p) =>
      P.showTip(e, html`<div>
        <div class="title">${p.kind} <span class="mono faint">${P.short(p.node, 10)}</span></div>
        <div class="row"><span>predicted</span><b class="num">${p[xkey]} ${unit}</b></div>
        <div class="row"><span>observed</span><b class="num">${p[ykey]} ${unit}</b></div>
        <div class="row"><span>allocated</span><b class="num">${p[akey] === null || p[akey] === undefined ? "–" : p[akey] + " " + unit}</b></div>
        ${skey ? html`<div class="row"><span>source</span><b>${p[skey] || "unknown"}${p.max_rss_trusted === false ? " (not trusted: the task was too short for Slurm to sample)" : p[skey] === "group_peak" ? " (upper bound)" : ""}</b></div>` : null}
        <div class="row"><span>verdict</span><b>${p.verdict || "–"}</b></div>
        <div class="row muted"><span>click to open the node</span></div>
      </div>`);
    return html`<figure class="scatter card" data-testid=${id}>
      <figcaption><b>${title}</b> <span class="muted">${plotted.length} attempts${step > 1 ? ", every " + step + "th drawn" : ""}${missing ? "; " + missing + " without a prediction not drawn" : ""}</span></figcaption>
      <svg viewBox=${"0 0 " + W + " " + H} width="100%" role="img" aria-label=${title + ": predicted against observed, logarithmic axes"} style=${{ maxWidth: W + "px", display: "block" }}>
        ${ticks.map((t) => html`<g key=${t}>
          <line class="grid" x1=${m.l} x2=${m.l + iw} y1=${Y(t)} y2=${Y(t)} />
          <line class="grid" y1=${m.t} y2=${m.t + ih} x1=${X(t)} x2=${X(t)} />
          <text class="tick" x=${m.l - 6} y=${Y(t) + 3.5} text-anchor="end">${tickText(t)}</text>
          <text class="tick" x=${X(t)} y=${m.t + ih + 15} text-anchor="middle">${tickText(t)}</text>
        </g>`)}
        <rect class="frame" x=${m.l} y=${m.t} width=${iw} height=${ih} />
        <line class="equality" x1=${X(lo)} y1=${Y(lo)} x2=${X(hi)} y2=${Y(hi)} />
        <text class="tick" x=${X(hi) - 6} y=${Y(hi) + 14} text-anchor="end">observed = predicted</text>
        <text class="axis-title" x=${m.l + iw / 2} y=${H - 6} text-anchor="middle">predicted (${unit})</text>
        <text class="axis-title" transform=${"translate(13," + (m.t + ih / 2) + ") rotate(-90)"} text-anchor="middle">observed (${unit})</text>
        ${drawn.map((p) => (p[akey] > 0 ? html`<line class="alloc" x1=${X(p[xkey]) - 5} x2=${X(p[xkey]) + 5} y1=${Y(p[akey])} y2=${Y(p[akey])} />` : null))}
        ${drawn.map((p) => {
          const untrusted = skey && p.max_rss_trusted === false;
          const c = untrusted ? "var(--ink-3)" : kindColor(kinds, p.kind);
          const hollow = skey && (p[skey] === "group_peak" || untrusted);
          const r = ring(p.verdict);
          return html`<g class="pt" onMouseMove=${(e) => tip(e, p)} onMouseLeave=${P.hideTip} onClick=${() => onPick(p)}>
            <circle cx=${X(p[xkey])} cy=${Y(p[ykey])} r="9" fill="transparent" />
            ${r ? html`<circle cx=${X(p[xkey])} cy=${Y(p[ykey])} r="6.5" fill="none" stroke=${r} stroke-width="2" />` : null}
            <circle cx=${X(p[xkey])} cy=${Y(p[ykey])} r="3.6" fill=${hollow ? "var(--surface)" : c} stroke=${hollow ? c : "var(--surface)"} stroke-width=${hollow ? 1.8 : 1.2} />
          </g>`;
        })}
      </svg>
    </figure>`;
  }

  /* ---------------- the verdicts table ---------------- */

  const VERDICT_ORDER = ["ok", "over_allocated", "ram_tight", "time_tight", "oom", "timeout", "unknown"];
  const VERDICT_DOT = { ok: "done", over_allocated: "queued", ram_tight: "blocked", time_tight: "blocked", oom: "failed", timeout: "failed", unknown: "pending" };
  const VERDICT_HELP = {
    ok: "the allocation fitted",
    over_allocated: "far more was asked for than used",
    ram_tight: "memory use came close to the allocation",
    time_tight: "run time came close to the allocation",
    oom: "killed for memory",
    timeout: "stopped at the time limit",
    unknown: "not finished, or nothing to compare",
  };

  function Verdicts({ data, a }) {
    const names = Array.from(new Set(VERDICT_ORDER.filter((v) => data.verdicts[v]).concat(Object.keys(data.verdicts))));
    const kinds = data.kinds.filter((k) => Object.keys(k.verdicts).length);
    if (!names.length) return html`<div class="muted">The plans have no resource assessment yet (it is written at plan time and filled in by collect).</div>`;
    const link = (where, text) => html`<a href=${treeHref(a, { where })} data-where=${where} title=${"Open the tree filtered to: " + where}>${text}</a>`;
    return html`<div class="tblwrap"><table class="tbl diag-tbl narrow" data-testid="verdicts">
      <thead><tr><th>kind</th>${names.map((v) => html`<th class="num" title=${VERDICT_HELP[v] || ""}><span class="status"><i class=${"sdot " + (VERDICT_DOT[v] || "pending")}></i>${v}</span></th>`)}<th class="num">nodes</th></tr></thead>
      <tbody>
        ${kinds.map(
          (k) => html`<tr data-kind=${k.kind}><td>${k.kind}</td>
            ${names.map((v) => {
              const n = k.verdicts[v] || 0;
              const nodes = (k.verdict_nodes || {})[v] || 0;
              return html`<td class="num" data-verdict=${v}>${n ? link("kind=" + k.kind + " and verdict=" + v, P.fmtInt(n)) : html`<span class="faint">0</span>`}${n && nodes !== n ? html`<span class="faint" title="nodes whose latest attempt has this verdict, which is what the tree shows"> (${nodes} node${nodes === 1 ? "" : "s"})</span>` : null}</td>`;
            })}
            <td class="num">${P.fmtInt(Object.values(k.verdicts).reduce((s, x) => s + x, 0))}</td></tr>`
        )}
        <tr class="totals"><td>all kinds</td>${names.map((v) => html`<td class="num" data-verdict=${v} data-total=${v}>${data.verdicts[v] ? link("verdict=" + v, P.fmtInt(data.verdicts[v])) : html`<span class="faint">0</span>`}</td>`)}
          <td class="num">${P.fmtInt(Object.values(data.verdicts).reduce((s, x) => s + x, 0))}</td></tr>
      </tbody></table></div>`;
  }

  /* ---------------- the next run ---------------- */

  const fmtMin = (x) => (x === null || x === undefined ? "–" : x < 10 ? String(Number(x.toFixed(2))) + " min" : P.fmtDur(x * 60));
  const fmtG = (x) => (x === null || x === undefined ? "–" : (x < 10 ? String(Number(x.toFixed(2))) : P.fmtInt(Math.round(x))) + " GB");

  function NextRun({ data }) {
    const rows = data.kinds.filter((k) => k.suggestion);
    if (!rows.length)
      return html`<div class="muted" data-testid="next-run">No succeeded or failed attempts yet, so there is nothing to suggest.</div>`;
    const stat = (s, which) => {
      const st = s["statistic_" + which], least = s["at_least_" + which];
      const label = st === "failed allocation" ? "the allocation that failed" : st === "max" ? "maximum" : "95th percentile";
      return html`<span class="faint" title=${label}>${st === "failed allocation" ? "floor" : st === "max" ? "max" : "p95"}</span>${least ? html` <span class="atleast" title="at least: an attempt of this kind ran out of this resource">at least</span>` : null}`;
    };
    const warnings = rows.flatMap((k) => k.suggestion.warnings.map((w) => ({ kind: k.kind, w })));
    return html`<div data-testid="next-run">
      <div class="tblwrap"><table class="tbl diag-tbl" data-testid="suggestions">
        <thead><tr><th>kind</th><th class="num" title="succeeded attempts with a time / a memory figure">observed</th>
          <th class="num">time</th><th class="num">memory${""}</th>
          <th class="num" title="what the block holds: a prediction, to which simmgr plan applies the safety factors">block holds</th>
          <th class="num" title="the prediction times the safety factor, rounded as simmgr plan rounds, at most the ceiling">next plan asks for</th></tr></thead>
        <tbody>
          ${rows.map((k) => {
            const s = k.suggestion;
            return html`<tr data-kind=${k.kind}>
              <td>${k.kind}</td>
              <td class="num">${s.n} / ${s.n_ram}${s.n < SMALL_SAMPLE ? html` <span class="faint" title="fewer than 20 observations: the maximum stands in for the 95th percentile">(small)</span>` : null}</td>
              <td class="num">${fmtMin(s.p95_time_minutes)} ${stat(s, "time")}</td>
              <td class="num">${fmtG(s.p95_ram_gb)} ${stat(s, "ram")}${s.ram_upper_bound ? html` <span class="atleast" title="every memory figure is a group peak, an upper bound for one node">upper bound</span>` : null}</td>
              <td class="num mono">${s.time_minutes === null ? "–" : s.time_minutes} min · ${s.ram_gb === null ? "–" : s.ram_gb} GB</td>
              <td class="num">${s.next_time_minutes === null ? "–" : fmtMin(s.next_time_minutes)}${s.capped_time ? html` <span class="atleast">capped</span>` : null} · ${fmtG(s.next_ram_gb)}${s.capped_ram ? html` <span class="atleast">capped</span>` : null}</td>
            </tr>`;
          })}
        </tbody></table></div>
      ${warnings.length ? html`<ul class="warnlist" data-testid="suggestion-warnings">${warnings.map((x) => html`<li><b>${x.kind}</b>: ${x.w}</li>`)}</ul>` : null}
      <p class="muted formula" data-testid="formula">${rows[0].suggestion.formula}.</p>
      ${data.ceiling_notice
        ? html`<div class="note ceiling" data-testid="ceiling-notice"><b>Above your ceiling.</b> ${data.ceiling_notice}
            <${P.Cmd} label="the lines to change in the project config, if you decide to" cmd=${data.ceiling_yaml.trimEnd()} /></div>`
        : html`<div class="note faint" data-testid="ceiling-ok">The project's limits are within your ceiling (${P.fmtDur(data.ceiling.time_minutes * 60)}, ${data.ceiling.ram_gb} GB per job; ${data.ceiling.source}).</div>`}
      <div class="cmd-label">Block to merge into the next run's project config</div>
      <div class="cmd yaml" data-testid="suggested-yaml"><code>${data.suggested_yaml.trimEnd()}</code><${P.Copy} text=${data.suggested_yaml} label="the config block" /></div>
    </div>`;
  }

  /* ---------------- the page ---------------- */

  function ResourcesPage({ a, version }) {
    const r = D.useApi(() => D.get(P_ROUTE(a.pid) + "/resources"), [a.pid, version]);
    const [hidden, setHidden] = useState({});
    if (r.error) return html`<${P.ErrorBox} error=${r.error} />`;
    if (!r.data) return html`<${P.Loading} />`;
    const data = r.data;
    const kinds = data.kinds.map((k) => k.kind);
    const points = data.kinds.flatMap((k) => k.points.map((p) => Object.assign({ kind: k.kind }, p)));
    const pick = (p) => SD.app.go({ view: "project", pid: a.pid, page: "tree", node: p.node, study: null, attempt: null, log: null });
    const withGroupPeaks = points.some((p) => p.max_rss_source === "group_peak");
    const cpu = data.kinds.filter((k) => k.cpu_hours_allocated > 0 || k.cpu_hours_used > 0);
    const cpuAll = cpu.reduce((s, k) => s + k.cpu_hours_allocated, 0);
    return html`<div data-testid="resources-page">
      ${pagetitle("Resources", "were the allocations right, and what should the next run ask for")}
      <section class="card pad diag-sec">
        <h3 class="diag-h3">Verdicts</h3>
        <p class="muted">The resource assessment of the plans: each node once, by its latest attempt that ran. A count opens the tree filtered to those nodes.</p>
        <${Verdicts} data=${data} a=${a} />
        ${Object.keys(data.earlier_verdicts || {}).length
          ? html`<p class="muted" data-testid="earlier-verdicts">Earlier attempts, since retried: ${Object.entries(data.earlier_verdicts).map(([v, n]) => n + " " + v).join(", ")}.</p>`
          : null}
      </section>
      <section class="card pad diag-sec">
        <h3 class="diag-h3">Predicted against observed</h3>
        <div class="diag-bar">
          <span class="chiprow" role="group" aria-label="node kinds" data-testid="kind-legend">
            ${kinds.map((k) => html`<button class="qf kind" data-kind=${k} aria-pressed=${!hidden[k]} onClick=${() => setHidden(Object.assign({}, hidden, { [k]: !hidden[k] }))}><i class="ksw" style=${{ background: kindColor(kinds, k) }}></i>${k}</button>`)}
          </span>
          <span class="legend-note muted">
            <svg width="12" height="12" aria-hidden="true"><circle cx="6" cy="6" r="3.6" fill="var(--ink-2)" /></svg> measured
            <svg width="12" height="12" aria-hidden="true"><circle cx="6" cy="6" r="3.4" fill="var(--surface)" stroke="var(--ink-2)" stroke-width="1.8" /></svg> group peak, an upper bound
            ${data.untrusted_memory ? html`<svg width="12" height="12" aria-hidden="true"><circle cx="6" cy="6" r="3.4" fill="var(--surface)" stroke="var(--ink-3)" stroke-width="1.8" /></svg> not trusted` : null}
            <svg width="14" height="12" aria-hidden="true"><line x1="2" x2="12" y1="6" y2="6" stroke="var(--ink-3)" stroke-width="2" /></svg> allocation
            <svg width="14" height="14" aria-hidden="true"><circle cx="7" cy="7" r="5" fill="none" stroke="var(--s-failed)" stroke-width="2" /></svg> failed
            <svg width="14" height="14" aria-hidden="true"><circle cx="7" cy="7" r="5" fill="none" stroke="var(--s-blocked)" stroke-width="2" /></svg> tight
          </span>
        </div>
        <div class="scatters">
          <${Scatter} id="scatter-time" title="Time" unit="min" points=${points} kinds=${kinds} hidden=${hidden} xkey="predicted_time_minutes" ykey="observed_time_minutes" akey="allocated_time_minutes" onPick=${pick} />
          <${Scatter} id="scatter-memory" title="Memory" unit="GB" points=${points} kinds=${kinds} hidden=${hidden} xkey="predicted_ram_gb" ykey="observed_ram_gb" akey="allocated_ram_gb" skey="max_rss_source" onPick=${pick} />
        </div>
        ${data.untrusted_memory
          ? html`<p class="muted" data-testid="untrusted-note">${P.fmtInt(data.untrusted_memory)} memory figure${data.untrusted_memory === 1 ? " comes" : "s come"} from Slurm for tasks shorter than twice its sampling interval, which Slurm cannot have measured (it reports about a megabyte). They are drawn hollow and gray and are left out of the suggestion below and of every largest peak.</p>`
          : null}
        ${withGroupPeaks ? html`<p class="muted">A group peak is the largest memory of a whole group of nodes run in one job: an upper bound for any one node, not a measurement of it.</p>` : null}
      </section>
      <section class="card pad diag-sec">
        <h3 class="diag-h3">CPU hours, allocated against used</h3>
        ${cpu.length
          ? html`<table class="tbl diag-tbl narrow" data-testid="cpu-hours"><thead><tr><th>kind</th><th>used of allocated</th><th class="num">share of allocated</th></tr></thead><tbody>
            ${cpu.map((k) => html`<tr data-kind=${k.kind}><td>${k.kind}</td><td><${P.UseBar} used=${k.cpu_hours_used} alloc=${k.cpu_hours_allocated} fmt=${P.fmtCpuH} width=${160} /></td>
              <td class="num">${cpuAll ? Math.round((100 * k.cpu_hours_allocated) / cpuAll) + "%" : "–"}</td></tr>`)}
            <tr class="totals"><td>all kinds</td><td><${P.UseBar} used=${cpu.reduce((s, k) => s + k.cpu_hours_used, 0)} alloc=${cpuAll} fmt=${P.fmtCpuH} width=${160} /></td><td class="num">100%</td></tr>
            </tbody></table>`
          : html`<div class="muted">No attempt has run yet.</div>`}
      </section>
      <section class="card pad diag-sec">
        <h3 class="diag-h3">Learned resource models</h3>
        ${data.models.length
          ? html`<table class="tbl diag-tbl narrow" data-testid="models"><thead><tr><th>kind</th><th>model</th><th>fitted</th><th class="num">nodes</th></tr></thead><tbody>
              ${data.models.map((m) => html`<tr><td>${m.kind || "any"}</td><td class="mono">${m.model_id}</td><td>${m.fitted_at ? P.fmtTime(m.fitted_at) : "–"}</td><td class="num">${P.fmtInt(m.n_attempts)}</td></tr>`)}</tbody></table>`
          : html`<div class="muted" data-testid="no-models">No model has been fitted: planning uses the per-kind fallbacks of the project config.</div>`}
      </section>
      <section class="card pad diag-sec">
        <h3 class="diag-h3">What the next run should ask for</h3>
        <${NextRun} data=${data} />
      </section>
    </div>`;
  }
  SD.pages.resources = ResourcesPage;

  /* ====================================================================================
   * Results
   * ==================================================================================== */

  const GROUP_NAMES = new Set(P.GROUPS.concat(["attention"]));
  const safeHref = (u) => (typeof u === "string" && !/^\s*(javascript|data|vbscript):/i.test(u) ? u : null);

  function Cell({ c }) {
    if (c !== null && typeof c === "object") {
      const status = c.status && GROUP_NAMES.has(c.status) ? c.status : null;
      const inner = html`${status ? html`<i class=${"sdot " + status} style=${{ marginRight: "6px" }}></i>` : null}${c.text}`;
      const href = safeHref(c.href);
      if (href && P.isClusterPath(href)) return html`<span title=${href}>${inner}<${P.Copy} text=${href.replace(/^file:\/\//i, "")} label="its path on the cluster" /></span>`;
      return href ? html`<a href=${href} target="_blank" rel="noopener">${inner}</a>` : html`<span>${inner}</span>`;
    }
    return typeof c === "number" ? P.fmtInt(c) : String(c === null || c === undefined ? "" : c);
  }

  /** A panel written by a tool (simmgr.panel/1), drawn as given: tiles, tables, links. */
  function Panel({ panel }) {
    return html`<article class="card pad panel-card" data-testid="panel">
      <header><h3 class="diag-h3" style=${{ margin: 0 }}>${panel.title}</h3>
        <span class="faint">${panel.source ? panel.source : ""}${panel.updated_at ? " · updated " + P.fmtAgo(panel.updated_at) : ""}</span></header>
      ${(panel.tiles || []).length
        ? html`<div class="tiles">${panel.tiles.map((t) => html`<div class="tile" data-status=${t.status || ""}>
            <span class="v">${typeof t.value === "number" ? P.fmtInt(t.value) : t.value}</span>
            <span class="l">${t.status && GROUP_NAMES.has(t.status) ? html`<i class=${"sdot " + t.status}></i> ` : null}${t.label}</span></div>`)}</div>`
        : null}
      ${(panel.tables || []).map(
        (t) => html`<div class="ptable"><div class="cmd-label">${t.title}</div><div class="tblwrap"><table class="tbl diag-tbl"><thead><tr>${(t.columns || []).map((c, i) => html`<th class=${i ? "num" : ""}>${c}</th>`)}</tr></thead>
          <tbody>${(t.rows || []).map((r) => html`<tr>${r.map((c, i) => html`<td class=${i ? "num" : ""}><${Cell} c=${c} /></td>`)}</tr>`)}</tbody></table></div></div>`
      )}
      ${(panel.links || []).length
        ? html`<div class="links">${panel.links.map((l) => html`<${P.ExtLink} href=${l.href} label=${l.label} />`)}</div>`
        : null}
    </article>`;
  }

  function KindTags({ kinds }) {
    return html`<span class="kindtags">${kinds.map((k) => html`<span class="tag" title=${k.done + " of " + k.nodes + " done"}><span class="k">${k.kind}</span> ${k.done}/${k.nodes}${k.n_records !== null ? " · " + P.fmtInt(k.n_records) + " rec" : ""}${k.n_errors ? html` · <b class="errn">${P.fmtInt(k.n_errors)} err</b>` : ""}</span>`)}</span>`;
  }

  function ResultsPage({ a, summary, version }) {
    const s = summary && summary.data;
    const levels = SD.tree && s ? SD.tree.effectiveLevels(a, s).by : a.by || [];
    const by = levels[0] || null;
    const dims = D.useApi(() => D.get(P_ROUTE(a.pid) + "/dimensions"), [a.pid, version]);
    const r = D.useApi(() => (s || a.by ? D.get(P_ROUTE(a.pid) + "/results", { by }) : null), [a.pid, version, by, !!s]);
    if (r.error) return html`<${P.ErrorBox} error=${r.error} />`;
    if (!r.data) return html`<${P.Loading} />`;
    const data = r.data;
    const names = (dims.data && dims.data.dimensions ? dims.data.dimensions : []).map((d) => d.name).filter((n) => n !== "study");
    const change = (e) => SD.app.go({ by: [e.target.value].concat(levels.slice(1).filter((x) => x !== e.target.value)), path: [], open: [] });
    const records = data.kinds.reduce((x, k) => x + (k.n_records || 0), 0);
    const errors = data.kinds.reduce((x, k) => x + (k.n_errors || 0), 0);
    const nodeCols = html`<th class="num">nodes</th><th class="num">done</th><th class="num">records</th><th class="num">error rows</th>`;
    const num = (x) => (x === null || x === undefined ? html`<span class="faint">–</span>` : P.fmtInt(x));
    const err = (x) => (x ? html`<b class="errn">${P.fmtInt(x)}</b>` : num(x));
    return html`<div data-testid="results-page">
      ${pagetitle("Results", "records exported and error rows, from the nodes' summaries")}
      <section class="card pad diag-sec">
        <h3 class="diag-h3">By node kind</h3>
        <table class="tbl diag-tbl narrow" data-testid="results-kinds"><thead><tr><th>kind</th>${nodeCols}</tr></thead><tbody>
          ${data.kinds.map((k) => html`<tr data-kind=${k.kind}><td>${k.kind}</td><td class="num">${P.fmtInt(k.nodes)}</td><td class="num">${P.fmtInt(k.done)}</td><td class="num">${num(k.n_records)}</td><td class="num">${err(k.n_errors)}</td></tr>`)}
          <tr class="totals"><td>all kinds</td><td class="num">${P.fmtInt(data.kinds.reduce((x, k) => x + k.nodes, 0))}</td><td class="num">${P.fmtInt(data.kinds.reduce((x, k) => x + k.done, 0))}</td><td class="num">${P.fmtInt(records)}</td><td class="num">${err(errors)}</td></tr>
        </tbody></table>
        <p class="muted">Only kinds whose summaries carry <code>n_records</code> or <code>n_errors</code> show them; a dash means the kind does not report that.</p>
      </section>
      ${by
        ? html`<section class="card pad diag-sec" data-testid="results-groups-section">
            <h3 class="diag-h3">By group of the tree</h3>
            <div class="diag-bar"><label>Group by <select data-testid="results-by" value=${by} onChange=${change}>
              ${(names.includes(by) ? names : [by].concat(names)).map((n) => html`<option value=${n} selected=${n === by}>${SD.tree ? SD.tree.dimName(n) || n : n}</option>`)}</select></label>
              <span class="muted">the first level of the tree; the filter is not applied here</span></div>
            ${data.groups.length
              ? html`<div class="tblwrap"><table class="tbl diag-tbl" data-testid="results-groups"><thead><tr><th>${SD.tree ? SD.tree.dimName(by) || by : by}</th>${nodeCols}<th>kinds (done/nodes · records)</th></tr></thead><tbody>
                  ${data.groups.map((g) => html`<tr data-key=${P.keyText(g.key)}><td><a href=${treeHref(a, { by: levels, path: [g.key] })}>${P.keyText(g.key)}</a></td>
                    <td class="num">${P.fmtInt(g.nodes)}</td><td class="num">${P.fmtInt(g.done)}</td><td class="num">${num(g.n_records)}</td><td class="num">${err(g.n_errors)}</td><td><${KindTags} kinds=${g.kinds} /></td></tr>`)}
                </tbody></table></div>`
              : html`<div class="muted">No groups.</div>`}
          </section>`
        : null}
      <h3 class="diag-h3" style=${{ margin: "22px 0 8px" }}>Panels from tools</h3>
      ${data.panel_errors.length
        ? html`<div class="note" data-testid="panel-errors">${data.panel_errors.map((e) => html`<div>${e.file}${e.line ? ", line " + e.line : ""}: ${e.message}</div>`)}</div>`
        : null}
      ${data.panels.length
        ? html`<div class="panels" data-testid="panels">${data.panels.map((p, i) => html`<${Panel} key=${i} panel=${p} />`)}</div>`
        : html`<div class="card empty" data-testid="no-panels">No tool has written a panel for this project. A panel is a small <code>simmgr.panel/1</code> file listed in the projects file.</div>`}
    </div>`;
  }
  SD.pages.results = ResultsPage;
})();
