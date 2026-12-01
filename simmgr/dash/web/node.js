/* node.js: the side panel beside the tree (design 3.4 to 3.6). A study (L3), a node (L4), and
 * an attempt with its logs (L5, L6). The deepest selection in the address is shown; the panel's
 * back control and the breadcrumb return to the shallower ones.
 */
(function () {
  "use strict";
  const SD = (window.SD = window.SD || {});
  const { h, Fragment } = preact;
  const { useState, useEffect, useMemo } = preactHooks;
  const html = htm.bind(h);
  const P = SD.parts;
  const D = SD.data;
  const go = (...x) => SD.app.go(...x);

  /** "#2" for an attempt id of the form <node>_a2, for the breadcrumb. */
  function attemptLabel(a) {
    if (!a.attempt) return null;
    const m = /_a(\d+)$/.exec(a.attempt);
    return m ? "#" + m[1] : P.short(a.attempt);
  }

  function SidePanel({ a, summary, version }) {
    let body;
    if (a.attempt) body = html`<${AttemptPanel} a=${a} version=${version} />`;
    else if (a.node) body = html`<${NodePanel} a=${a} version=${version} />`;
    else if (a.study) body = html`<${StudyPanel} a=${a} summary=${summary} version=${version} />`;
    return html`<aside class="panel" data-testid="panel" aria-label="detail">${body}</aside>`;
  }

  function Head({ kicker, title, id, back, backLabel }) {
    return html`<div class="panel-head">
      ${back ? html`<button class="iconbtn" title=${backLabel} aria-label=${backLabel} onClick=${back} data-testid="panel-back"><${P.Icon} name="chevronLeft" /></button>` : null}
      <h2><span class="kicker">${kicker}</span><span class="mono" title=${id}>${title}</span>${id ? html`<${P.Copy} text=${id} label=${kicker + " id"} />` : null}</h2>
      <div class="panel-nav">
        <button class="iconbtn" title="Close (Esc)" aria-label="Close panel" data-testid="panel-close"
          onClick=${() => go({ study: null, node: null, attempt: null, log: null })}><${P.Icon} name="close" /></button>
      </div>
    </div>`;
  }

  function Commands({ commands }) {
    if (!commands || !commands.length) return html`<div class="faint">Nothing to do here.</div>`;
    return html`<div>
      ${commands.map((c) => html`<div>
        <${P.Cmd} label=${c.label} cmd=${c.command} warning=${c.warning} />
        ${c.note ? html`<div class="faint" style=${{ fontSize: "12px", marginTop: "-2px" }}>${c.note}</div>` : null}
      </div>`)}
      <div class="faint" style=${{ fontSize: "11.5px", marginTop: "6px" }}>Version 1 runs nothing; copy a command and run it yourself.</div>
    </div>`;
  }

  function Tags({ obj, links }) {
    const e = Object.entries(obj || {});
    if (!e.length) return html`<span class="faint">none</span>`;
    return html`<span class="chiprow">${e.map(([k, v]) => {
      const t = links && links["label." + k];
      const val = v === null ? "(none)" : Array.isArray(v) ? v.join(", ") : String(v);
      return html`<span class="tag"><span class="k">${k}</span>${t && v !== null ? html`<a href=${t.replace("{value}", encodeURIComponent(String(v)))} target="_blank" rel="noopener">${val}</a>` : val}</span>`;
    })}</span>`;
  }

  /* ---------------- L3: a study ---------------- */

  function StudyPanel({ a, summary, version }) {
    const r = D.useApi(() => D.api.study(a.pid, a.study), [a.pid, a.study, version]);
    const head = html`<${Head} kicker="Study" title=${P.short(a.study, 16)} id=${a.study} />`;
    if (r.error) return html`${head}<div class="panel-body"><${P.ErrorBox} error=${r.error} /></div>`;
    if (!r.data) return html`${head}<div class="panel-body"><${P.Loading} /></div>`;
    const d = r.data,
      s = d.study;
    const nodes = d.nodes.map((n) => ({ id: n.node, kind: n.kind, status: n.status }));
    const edges = (d.edges || []).map((e) => [e.parent, e.child]);
    return html`${head}<div class="panel-body" data-testid="study-panel">
      <${P.Section} title="What it is">
        <dl class="kv">
          <dt>sheet</dt><dd>${s.sheet ? s.sheet.name : "–"} ${s.sheet ? html`<span class="faint mono">${P.short(s.sheet.id)}</span>` : null}</dd>
          <dt>set</dt><dd class="mono">${s.set || "–"}</dd>
          <dt>labels</dt><dd><${Tags} obj=${s.labels} links=${summary && summary.link_templates} /></dd>
          <dt>axes</dt><dd><${Tags} obj=${s.axes} /></dd>
          <dt>replicates</dt><dd><${Tags} obj=${s.replicates} /></dd>
          <dt>spec digest</dt><dd><${P.IdChip} id=${s.spec_digest} n=${16} /></dd>
          <dt>created</dt><dd>${P.fmtTime(s.created_at)}</dd>
        </dl>
        <div style=${{ marginTop: "12px" }}><${P.StatusBar} counts=${d.counts} width=${380} height=${10} /></div>
      </${P.Section}>
      <${P.Section} title="Nodes" count=${d.nodes.length}>
        <${P.MiniGraph} nodes=${nodes} edges=${edges} onPick=${(id) => go({ node: id, attempt: null, log: null })} />
        <table class="tbl" style=${{ marginTop: "12px" }}>
          <thead><tr><th>node</th><th>role</th><th>status</th><th class="num">other studies</th></tr></thead>
          <tbody>${d.nodes.map((n) => html`<tr class="click" data-node=${n.node} onClick=${() => go({ node: n.node, attempt: null, log: null })}>
            <td class="mono">${P.short(n.node, 12)}</td><td>${n.role || n.kind}</td>
            <td><${P.Status} status=${n.status} group=${n.state} live=${n.live} /></td>
            <td class="num">${n.other_studies ? html`<span class="badge tag" title="shared with other studies">${n.other_studies}</span>` : html`<span class="faint">0</span>`}</td>
          </tr>`)}</tbody>
        </table>
      </${P.Section}>
      <${P.Section} title="Records">
        <dl class="kv">
          <dt>records</dt><dd>${d.records && d.records.n_records !== null ? P.fmtInt(d.records.n_records) : html`<span class="faint">not yet</span>`}</dd>
          <dt>error rows</dt><dd>${d.records && d.records.n_errors ? html`<span class="status failed"><span class="label">${P.fmtInt(d.records.n_errors)}</span></span>` : d.records && d.records.n_errors === 0 ? "0" : html`<span class="faint">–</span>`}</dd>
        </dl>
      </${P.Section}>
      <${P.Section} title="What to type"><${Commands} commands=${d.commands} /></${P.Section}>
    </div>`;
  }

  /* ---------------- L4: a node ---------------- */

  function NodePanel({ a, version }) {
    const r = D.useApi(() => D.api.node(a.pid, a.node), [a.pid, a.node, version]);
    const back = a.study ? () => go({ node: null, attempt: null, log: null }) : null;
    const head = html`<${Head} kicker="Node" title=${P.short(a.node, 16)} id=${a.node} back=${back} backLabel="Back to the study" />`;
    if (r.error) return html`${head}<div class="panel-body"><${P.ErrorBox} error=${r.error} /></div>`;
    if (!r.data) return html`${head}<div class="panel-body"><${P.Loading} /></div>`;
    const d = r.data,
      n = d.node;
    const pick = (id) => go({ node: id, attempt: null, log: null });
    const gNodes = [{ id: n.node, kind: n.kind, status: n.status }]
      .concat(d.parents.map((p) => ({ id: p.node, kind: p.kind, status: p.status })))
      .concat(d.children.map((c) => ({ id: c.node, kind: c.kind, status: c.status })));
    const gEdges = d.parents.map((p) => [p.node, n.node]).concat(d.children.map((c) => [n.node, c.node]));
    const spans = (d.attempts || []).slice().reverse().map((t) => ({
      submit: t.submitted_at, start: t.started_at, end: t.ended_at, status: t.status, label: "#" + t.attempt,
    }));
    const events = (d.timeline || []).filter((e) => e.source !== "attempt").map((e) => ({
      time: e.time, event: e.event, attempt: (/_a(\d+)$/.exec(e.attempt_id || "") || [])[1],
      detail: e.detail && Object.keys(e.detail).length ? Object.entries(e.detail).map(([k, v]) => k + " " + v).join(", ") : null,
    }));
    return html`${head}<div class="panel-body" data-testid="node-panel">
      <div class=${"explain " + n.state} data-testid="explain">
        <div style=${{ display: "flex", alignItems: "center", gap: "10px", marginBottom: "3px" }}>
          <${P.Status} status=${n.status} group=${n.state} live=${n.live} />
          <span class="faint">${n.kind}</span>
        </div>
        <div>${d.explain ? (n.live && n.live_note ? d.explain.text.replace(/\s*\[live: [^\]]*\]\s*$/, "") : d.explain.text) : ""}</div>
        ${d.explain && d.explain.refs && d.explain.refs.length
          ? html`<div class="chiprow" style=${{ marginTop: "6px" }}>${d.explain.refs.map((x) => html`<a class="tag" href="javascript:void 0" onClick=${() => pick(x.node)}>
              <i class=${"sdot " + x.state}></i>${x.kind} <span class="mono">${P.short(x.node)}</span></a>`)}</div>`
          : null}
        ${n.live && n.live_note ? html`<div class="faint" style=${{ marginTop: "4px" }}><i class="live-dot"></i> ${n.live_note}</div>` : null}
      </div>

      <${P.Section} title="Attempts" count=${(d.attempts || []).length} id="attempts">
        ${(d.attempts || []).length
          ? html`<div class="tblwrap"><table class="tbl" data-testid="attempts">
              <thead><tr><th>#</th><th>status</th><th>job</th><th>time</th><th>memory</th><th>exit</th><th>verdict</th></tr></thead>
              <tbody>${d.attempts.map((t) => html`<${AttemptRow} t=${t} onOpen=${() => go({ attempt: t.attempt_id, log: null })} />`)}</tbody>
            </table></div>`
          : html`<div class="faint">No attempt yet.</div>`}
      </${P.Section}>

      <${P.Section} title="Timeline">
        <${P.Timeline} events=${events} spans=${spans} />
      </${P.Section}>

      <${P.Section} title="Neighbors" count=${d.parents.length + d.children.length}>
        <${P.MiniGraph} nodes=${gNodes} edges=${gEdges} me=${n.node} onPick=${pick} />
        <div style=${{ marginTop: "10px" }}>
          <span class="muted">Used by ${d.studies.total} stud${d.studies.total === 1 ? "y" : "ies"}:</span>
          <span class="chiprow" style=${{ display: "inline-flex", marginLeft: "6px" }}>
            ${d.studies.items.map((s) => html`<a class="tag" href="javascript:void 0" onClick=${() => go({ study: s.study, node: null, attempt: null, log: null })}>
              <span class="mono">${P.short(s.study)}</span><span class="k" title=${(s.sheet || "") + (s.set ? " · " + s.set : "")}>${/^[0-9a-f]{20,}$/.test(s.set || "") ? s.sheet : s.set || s.sheet}</span></a>`)}
            ${d.studies.total > d.studies.items.length ? html`<span class="faint">+${d.studies.total - d.studies.items.length}</span>` : null}
          </span>
        </div>
      </${P.Section}>

      <${P.Section} title="Result" open=${!!d.result}>
        ${d.result
          ? html`<dl class="kv">
              ${d.result.summary ? Object.entries(d.result.summary).map(([k, v]) => html`<dt>${k.replace(/^n_/, "")}</dt><dd class="num" style=${{ textAlign: "left" }}>${typeof v === "number" ? P.fmtInt(v) : String(v)}</dd>`) : null}
              <dt>built</dt><dd>${P.fmtTime(d.result.created_at)}${d.result.elapsed_seconds ? html` <span class="faint">in ${P.fmtDur(d.result.elapsed_seconds)}</span>` : null}</dd>
              <dt>versions</dt><dd class="mono">${d.result.tool || ""} ${d.result.tool_version || ""}${d.result.simmgr_version ? " · simmgr " + d.result.simmgr_version : ""}</dd>
              <dt>files</dt><dd class="files">${(d.result.files || []).map((f) => html`<div>${f.path} <span class="faint">${P.fmtBytes(f.size)}</span></div>`)}</dd>
            </dl>`
          : html`<div class="faint">No artifact yet.</div>`}
      </${P.Section}>

      <${P.Section} title="Identity">
        <dl class="kv">
          <dt>node</dt><dd><${P.IdChip} id=${n.node} n=${32} /></dd>
          ${n.digest && n.digest !== n.node ? html`<dt>digest</dt><dd><${P.IdChip} id=${n.digest} n=${16} /></dd>` : null}
          <dt>kind</dt><dd>${n.kind}</dd>
          <dt>tool</dt><dd class="mono">${n.tool}</dd>
          <dt>schema</dt><dd class="mono">${n.schema || "–"}</dd>
          <dt>behavior</dt><dd>${n.behavior !== null && n.behavior !== undefined ? n.behavior : "–"}</dd>
          <dt>tool version</dt><dd class="mono">${n.tool_version || html`<span class="faint">not built</span>`}</dd>
          <dt>first seen</dt><dd>${P.fmtTime(n.first_seen_at)}</dd>
          <dt>updated</dt><dd>${P.fmtTime(n.updated_at)}</dd>
          ${d.claim ? html`<dt>claim</dt><dd>${typeof d.claim === "string" ? d.claim : JSON.stringify(d.claim)}</dd>` : null}
        </dl>
      </${P.Section}>

      <${P.Section} title="Spec" open=${false}>
        <${P.SpecTree} spec=${d.spec} axisPaths=${d.axis_paths} />
      </${P.Section}>

      <${P.Section} title="What to type"><${Commands} commands=${d.commands} /></${P.Section}>
    </div>`;
  }

  function AttemptRow({ t, onOpen, sel }) {
    const al = t.allocated || {},
      u = t.used || {};
    return html`<tr class=${"click" + (sel ? " sel" : "")} data-attempt=${t.attempt_id} onClick=${onOpen}>
      <td class="num">${t.attempt}</td>
      <td><${P.Status} status=${t.status} group=${t.state} live=${t.live} /></td>
      <td class="mono" style=${{ fontSize: "11.5px" }}>${t.slurm_job_id ? t.slurm_job_id + (t.slurm_array_task_id ? "_" + t.slurm_array_task_id : "") : "–"}</td>
      <td><${P.UseBar} used=${u.elapsed_seconds} alloc=${al.time_minutes ? al.time_minutes * 60 : null} fmt=${P.fmtDur} width=${44} /></td>
      <td><${P.UseBar} used=${u.max_rss_gb} alloc=${al.ram_gb} fmt=${P.fmtGB} width=${44} /></td>
      <td class="mono">${t.exit_code !== null && t.exit_code !== undefined ? t.exit_code : "–"}</td>
      <td>${t.verdict ? html`<span class="tag">${t.verdict}</span>` : html`<span class="faint">–</span>`}</td>
    </tr>`;
  }

  /* ---------------- L5 and L6: an attempt and its logs ---------------- */

  function AttemptPanel({ a, version }) {
    const r = D.useApi(() => D.api.attempt(a.pid, a.attempt), [a.pid, a.attempt, version]);
    const back = () => go({ attempt: null, log: null });
    const head = html`<${Head} kicker="Attempt" title=${(attemptLabel(a) || "") + " of " + P.short(a.node || "", 10)} id=${a.attempt}
      back=${a.node ? back : null} backLabel="Back to the node" />`;
    if (r.error) return html`${head}<div class="panel-body"><${P.ErrorBox} error=${r.error} /></div>`;
    if (!r.data) return html`${head}<div class="panel-body"><${P.Loading} /></div>`;
    const d = r.data,
      t = d.attempt,
      al = t.allocated || {},
      u = t.used || {};
    const streams = (d.streams || []).filter((s) => s.available !== false);
    // open the stream most likely to say what happened: for a failure the error file, else the
    // group log, else the output; an empty file is passed over when another has something in it
    const order = t.state === "failed" ? ["err", "group", "out"] : ["out", "group", "err"];
    const has = (name, nonEmpty) => streams.some((s) => s.stream === name && (!nonEmpty || s.size === undefined || s.size === null || s.size > 0));
    const dflt = order.find((n) => has(n, true)) || order.find((n) => has(n, false)) || "group";
    const stream = a.log || dflt;
    const others = (d.group_members || []).filter((m) => m.node !== t.node);
    return html`${head}<div class="panel-body" data-testid="attempt-panel">
      <div class=${"explain " + t.state}>
        <div style=${{ display: "flex", alignItems: "center", gap: "10px", flexWrap: "wrap" }}>
          <${P.Status} status=${t.status} group=${t.state} live=${t.live} />
          ${t.exit_code !== null && t.exit_code !== undefined ? html`<span>exit <b class="mono">${t.exit_code}</b></span>` : null}
          ${t.exit_reason ? html`<span class="mono">${t.exit_reason}</span>` : null}
          ${t.verdict ? html`<span class="tag">verdict: ${t.verdict}</span>` : null}
        </div>
        ${t.live && t.live_note ? html`<div class="faint" style=${{ marginTop: "4px" }}><i class="live-dot"></i> ${t.live_note}</div>` : null}
      </div>
      <${P.Section} title="Where and how much">
        <dl class="kv">
          <dt>node</dt><dd><a href="javascript:void 0" onClick=${back} class="mono">${P.short(t.node, 16)}</a> <span class="faint">${t.kind}</span></dd>
          <dt>plan</dt><dd class="mono">${t.plan || "–"} · wave ${t.wave ?? "–"} · ${t.array || "–"} · ${t.group_id || "–"}</dd>
          <dt>Slurm job</dt><dd>${t.slurm_job_id ? html`<${P.IdChip} id=${t.slurm_job_id + (t.slurm_array_task_id ? "_" + t.slurm_array_task_id : "")} n=${24} />` : "–"}</dd>
          <dt>time</dt><dd><${P.UseBar} used=${u.elapsed_seconds} alloc=${al.time_minutes ? al.time_minutes * 60 : null} fmt=${P.fmtDur} width=${120} /></dd>
          <dt>memory</dt><dd><${P.UseBar} used=${u.max_rss_gb} alloc=${al.ram_gb} fmt=${P.fmtGB} width=${120} />
            ${u.max_rss_trusted === false && u.max_rss_gb !== null && u.max_rss_gb !== undefined
              ? html` <span class="tag" title="Slurm's figure for a task shorter than twice its sampling interval: not a measurement, and not used for peaks or suggestions">not trusted</span>`
              : u.max_rss_source && u.max_rss_source !== "unavailable"
              ? html` <span class="tag" title=${u.max_rss_source === "group_peak" ? "the peak of the whole group: an upper bound, not a measurement of this node" : "measured by " + u.max_rss_source}>from ${u.max_rss_source}</span>`
              : u.max_rss_gb === null || u.max_rss_gb === undefined ? html` <span class="faint" title="neither the worker nor Slurm recorded a peak for this attempt (yet)">not measured</span>` : null}</dd>
          <dt>CPUs</dt><dd>${al.cpus ?? "–"}</dd>
          <dt>submitted</dt><dd>${P.fmtTime(t.submitted_at)}</dd>
          <dt>started</dt><dd>${P.fmtTime(t.started_at)}</dd>
          <dt>ended</dt><dd>${P.fmtTime(t.ended_at)}</dd>
        </dl>
      </${P.Section}>
      <${P.Section} title="Logs" id="logs">
        ${others.length
          ? html`<div class="note">The array task's output belongs to its whole group of ${others.length + 1} nodes; the others are
              ${others.map((m, i) => html`${i ? ", " : " "}<a href="javascript:void 0" onClick=${() => go({ node: m.node, attempt: m.attempt_id, log: null })} class="mono">${P.short(m.node)}</a>`)}.</div>`
          : null}
        <div class="logbar">
          <div class="seg-ctl" role="tablist" aria-label="log stream">
            ${["err", "out", "group"].map((sname) => {
              const s = (d.streams || []).find((x) => x.stream === sname);
              const ok = sname === "group" ? (d.group_log && d.group_log.length) || (s && s.available) : s && s.available;
              return html`<button role="tab" aria-pressed=${stream === sname} disabled=${!ok} data-stream=${sname}
                onClick=${() => go({ log: sname })}>${{ err: "stderr", out: "stdout", group: "group log" }[sname]}${s && s.size ? html` <span class="faint">${P.fmtBytes(s.size)}</span>` : null}</button>`;
            })}
          </div>
        </div>
        ${D.can("logs") ? html`<${LogView} a=${a} attempt=${d} stream=${stream} version=${version} />` : html`<div class="faint">Logs are not part of a static export.</div>`}
      </${P.Section}>
      ${d.assessment
        ? html`<${P.Section} title="Assessment">
            <dl class="kv">${Object.entries(d.assessment).map(([k, v]) => html`<dt>${k.replace(/_/g, " ")}</dt><dd class="mono">${String(v)}</dd>`)}</dl>
          </${P.Section}>`
        : null}
      <${P.Section} title="What to type"><${Commands} commands=${d.commands} /></${P.Section}>
    </div>`;
  }

  function LogView({ a, attempt, stream, version }) {
    const [q, setQ] = useState("");
    const [only, setOnly] = useState(false);
    // the stream shown is part of the view, so it goes in the address (without a history entry)
    useEffect(() => {
      if (!a.log && stream) go({ log: stream }, { replace: true });
    }, [a.log, stream]);
    const isGroup = stream === "group" && attempt.group_log && attempt.group_log.length;
    const r = D.useApi(() => (isGroup ? null : D.api.log(a.pid, a.attempt, stream, 200)), [a.pid, a.attempt, stream, version]);
    let lines, meta;
    if (isGroup) {
      lines = attempt.group_log.map((e) => {
        const { event, timestamp, ...rest } = e;
        return (timestamp ? P.fmtTime(timestamp) + "  " : "") + event + "  " + Object.entries(rest).map(([k, v]) => k + "=" + v).join(" ");
      });
      const s = (attempt.streams || []).find((x) => x.stream === "group");
      meta = { path: s && s.path, truncated: false };
    } else {
      if (r.error) return html`<${P.ErrorBox} error=${r.error} />`;
      if (!r.data) return html`<${P.Loading} />`;
      lines = r.data.lines || [];
      meta = r.data;
    }
    const needle = q.trim().toLowerCase();
    const hits = needle ? lines.filter((l) => l.toLowerCase().includes(needle)).length : 0;
    const mark = (l) => {
      if (!needle) return l;
      const out = [];
      let i = 0;
      const low = l.toLowerCase();
      for (;;) {
        const j = low.indexOf(needle, i);
        if (j < 0) break;
        out.push(l.slice(i, j), html`<mark>${l.slice(j, j + needle.length)}</mark>`);
        i = j + needle.length;
      }
      out.push(l.slice(i));
      return out;
    };
    const errLike = /error|traceback|killed|oom|exception/i;
    return html`<div data-testid="log">
      <div class="logbar">
        <input type="search" placeholder="search this log" value=${q} onInput=${(e) => setQ(e.target.value)} aria-label="search the log" style=${{ flex: 1 }} />
        ${needle ? html`<span class="faint">${hits} line${hits === 1 ? "" : "s"}</span>
          <label class="faint"><input type="checkbox" checked=${only} onChange=${(e) => setOnly(e.target.checked)} /> only these</label>` : null}
      </div>
      <div class="faint mono" style=${{ fontSize: "11px", marginBottom: "4px" }}>
        ${meta.path || ""}${meta.truncated ? " · last " + lines.length + " lines" : ""}
        ${meta.path ? html`<${P.Copy} text=${meta.path} label="log path" />` : null}
      </div>
      <div class="log" data-testid="log-lines">${lines.length
        ? lines.map((l, i) => (only && needle && !l.toLowerCase().includes(needle) ? null
            : html`<span class=${"ln" + (errLike.test(l) ? " err" : "") + (needle && l.toLowerCase().includes(needle) ? " hit" : "")}><span class="no">${i + 1}</span>${mark(l)}</span>`))
        : html`<span class="ln faint">(empty)</span>`}</div>
    </div>`;
  }

  SD.node = { SidePanel, attemptLabel };
})();
