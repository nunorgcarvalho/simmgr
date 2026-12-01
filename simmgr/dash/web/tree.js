/* tree.js: the project page (L1, design 3.2) and the tree (L2, design 3.3).
 *
 * The tree is one table whose rows open into their children. Its levels are chips the user
 * orders, removes and adds; presets are named orders. A row opens in place (the caret) or
 * becomes the root of the view (its focus control, which also extends the breadcrumb). Every
 * level is one request, `tree?by=&unit=&where=&path=`, cached by the data layer.
 */
(function () {
  "use strict";
  const SD = (window.SD = window.SD || {});
  const { h, Fragment } = preact;
  const { useState, useEffect, useRef, useMemo } = preactHooks;
  const html = htm.bind(h);
  const P = SD.parts;
  const D = SD.data;
  const go = (...x) => SD.app.go(...x);

  /* ---------------- hierarchy and filter helpers ---------------- */

  /** The levels and unit in force: the address, else the project's default preset. */
  function effectiveLevels(a, summary) {
    const hs = (summary && summary.hierarchies) || [];
    const dflt = hs.find((x) => x.name === (summary && summary.default_hierarchy)) || hs[0] || { by: ["kind"], unit: "node" };
    if (a.by && a.by.length) {
      const match = hs.find((x) => sameList(x.by, a.by) && x.unit === (a.unit || x.unit));
      return { by: a.by, unit: a.unit || (match ? match.unit : "node"), preset: match ? match.name : null };
    }
    return { by: dflt.by, unit: dflt.unit || "node", preset: dflt.name };
  }
  function sameList(x, y) {
    return x.length === y.length && x.every((v, i) => v === y[i]);
  }

  const QUICK = [
    { id: "failed", label: "failed", term: "status=failed", g: "failed" },
    { id: "running", label: "running", term: "status=running", g: "running" },
    { id: "notdone", label: "not done", term: "status=not_succeeded", g: "pending" },
  ];
  /** The typed expression and the quick filters, joined with "and". */
  function effectiveWhere(a) {
    const parts = [];
    const typed = (a.where || "").trim();
    if (typed) parts.push(/\bor\b/i.test(typed) && (a.quick || []).length ? "(" + typed + ")" : typed);
    QUICK.forEach((q) => {
      if ((a.quick || []).includes(q.id)) parts.push(q.term);
    });
    return parts.join(" and ");
  }

  /** Short names for dimensions, for column headers and row prefixes. */
  function dimName(d) {
    if (!d) return "";
    return d.replace(/^label\./, "").replace(/^replicate\./, "replicate ").replace(/^axis\./, "");
  }

  /* ---------------- L1: the project header ---------------- */

  function ProjectHeader({ a, summary }) {
    if (summary.error) return html`<div class="card pad"><${P.ErrorBox} error=${summary.error} /></div>`;
    const s = summary.data;
    if (!s) return html`<div class="card phead"><div class="skeleton" style=${{ width: "30%", height: "18px" }}></div><div class="skeleton" style=${{ width: "100%", height: "14px", marginTop: "18px" }}></div></div>`;
    const pageLink = (page) => SD.app.toHash({ view: "project", pid: a.pid, page, by: a.by, unit: a.unit });
    const probs = (s.problems && s.problems.count) || 0;
    // the full header is the project page (L1, above the tree); the other pages and the side
    // panels keep one line of it, so that their own content starts near the top
    const compact = !!(a.study || a.node || a.attempt) || (a.page && a.page !== "tree");
    if (compact)
      return html`<section class="card phead compact" data-testid="project-header">
        <div style=${{ display: "flex", alignItems: "baseline", gap: "12px", flexWrap: "wrap" }}>
          <h1>${s.title || s.project}</h1>
          <a href=${pageLink("problems")} class="muted">${probs} problem${probs === 1 ? "" : "s"}</a>
          <span class="faint">${(s.now && s.now.text) || ""}</span>
        </div>
        <div class="bigbar"><${P.StatusBar} counts=${s.counts} fluid=${true} width=${600} height=${10} live=${s.live} /></div>
        <${P.Legend} counts=${s.counts} />
      </section>`;
    return html`<section class="card phead" data-testid="project-header">
      <div style=${{ display: "flex", gap: "16px", alignItems: "flex-start" }}>
        <div style=${{ flex: 1, minWidth: 0 }}>
          <h1>${s.title || s.project}</h1>
          ${s.description ? html`<p class="desc">${s.description}</p>` : null}
          <div class="links">
            ${(s.tasks || []).map((t) => html`<span class="idchip">${t}<${P.Copy} text=${t} label=${t} /></span>`)}
            ${(s.links || []).map((l) => html`<${P.ExtLink} href=${l.href} label=${l.label} />`)}
            <span class="faint mono" title=${s.config || ""}>${s.root}</span>
          </div>
        </div>
        <${ProjectCommands} commands=${s.commands} />
      </div>
      <div class="bigbar">
        <${P.StatusBar} counts=${s.counts} fluid=${true} width=${900} height=${14} title=${(s.studies || 0) + " studies, " + (s.nodes || 0) + " nodes"} live=${s.live} />
      </div>
      <div style=${{ display: "flex", alignItems: "center", gap: "16px", flexWrap: "wrap" }}>
        <${P.Legend} counts=${s.counts} />
        <span class="faint" style=${{ fontSize: "12px" }}>${P.fmtInt(s.studies)} studies · ${P.fmtInt(s.nodes)} nodes${s.live ? html` · <i class="live-dot"></i> ${s.live} live` : null}</span>
      </div>
      <div class="lines">
        <span class="lk">Now</span>
        <span class="lv"><a href=${pageLink("queue")}>${(s.now && s.now.text) || "nothing running"}</a></span>
        <span class="lk">Problems <span class=${"n" + (probs ? "" : " zero")}>${probs}</span></span>
        <span class="lv"><a href=${pageLink("problems")}>${(s.problems && s.problems.text) || "none"}</a></span>
        <span class="lk">Used</span>
        <span class="lv"><a href=${pageLink("resources")}>${(s.used && s.used.text) || "–"}</a></span>
      </div>
      ${s.sidecar_errors && s.sidecar_errors.length
        ? html`<details class="note" style=${{ marginTop: "12px" }}>
            <summary>${s.sidecar_errors.length} problem${s.sidecar_errors.length > 1 ? "s" : ""} in the project's sidecar files; the rest loaded</summary>
            ${s.sidecar_errors.map((e) => html`<div class="mono">${e.file}${e.line ? ":" + e.line : ""}: ${e.message}</div>`)}
          </details>`
        : null}
    </section>`;
  }

  function ProjectCommands({ commands }) {
    const [open, setOpen] = useState(false);
    if (!commands || !commands.length) return null;
    return html`<div class="adder">
      <button class="btn small" onClick=${() => setOpen(!open)} aria-expanded=${open}><${P.Icon} name="terminal" size=${13} /> Commands</button>
      ${open
        ? html`<div class="menu" style=${{ left: "auto", right: 0, width: "520px", padding: "6px 10px" }}>
            ${commands.map((c) => html`<${P.Cmd} label=${c.label} cmd=${c.command} warning=${c.warning} />`)}
            <div class="faint" style=${{ fontSize: "11.5px", margin: "6px 0 2px" }}>Version 1 runs nothing: copy a command and run it yourself.</div>
          </div>`
        : null}
    </div>`;
  }

  /* ---------------- the tree page ---------------- */

  function TreePage({ a, summary, version }) {
    const s = summary.data;
    const dims = D.useApi(() => (a.pid ? D.api.dimensions(a.pid) : null), [a.pid, version]);
    if (!s) return null;
    const lv = effectiveLevels(a, s);
    const where = effectiveWhere(a);
    const q = { by: lv.by, unit: lv.unit, where };
    const setLevels = (by, unit) => go({ by, unit, path: [], open: [], study: null, node: null, attempt: null, log: null });

    return html`<div data-testid="tree-page">
      <div class="treebar">
        <div class="seg-ctl" role="group" aria-label="presets">
          ${(s.hierarchies || []).map(
            (hh) => html`<button aria-pressed=${lv.preset === hh.name} data-preset=${hh.name}
              onClick=${() => setLevels(hh.name === s.default_hierarchy ? null : hh.by, hh.name === s.default_hierarchy ? null : hh.unit)}>${hh.name}</button>`
          )}
          ${lv.preset ? null : html`<button aria-pressed="true" disabled>custom</button>`}
        </div>
        ${D.can("custom_levels")
          ? html`<${LevelChips} by=${lv.by} unit=${lv.unit} dims=${dims.data} onChange=${(by) => setLevels(by, lv.unit)} />`
          : null}
      </div>
      ${D.can("filter") ? html`<${FilterBar} a=${a} dims=${dims.data} />` : null}
      <${Tree} a=${a} q=${q} version=${version} summary=${s} />
    </div>`;
  }

  /* ---------------- level chips ---------------- */

  function LevelChips({ by, unit, dims, onChange }) {
    const [drag, setDrag] = useState(null); // index being dragged
    const [over, setOver] = useState(null); // {i, side}
    const [adding, setAdding] = useState(false);
    const move = (from, to) => {
      if (to < 0 || to >= by.length || from === to) return;
      const next = by.slice();
      const [x] = next.splice(from, 1);
      next.splice(to, 0, x);
      onChange(next);
    };
    const drop = (i, side) => {
      if (drag === null) return;
      let to = side === "after" ? i + 1 : i;
      if (drag < to) to -= 1;
      setDrag(null);
      setOver(null);
      move(drag, to);
    };
    return html`<div class="levels" data-testid="levels">
      <span class="lbl">Levels</span>
      ${by.map((d, i) => html`<${Fragment} key=${d}>
        ${i > 0 ? html`<span class="chev"><${P.Icon} name="chevron" size=${12} /></span>` : null}
        <span class=${"chip" + (drag === i ? " dragging" : "") + (over && over.i === i ? " drop-" + over.side : "")}
          draggable="true" data-level=${d} title="Drag to reorder"
          onDragStart=${(e) => {
            setDrag(i);
            e.dataTransfer.effectAllowed = "move";
            e.dataTransfer.setData("text/plain", d);
          }}
          onDragOver=${(e) => {
            e.preventDefault();
            const r = e.currentTarget.getBoundingClientRect();
            setOver({ i, side: e.clientX < r.left + r.width / 2 ? "before" : "after" });
          }}
          onDragLeave=${() => setOver(null)}
          onDrop=${(e) => {
            e.preventDefault();
            const r = e.currentTarget.getBoundingClientRect();
            drop(i, e.clientX < r.left + r.width / 2 ? "before" : "after");
          }}
          onDragEnd=${() => {
            setDrag(null);
            setOver(null);
          }}>
          <button class="mv" title="Move earlier" aria-label=${"Move " + d + " earlier"} disabled=${i === 0} onClick=${() => move(i, i - 1)}><${P.Icon} name="left" size=${12} /></button>
          <span>${d}</span>
          <button class="mv" title="Move later" aria-label=${"Move " + d + " later"} disabled=${i === by.length - 1} onClick=${() => move(i, i + 1)}><${P.Icon} name="right" size=${12} /></button>
          ${by.length > 1 ? html`<button class="x" title="Remove this level" aria-label=${"Remove " + d} onClick=${() => onChange(by.filter((x) => x !== d))}><${P.Icon} name="x" size=${11} /></button>` : null}
        </span>
      </${Fragment}>`)}
      <span class="adder">
        <button class="btn small" onClick=${() => setAdding(!adding)} aria-expanded=${adding} data-testid="add-level"><${P.Icon} name="plus" size=${12} /> level</button>
        ${adding ? html`<${DimMenu} dims=${dims} unit=${unit} exclude=${by} onPick=${(d) => {
          setAdding(false);
          onChange(by.concat([d]));
        }} onClose=${() => setAdding(false)} />` : null}
      </span>
    </div>`;
  }

  function DimMenu({ dims, unit, exclude, onPick, onClose }) {
    const ref = useRef(null);
    useEffect(() => {
      const on = (e) => {
        if (ref.current && !ref.current.contains(e.target)) onClose();
      };
      const key = (e) => e.key === "Escape" && onClose();
      setTimeout(() => document.addEventListener("click", on), 0);
      document.addEventListener("keydown", key);
      return () => {
        document.removeEventListener("click", on);
        document.removeEventListener("keydown", key);
      };
    }, []);
    if (!dims) return html`<div class="menu" ref=${ref}><${P.Loading} /></div>`;
    const avail = (dims.dimensions || []).filter((d) => !exclude.includes(d.name) && (!d.units || d.units.includes(unit)));
    const fams = [];
    avail.forEach((d) => {
      let f = fams.find((x) => x.name === d.family);
      if (!f) fams.push((f = { name: d.family, items: [] }));
      f.items.push(d);
    });
    return html`<div class="menu" ref=${ref} role="menu">
      ${fams.map((f) => html`<${Fragment} key=${f.name}>
        <div class="grp">${f.name}</div>
        ${f.items.map((d) => html`<button role="menuitem" data-dim=${d.name} onClick=${() => onPick(d.name)}>
          <span>${d.name}</span><span class="faint">${(d.values || []).length}${d.values_truncated ? "+" : ""} values</span></button>`)}
      </${Fragment}>`)}
      ${avail.length === 0 ? html`<div class="faint" style=${{ padding: "8px" }}>Every dimension is in use.</div>` : null}
    </div>`;
  }

  /* ---------------- filter box ---------------- */

  function FilterBar({ a, dims }) {
    const [text, setText] = useState(a.where || "");
    useEffect(() => setText(a.where || ""), [a.where]);
    const apply = (w) => go({ where: w.trim(), path: a.path, open: [], study: a.study, node: a.node });
    const toggle = (id) => {
      const qs = (a.quick || []).includes(id) ? a.quick.filter((x) => x !== id) : (a.quick || []).concat([id]);
      go({ quick: qs, open: [] });
    };
    const fields = useMemo(() => ((dims && dims.dimensions) || []).filter((d) => d.filterable).map((d) => d.name), [dims]);
    return html`<div class="treebar" style=${{ marginTop: "0" }}>
      <div class="quick" role="group" aria-label="quick filters">
        ${QUICK.map((q) => html`<button class="qf" aria-pressed=${(a.quick || []).includes(q.id)} data-quick=${q.id} onClick=${() => toggle(q.id)}>
          <i class=${"sdot " + q.g}></i>${q.label}</button>`)}
      </div>
      <form class="filter" onSubmit=${(e) => {
        e.preventDefault();
        apply(text);
      }}>
        <span class="faint"><${P.Icon} name="search" /></span>
        <input type="text" data-testid="where" list="sd-fields" value=${text} spellcheck="false" aria-label="filter, as simmgr select --where"
          placeholder=${'filter, as in simmgr select --where: label.scenario=rm and status=failed'}
          onInput=${(e) => setText(e.target.value)} />
        <datalist id="sd-fields">${fields.map((f) => html`<option value=${f + "="} />`)}</datalist>
        ${text !== (a.where || "") ? html`<button class="btn small primary" type="submit">Apply</button>` : null}
        ${a.where ? html`<button class="btn small" type="button" onClick=${() => apply("")}>Clear</button>` : null}
      </form>
      <${SelectCopy} a=${a} />
    </div>`;
  }

  /** Copy the current selection as a `simmgr select` command (design 1.2 principle 7). */
  function SelectCopy({ a }) {
    const cmd = SD.tree._lastCommand;
    return html`<button class="btn small" data-testid="copy-select" title=${cmd || "simmgr select"}
      onClick=${() => {
        const c = SD.tree._lastCommand;
        if (c) P.copyText(c);
      }}><${P.Icon} name="copy" size=${13} /> simmgr select</button>`;
  }

  /* ---------------- the tree ---------------- */

  const COLS = [
    { id: "key", label: null, cls: "" },
    { id: "bar", label: "status", cls: "barcell", sort: false },
    { id: "done", label: "done", cls: "num" },
    { id: "running", label: "run", cls: "num c-run" },
    { id: "failed", label: "fail", cls: "num" },
    { id: "time", label: "CPU time", cls: "num c-time" },
    { id: "peak", label: "peak", cls: "num c-peak" },
    { id: "change", label: "last change", cls: "num c-change" },
    { id: "problems", label: "problems", cls: "num" },
  ];
  function sortValue(r, id) {
    const c = r.counts || {};
    switch (id) {
      case "done": return c.done || 0;
      case "running": return c.running || 0;
      case "failed": return c.failed || 0;
      case "time": return r.used_cpu_hours || 0;
      case "peak": return r.peak_rss_gb || 0;
      case "change": return r.last_change || "";
      case "problems": return r.problems || 0;
      default: return r.key === null ? "￿" : typeof r.key === "number" ? r.key : String(r.label || r.key).toLowerCase();
    }
  }
  function sortRows(rows, sort) {
    if (!sort) return rows;
    const desc = sort[0] === "-";
    const id = desc ? sort.slice(1) : sort;
    return rows.slice().sort((x, y) => {
      const u = sortValue(x, id), v = sortValue(y, id);
      const c = typeof u === "number" && typeof v === "number" ? u - v : String(u).localeCompare(String(v), "en", { numeric: true });
      return desc ? -c : c;
    });
  }

  const relKey = (p) => JSON.stringify(p);
  // a row draws one square per child while they fit on one line of the status column (smaller
  // squares above 16), and the stacked bar beyond that, so that every row keeps one height
  const SQUARES_IN_ROW = 24;

  function Tree({ a, q, version, summary }) {
    const zoom = a.path || [];
    const root = D.useApi(() => D.api.tree(a.pid, Object.assign({}, q, { path: zoom })), [a.pid, q.by.join(","), q.unit, q.where, relKey(zoom), version]);
    if (root.data) SD.tree._lastCommand = root.data.command && root.data.command.command;
    const openSet = new Set((a.open || []).map(relKey));
    const levelDim = q.by[zoom.length];
    const sortBy = (id) => {
      const cur = a.sort || "";
      const next = cur === id ? "-" + id : cur === "-" + id ? null : id === "key" ? id : "-" + id;
      go({ sort: next });
    };
    const ctx = { a, q, zoom, openSet, version, summary };
    return html`<div>
      ${zoom.length && root.data ? html`<${HereLine} here=${root.data.here} a=${a} q=${q} />` : null}
      <table class="tree" data-testid="tree" aria-label="tree">
        <thead><tr>
          ${COLS.map((c) => {
            const lab = c.id === "key" ? dimName(levelDim) || "nodes" : c.label;
            const active = a.sort === c.id || a.sort === "-" + c.id;
            return html`<th class=${c.cls + (c.sort === false ? "" : " sortable")} onClick=${c.sort === false ? null : () => sortBy(c.id)}
              aria-sort=${active ? (a.sort[0] === "-" ? "descending" : "ascending") : null}>
              ${lab}${active ? html`<span class="arrow">${a.sort[0] === "-" ? "↓" : "↑"}</span>` : null}</th>`;
          })}
        </tr></thead>
        <tbody>
          ${root.error ? html`<tr><td colspan=${COLS.length}><${P.ErrorBox} error=${root.error} /></td></tr>` : null}
          ${!root.data && !root.error ? html`<tr class="loading"><td colspan=${COLS.length}>Loading</td></tr>` : null}
          ${root.data ? html`<${Level} ctx=${ctx} data=${root.data} rel=${[]} depth=${0} />` : null}
        </tbody>
      </table>
    </div>`;
  }

  /** The group the tree is zoomed into, with a way up. */
  function HereLine({ here, a, q }) {
    const up = (a.path || []).slice(0, -1);
    return html`<div class="card" style=${{ display: "flex", alignItems: "center", gap: "14px", padding: "9px 12px", marginBottom: "8px" }} data-testid="here">
      <button class="iconbtn" title="Up one level" aria-label="Up one level" onClick=${() => go({ path: up, open: [] })}><${P.Icon} name="chevronLeft" /></button>
      <span><span class="faint">${dimName(here.dimension)}</span> <b>${here.label}</b></span>
      <${P.StatusBar} counts=${here.counts} width=${260} height=${10} live=${here.live} title=${here.label} />
      <${P.Legend} counts=${here.counts} />
    </div>`;
  }

  /** The rows of one level: groups, or the leaves at the last level. */
  function Level({ ctx, data, rel, depth }) {
    const rows = sortRows(data.children || [], ctx.a.sort);
    const leaves = data.leaves || [];
    const more = (data.children_total || 0) - (data.children || []).length;
    return html`<${Fragment}>
      ${rows.map((r) => html`<${GroupRow} key=${relKey(rel.concat([r.key]))} ctx=${ctx} r=${r} rel=${rel.concat([r.key])} depth=${depth} />`)}
      ${leaves.map((l) => (l.attempt_id && !l.latest_attempt
        ? html`<${AttemptLeaf} key=${l.attempt_id} ctx=${ctx} l=${l} depth=${depth} />`
        : html`<${NodeLeaf} key=${(l.study || "") + l.node} ctx=${ctx} l=${l} depth=${depth} />`))}
      ${more > 0 ? html`<tr class="more"><td colspan=${COLS.length} style=${{ paddingLeft: 12 + depth * 18 + "px" }}>${more} more not shown; narrow with the filter</td></tr>` : null}
      ${!rows.length && !leaves.length ? html`<tr class="more"><td colspan=${COLS.length} style=${{ paddingLeft: 12 + depth * 18 + "px" }}>Nothing here${ctx.q.where ? " under this filter" : ""}.</td></tr>` : null}
    </${Fragment}>`;
  }

  function GroupRow({ ctx, r, rel, depth }) {
    const { a, q, zoom, openSet } = ctx;
    const isOpen = openSet.has(relKey(rel));
    const abs = zoom.concat(rel);
    const toggle = () => {
      const k = relKey(rel);
      const cur = (a.open || []).filter((p) => relKey(p) !== k);
      go({ open: isOpen ? cur.filter((p) => relKey(p.slice(0, rel.length)) !== k) : cur.concat([rel]) });
    };
    const focus = () => go({ path: abs, open: [] });
    const isStudy = r.dimension === "study";
    const onName = () => (isStudy ? go({ study: r.key, node: null, attempt: null, log: null, open: isOpen ? a.open : (a.open || []).concat([rel]) }) : focus());
    const c = r.counts || {};
    const link = r.href || linkFor(ctx.summary, r.dimension, r.key);
    const sel = isStudy && a.study === r.key && !a.node;
    return html`<${Fragment}>
      <tr class=${sel ? "sel" : ""} data-key=${P.keyText(r.key)} data-depth=${depth}>
        <td>
          <div class="namecell" style=${{ paddingLeft: depth * 18 + "px" }}>
            <button class=${"caret" + (isOpen ? " open" : "")} aria-expanded=${isOpen} aria-label=${(isOpen ? "Close " : "Open ") + P.keyText(r.key)}
              onClick=${toggle} disabled=${r.has_children === false}><${P.Icon} name="chevron" size=${12} /></button>
            ${depth > 0 ? html`<span class="dimk">${dimName(r.dimension)}</span>` : null}
            <span class=${"nm" + (r.key === null ? " none" : "")} role="button" tabindex="0" title=${isStudy ? "Open this study" : "Show only this group"}
              onClick=${onName} onKeyDown=${(e) => e.key === "Enter" && onName()}>${isStudy ? P.short(r.key, 12) : r.label || P.keyText(r.key)}</span>
            ${r.shared ? html`<span class="badge" title=${r.shared + " node(s) here are shared with other groups, so this row counts distinct nodes and the rows below may add up to more"}>shared</span>` : null}
            ${r.live ? html`<i class="live-dot" title=${r.live + " status(es) from the live overlay, not yet collected"}></i>` : null}
            ${link ? html`<a class="focus" href=${link} target="_blank" rel="noopener" title="Open in the tool's report" style=${{ opacity: 1 }}><${P.Icon} name="external" size=${11} /></a>` : null}
            ${!isStudy ? html`<button class="focus" title="Show only this group" aria-label=${"Focus " + P.keyText(r.key)} onClick=${focus}><${P.Icon} name="focus" size=${12} /></button>` : null}
          </div>
        </td>
        <td class="barcell">${r.squares && r.squares.length <= SQUARES_IN_ROW && (c.total || 0) <= SQUARES_IN_ROW
          ? html`<${P.Squares} items=${r.squares} dense=${r.squares.length > 16} />`
          : html`<${P.StatusBar} counts=${c} width=${170} height=${9} title=${r.label} live=${r.live} />`}</td>
        <td class="num">${P.fmtInt(c.done || 0)}<span class="faint"> / ${P.fmtInt(c.total)}</span></td>
        <td class=${"num c-run" + (c.running ? "" : " zero")}>${P.fmtInt(c.running || 0)}</td>
        <td class=${"num" + (c.failed ? " failn" : " zero")}>${P.fmtInt(c.failed || 0)}</td>
        <td class="num c-time" title=${r.used_cpu_hours !== undefined ? "CPU time used, including the time so far of running attempts: " + P.fmtCpuH(r.used_cpu_hours) + " of " + P.fmtCpuH(r.allocated_cpu_hours) + " allocated" : ""}>${r.used_cpu_hours !== undefined ? P.fmtHours(r.used_cpu_hours * 3600) : P.fmtHours(r.elapsed_seconds)}</td>
        <td class="num c-peak">${P.fmtGB(r.peak_rss_gb)}</td>
        <td class="num c-change faint">${r.last_change ? P.fmtAgo(r.last_change) : "–"}</td>
        <td class="num">${r.problems ? html`<span class="probn">${r.problems}</span>` : html`<span class="zero">0</span>`}</td>
      </tr>
      ${isOpen ? html`<${Children} ctx=${ctx} rel=${rel} depth=${depth + 1} />` : null}
    </${Fragment}>`;
  }

  function linkFor(summary, dim, key) {
    const t = summary && summary.link_templates && summary.link_templates[dim];
    if (!t || key === null || key === undefined) return null;
    return t.replace("{value}", encodeURIComponent(String(key)));
  }

  function Children({ ctx, rel, depth }) {
    const { a, q, zoom, version } = ctx;
    const abs = zoom.concat(rel);
    const r = D.useApi(() => D.api.tree(a.pid, Object.assign({}, q, { path: abs })), [a.pid, q.by.join(","), q.unit, q.where, relKey(abs), version]);
    const pad = { paddingLeft: 30 + depth * 18 + "px" };
    if (r.error) return html`<tr><td colspan=${COLS.length} style=${pad}><span class="errbox" style=${{ padding: 0 }}>${r.error.message}</span></td></tr>`;
    if (!r.data) return html`<tr class="loading"><td colspan=${COLS.length} style=${pad}>Loading</td></tr>`;
    return html`<${Level} ctx=${ctx} data=${r.data} rel=${rel} depth=${depth} />`;
  }

  /** A node named by what tells it apart (design 3.3): its kind, then the label and replicate values
   * that the tree's levels do not already fix; its short id follows in gray. */
  function leafName(l, by) {
    const fixed = new Set(by || []);
    const parts = (l.facets || []).filter(([d]) => !fixed.has(d)).map(([d, v]) => dimName(d).replace(/^replicate /, "rep ") + " " + v);
    return [l.kind].concat(parts.slice(0, 3)).join(" · ");
  }

  function NodeLeaf({ ctx, l, depth }) {
    const { a } = ctx;
    const sel = a.node === l.node && (!l.study || !a.study || a.study === l.study);
    const open = () => go({ study: l.study || null, node: l.node, attempt: null, log: null });
    const la = l.latest_attempt;
    return html`<tr class=${"leaf" + (sel ? " sel" : "")} data-node=${l.node} style=${{ cursor: "pointer" }} onClick=${open}>
      <td><div class="namecell" style=${{ paddingLeft: depth * 18 + 24 + "px" }}>
        <span class="nm leafname" role="button" tabindex="0" title=${l.node + " · " + (l.role || l.kind) + (l.study ? " in study " + l.study : "")}
          onKeyDown=${(e) => e.key === "Enter" && open()}>${leafName(l, ctx.q.by)}</span>
        <span class="faint mono leafmeta">${P.short(l.node, 10)}</span>
      </div></td>
      <td class="barcell"><${P.Status} status=${l.status} group=${l.state} live=${l.live} /></td>
      <td class="num faint" title="attempts">${l.attempts ? l.attempts + " att." : "no att."}</td>
      <td class="num faint c-run" title="the latest attempt's Slurm job">${la && la.slurm_job_id ? la.slurm_job_id : ""}</td>
      <td class="num faint" title="the latest attempt's plan">${la && la.plan ? la.plan.replace("plan_", "p") : ""}</td>
      <td class="num c-time">${l.elapsed_seconds ? P.fmtDur(l.elapsed_seconds) : "–"}</td>
      <td class="num c-peak">${P.fmtGB(l.peak_rss_gb)}</td>
      <td class="num c-change faint">${l.last_change ? P.fmtAgo(l.last_change) : "–"}</td>
      <td class="num">${l.problem ? html`<span class="probn" title=${typeof l.problem === "string" ? l.problem : (l.problem.text || l.problem.code || "")}>1</span>` : html`<span class="zero">0</span>`}</td>
    </tr>`;
  }

  function AttemptLeaf({ ctx, l, depth }) {
    const { a } = ctx;
    const sel = a.attempt === l.attempt_id;
    const open = () => go({ node: l.node, attempt: l.attempt_id, log: null });
    return html`<tr class=${"leaf" + (sel ? " sel" : "")} data-attempt=${l.attempt_id} style=${{ cursor: "pointer" }} onClick=${open}>
      <td><div class="namecell" style=${{ paddingLeft: depth * 18 + 24 + "px" }}>
        <span class="nm" title=${l.attempt_id}>${P.short(l.node, 12)}</span><span class="faint leafmeta">${l.kind} · attempt ${l.attempt}</span>
      </div></td>
      <td class="barcell"><${P.Status} status=${l.status} group=${l.state} live=${l.live} /></td>
      <td class="num faint">${l.slurm_job_id ? l.slurm_job_id + (l.slurm_array_task_id ? "_" + l.slurm_array_task_id : "") : ""}</td>
      <td class="num faint c-run"></td>
      <td class="num faint">${l.exit_code !== null && l.exit_code !== undefined ? "exit " + l.exit_code : ""}</td>
      <td class="num c-time">${l.used ? P.fmtDur(l.used.elapsed_seconds) : "–"}</td>
      <td class="num c-peak">${l.used ? P.fmtGB(l.used.max_rss_gb) : "–"}</td>
      <td class="num c-change faint">${P.fmtAgo(l.ended_at || l.started_at || l.submitted_at)}</td>
      <td class="num">${l.verdict ? html`<span class="tag">${l.verdict}</span>` : ""}</td>
    </tr>`;
  }

  SD.tree = { ProjectHeader, TreePage, effectiveLevels, effectiveWhere, dimName, _lastCommand: null };
})();
