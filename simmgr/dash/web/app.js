/* app.js: the frame. The address (design 7.3: everything after "#"), the top bar with the
 * breadcrumb and the two freshness ages, themes, the list of projects (L0), and the project
 * frame whose pages other scripts register in SD.pages.
 *
 * Address:  #/                                  all projects
 *           #/p/<pid>                           a project, its tree
 *           #/p/<pid>/<page>                    problems, plans, queue, resources, results
 * with a query after "?":
 *   by=a,b,c   the tree's levels         unit=node|attempt
 *   path=[..]  the group the tree is zoomed into (JSON array)
 *   open=[[..],..]  rows opened in place, relative to path (JSON)
 *   where=     the typed filter          q=failed,running,notdone   the quick filters
 *   sort=-failed                         study=, node=, attempt=, log=   the side panel
 *
 * Pages of later tasks register themselves, from their own script loaded after this one:
 *   SD.pages.plans = function PlansPage({a, summary, version}) {...}     one project's page
 *   SD.pages.queue_all = function QueueAll({a, version}) {...}           "#/queue", across projects
 * A page not registered shows a placeholder. `a` is the parsed address; SD.app.go(patch) moves.
 */
(function () {
  "use strict";
  const SD = (window.SD = window.SD || {});
  const { h, render, Fragment } = preact;
  const { useState, useEffect, useMemo, useCallback } = preactHooks;
  const html = htm.bind(h);
  const P = SD.parts;
  const D = SD.data;

  SD.pages = SD.pages || {};

  /* ---------------- the address ---------------- */

  function parseJSON(s, dflt) {
    if (!s) return dflt;
    try {
      return JSON.parse(s);
    } catch (e) {
      return dflt;
    }
  }

  /** @returns {Addr} */
  function parseHash(hash) {
    const raw = (hash || "").replace(/^#/, "");
    const qi = raw.indexOf("?");
    const pathPart = qi >= 0 ? raw.slice(0, qi) : raw;
    const q = new URLSearchParams(qi >= 0 ? raw.slice(qi + 1) : "");
    const seg = pathPart.split("/").filter(Boolean).map(decodeURIComponent);
    const a = {
      view: "projects",
      pid: null,
      page: "tree",
      by: q.get("by") ? q.get("by").split(",").filter(Boolean) : null,
      unit: q.get("unit") || null,
      path: parseJSON(q.get("path"), []),
      open: parseJSON(q.get("open"), []),
      where: q.get("where") || "",
      quick: q.get("q") ? q.get("q").split(",").filter(Boolean) : [],
      sort: q.get("sort") || null,
      study: q.get("study") || null,
      node: q.get("node") || null,
      attempt: q.get("attempt") || null,
      log: q.get("log") || null,
      rest: [], // path segments after the page, for example #/p/<pid>/plans/<plan>/<array>
    };
    if (seg[0] === "p" && seg[1]) {
      a.view = "project";
      a.pid = seg[1];
      a.page = seg[2] || "tree";
      a.rest = seg.slice(3);
    } else if (seg[0] && seg[0] !== "projects") {
      a.view = "projects";
      a.page = seg[0]; // problems or queue across projects
    }
    return a;
  }

  function toHash(a) {
    let p = "#/";
    if (a.view === "project" && a.pid) {
      p += "p/" + encodeURIComponent(a.pid);
      if (a.page && a.page !== "tree") p += "/" + a.page + (a.rest || []).map((x) => "/" + encodeURIComponent(x)).join("");
    } else if (a.page && a.page !== "tree") p += a.page;
    const q = new URLSearchParams();
    if (a.view === "project") {
      if (a.by && a.by.length) q.set("by", a.by.join(","));
      if (a.unit) q.set("unit", a.unit);
      if (a.path && a.path.length) q.set("path", JSON.stringify(a.path));
      if (a.open && a.open.length) q.set("open", JSON.stringify(a.open));
      if (a.where) q.set("where", a.where);
      if (a.quick && a.quick.length) q.set("q", a.quick.join(","));
      if (a.sort) q.set("sort", a.sort);
      if (a.study) q.set("study", a.study);
      if (a.node) q.set("node", a.node);
      if (a.attempt) q.set("attempt", a.attempt);
      if (a.log) q.set("log", a.log);
    }
    const s = q.toString();
    return s ? p + "?" + s : p;
  }

  /** Move to a new address. `patch` is merged into the current one. */
  function go(patch, opts) {
    const cur = parseHash(location.hash);
    const next = typeof patch === "function" ? patch(cur) : Object.assign({}, cur, patch);
    const hash = toHash(next);
    if (hash === location.hash || (hash === "#/" && !location.hash)) return;
    if (opts && opts.replace) history.replaceState(null, "", hash);
    else location.hash = hash;
    if (opts && opts.replace) window.dispatchEvent(new HashChangeEvent("hashchange"));
  }
  /** The address of a project view, for links. */
  function href(patch) {
    return toHash(Object.assign(parseHash(""), patch));
  }

  function useAddr() {
    const [a, set] = useState(parseHash(location.hash));
    useEffect(() => {
      const on = () => set(parseHash(location.hash));
      window.addEventListener("hashchange", on);
      return () => window.removeEventListener("hashchange", on);
    }, []);
    return a;
  }

  /* ---------------- theme ---------------- */
  const THEME_KEY = "simmgr.dashboard.theme";
  function readTheme() {
    try {
      return localStorage.getItem(THEME_KEY) || "auto";
    } catch (e) {
      return "auto";
    }
  }
  function applyTheme(choice) {
    const dark = choice === "dark" || (choice === "auto" && window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches);
    document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
  }
  function useTheme() {
    const [t, set] = useState(readTheme());
    useEffect(() => {
      applyTheme(t);
      try {
        localStorage.setItem(THEME_KEY, t);
      } catch (e) {
        /* the choice then lasts for this visit only */
      }
      if (t !== "auto" || !window.matchMedia) return;
      const mq = matchMedia("(prefers-color-scheme: dark)");
      const on = () => applyTheme("auto");
      mq.addEventListener("change", on);
      return () => mq.removeEventListener("change", on);
    }, [t]);
    return [t, set];
  }

  /* ---------------- top bar ---------------- */

  function Crumbs({ a, summary }) {
    const items = [];
    const here = (label, key) => items.push({ label, key });
    const link = (label, patch, key, dim) => items.push({ label, patch, key, dim });
    if (a.view === "projects") {
      here(a.page === "tree" ? "Projects" : "Projects", "root");
      if (a.page !== "tree") here(a.page[0].toUpperCase() + a.page.slice(1), "page");
    } else {
      const title = (summary && summary.title) || a.pid;
      const base = { view: "project", pid: a.pid, page: "tree", by: a.by, unit: a.unit, where: a.where, quick: a.quick, sort: a.sort };
      link("Projects", { view: "projects", page: "tree" }, "root");
      link(title, base, "project");
      if (a.page !== "tree") {
        const rest = a.rest || [];
        link(a.page[0].toUpperCase() + a.page.slice(1), Object.assign({}, base, { page: a.page }), "page");
        rest.forEach((r, i) => link(r, Object.assign({}, base, { page: a.page, rest: rest.slice(0, i + 1) }), "rest" + i));
      }
      else {
        (a.path || []).forEach((k, i) =>
          link(P.keyText(k), Object.assign({}, base, { path: a.path.slice(0, i + 1) }), "path" + i, (a.by || [])[i])
        );
        const sel = Object.assign({}, base, { path: a.path, open: a.open });
        if (a.study) link(P.short(a.study), Object.assign({}, sel, { study: a.study }), "study", "study");
        if (a.node) link(P.short(a.node), Object.assign({}, sel, { study: a.study, node: a.node }), "node", "node");
        if (a.attempt) link("attempt " + (a.attemptLabel || P.short(a.attempt)), Object.assign({}, sel, { study: a.study, node: a.node, attempt: a.attempt }), "attempt", null);
        if (a.attempt && a.log) link({ err: "stderr", out: "stdout", group: "group log" }[a.log] || a.log, null, "log", "log");
      }
    }
    const last = items.length - 1;
    return html`<nav class="crumbs" aria-label="breadcrumb" data-testid="crumbs">
      ${items.map((it, i) => html`<${Fragment} key=${it.key}>
        ${i > 0 ? html`<span class="sep"><${P.Icon} name="chevron" size=${12} /></span>` : null}
        ${i === last || !it.patch
          ? html`<span class=${"crumb" + (i === last ? " here" : "")} aria-current=${i === last ? "page" : null}>
              ${it.dim ? html`<span class="dim">${it.dim}</span>` : null}${it.label}</span>`
          : html`<a href=${toHash(it.patch)} data-crumb=${it.key} title=${String(it.label)}>
              ${it.dim ? html`<span class="dim">${it.dim}</span>` : null}${it.label}</a>`}
      </${Fragment}>`)}
    </nav>`;
  }

  /** The registry's age; amber, with the count and the collect command, while the live overlay holds
   * states the registry does not (design 2.4: being behind is freshness, not a problem). */
  function RegistryAge({ registryAt, behind, now }) {
    const [open, setOpen] = useState(false);
    const title = "The registry as of the last `simmgr collect`: " + P.fmtTime(registryAt);
    if (!behind || !behind.count)
      return html`<span title=${title}>registry <b>collected ${P.fmtAgo(registryAt, now)}</b></span>`;
    return html`<span class="adder">
      <button class="behind" data-testid="not-collected" aria-expanded=${open} onClick=${() => setOpen(!open)}
        title=${title + ". " + behind.count + " node(s) have a live status the registry does not hold yet; click for the command that records it."}>
        registry <b>collected ${P.fmtAgo(registryAt, now)}</b> · <b>${P.fmtInt(behind.count)}</b> not collected</button>
      ${open
        ? html`<div class="menu" style=${{ left: "auto", right: 0, width: "540px", padding: "6px 10px" }}>
            <${P.Cmd} label=${behind.command.label} cmd=${behind.command.command} warning=${behind.command.warning} />
            <div class="faint" style=${{ fontSize: "11.5px", margin: "6px 0 2px" }}>Until then the dashboard shows these states from Slurm and the logs, marked with a purple dot.</div>
          </div>`
        : null}
    </span>`;
  }

  function Freshness({ registryAt, behind, liveAt, onRefresh, busy }) {
    const now = P.useNow(5000);
    const [cool, setCool] = useState(false);
    return html`<div class="fresh" data-testid="freshness">
      ${registryAt !== undefined ? html`<${RegistryAge} registryAt=${registryAt} behind=${behind} now=${now} />` : null}
      ${liveAt !== undefined
        ? html`<span title=${"Slurm, the group logs and the completion markers, read at " + P.fmtTime(liveAt)}><i class="live-dot" style=${{ marginRight: "5px" }}></i>live <b>${liveAt ? P.fmtAgo(liveAt, now) : "off"}</b></span>`
        : null}
      ${D.can("refresh")
        ? html`<button class=${"iconbtn" + (busy ? " spin" : "")} title="Refresh now (at most every 10 s)" aria-label="Refresh"
            disabled=${cool} onClick=${() => {
              setCool(true);
              setTimeout(() => setCool(false), 10000);
              onRefresh();
            }}><${P.Icon} name="refresh" /></button>`
        : html`<span class="tag" title="A snapshot written by simmgr dashboard export: nothing here updates, and logs, custom levels and the filter need the live server">static export${D.takenAt ? ", " + P.fmtTime(D.takenAt) : ""}</span>`}
    </div>`;
  }

  /** The search box (design 3.2): a node id prefix, a Slurm job id, a sheet name or a study id. One
   * match opens at once; several are listed. */
  function Search() {
    const [text, setText] = useState("");
    const [res, setRes] = useState(null);
    const [err, setErr] = useState(null);
    if (!D.can("find")) return null;
    const open = (m) => {
      setRes(null);
      setText("");
      const t = m.target || {};
      go({ view: "project", pid: m.project, page: "tree", by: null, unit: null, path: [], open: [], where: t.where || "",
           quick: [], sort: null, study: t.study || null, node: t.node || null, attempt: t.attempt || null, log: null });
    };
    const submit = (e) => {
      e.preventDefault();
      const q = text.trim();
      if (q.length < 3) return setErr("Type at least 3 characters.");
      setErr(null);
      D.api.find(q).then((r) => (r.matches.length === 1 ? open(r.matches[0]) : setRes(r)), (x) => setErr(x.message));
    };
    const TYPE = { node: "node", study: "study", attempt: "attempt", sheet: "sheet" };
    return html`<form class="search adder" onSubmit=${submit} role="search">
      <span class="faint"><${P.Icon} name="search" size=${13} /></span>
      <input type="text" data-testid="find" value=${text} spellcheck="false" aria-label="go to a node, study, Slurm job or sheet"
        placeholder="node, job, sheet or study id" onInput=${(e) => setText(e.target.value)}
        onKeyDown=${(e) => e.key === "Escape" && (setRes(null), setErr(null))} />
      ${err || res
        ? html`<div class="menu" style=${{ left: 0, width: "420px" }} data-testid="find-results">
            ${err ? html`<div class="faint" style=${{ padding: "6px 8px" }}>${err}</div>` : null}
            ${res && !res.matches.length ? html`<div class="faint" style=${{ padding: "6px 8px" }}>Nothing matches “${res.q}”.</div>` : null}
            ${res ? res.matches.map((m) => html`<button role="menuitem" onClick=${() => open(m)}>
                <span>${m.state ? html`<i class=${"sdot " + m.state}></i> ` : null}${m.label} <span class="mono faint">${P.short(m.id, 12)}</span></span>
                <span class="faint">${TYPE[m.type]}${m.project ? " · " + m.project : ""}</span></button>`) : null}
            ${res && res.truncated ? html`<div class="faint" style=${{ padding: "4px 8px" }}>More match; type more of the id.</div>` : null}
          </div>`
        : null}
    </form>`;
  }

  function ThemeButton({ theme, setTheme }) {
    const next = { auto: "light", light: "dark", dark: "auto" }[theme];
    const icon = { auto: "auto", light: "sun", dark: "moon" }[theme];
    return html`<button class="iconbtn" data-testid="theme" title=${"Theme: " + theme + " (click for " + next + ")"} aria-label=${"Theme " + theme}
      onClick=${() => setTheme(next)}><${P.Icon} name=${icon} /></button>`;
  }

  /* ---------------- L0: all projects ---------------- */

  function QueueLine({ queue }) {
    if (!queue) return null;
    return html`<div class="card queue-line" data-testid="queue-line">
      <span><b>${P.fmtInt(queue.running)}</b> running</span>
      <span><b>${P.fmtInt(queue.pending)}</b> pending</span>
      ${queue.other_jobs ? html`<span><b>${P.fmtInt(queue.other_jobs)}</b> in no listed project</span>` : null}
      ${queue.fairshare !== undefined && queue.fairshare !== null
        ? html`<span title="sshare -U: your fair-share factor (1 is best)">fairshare <b>${Number(queue.fairshare).toFixed(3)}</b></span>`
        : null}
      <span class="faint" style=${{ marginLeft: "auto" }}>Slurm, ${P.fmtAgo(queue.as_of)}</span>
      <a href="#/queue">Queue</a>
    </div>`;
  }

  function ProjectRow({ p }) {
    if (p.readable === false) {
      return html`<div class="card prow old" data-pid=${p.id}>
        <div><div class="title">${p.title || p.id}</div><div class="where">${p.root}</div></div>
        <div class="muted">${p.reason || "Old format, not readable (registry before schema 3)."}</div>
      </div>`;
    }
    const open = () => go({ view: "project", pid: p.id, page: "tree", by: null, unit: null, path: [], open: [], where: "", quick: [], sort: null, study: null, node: null, attempt: null, log: null });
    const c = p.counts || {};
    return html`<div class="card prow" role="link" tabindex="0" data-pid=${p.id} onClick=${open}
      onKeyDown=${(e) => (e.key === "Enter" ? open() : null)}>
      <div style=${{ minWidth: 0 }}>
        <div class="title">${p.title || p.id}</div>
        <div class="where" title=${p.root}>${p.root}</div>
        ${p.tasks && p.tasks.length ? html`<div class="faint mono" style=${{ fontSize: "11px", marginTop: "3px" }}>${p.tasks.join(" · ")}</div>` : null}
      </div>
      <div>
        <${P.StatusBar} counts=${c} width=${300} height=${12} title=${p.title} live=${p.live} />
        <div style=${{ marginTop: "6px" }}><${P.Legend} counts=${c} /></div>
      </div>
      <div class="stat"><span class="v">${P.fmtInt(p.studies)} <span class="faint" style=${{ fontWeight: 400, fontSize: "12px" }}>/ ${P.fmtInt(p.nodes)}</span></span><span class="l">studies / nodes</span></div>
      <div class="stat"><span class="v">${P.fmtInt((p.jobs && p.jobs.running) || 0)} <span class="faint" style=${{ fontWeight: 400, fontSize: "12px" }}>/ ${P.fmtInt((p.jobs && p.jobs.pending) || 0)}</span></span><span class="l">jobs run / wait</span></div>
      <div class="stat"><span class="v" style=${{ color: p.problems ? "var(--s-ink-failed)" : "" }}>${P.fmtInt(p.problems || 0)}</span><span class="l">problems</span></div>
      <div class="stat hide-narrow"><span class="v">${p.cpu_hours_used !== undefined ? P.fmtCpuH(p.cpu_hours_used) : "–"}</span><span class="l">last change ${P.fmtAgo(p.last_activity)}</span></div>
    </div>`;
  }

  function ProjectsPage({ version }) {
    const r = D.useApi(() => D.api.projects(), [version]);
    if (r.error) return html`<div class="page"><${P.ErrorBox} error=${r.error} /></div>`;
    if (!r.data) return html`<div class="page"><${P.Loading} /></div>`;
    const ps = r.data.projects || [];
    return html`<div class="page" data-testid="projects-page">
      <div class="page-title"><h1>Projects</h1><span class="muted">${ps.length} listed</span></div>
      <${QueueLine} queue=${r.data.queue} />
      <div class="plist">${ps.map((p) => html`<${ProjectRow} key=${p.id} p=${p} />`)}</div>
      ${ps.length === 0
        ? html`<div class="placeholder"><h2>No projects listed</h2>Add one with <code>simmgr dashboard add ROOT</code>.</div>`
        : null}
    </div>`;
  }

  /* ---------------- pages that later tasks fill ---------------- */
  const PAGES = [
    ["tree", "Tree"],
    ["problems", "Problems"],
    ["plans", "Plans"],
    ["queue", "Queue"],
    ["resources", "Resources"],
    ["results", "Results"],
  ];
  function Placeholder({ name }) {
    return html`<div class="card placeholder" data-testid=${"placeholder-" + name}>
      <h2>${name[0].toUpperCase() + name.slice(1)}</h2>
      This page is not built yet. Everything it will show is reachable from the tree meanwhile.
    </div>`;
  }

  function SubNav({ a }) {
    return html`<nav class="subnav" aria-label="project pages">
      ${PAGES.map(([k, label]) => html`<a class=${a.page === k ? "on" : ""} data-page=${k}
        href=${toHash({ view: "project", pid: a.pid, page: k, by: a.by, unit: a.unit, where: a.where, quick: a.quick })}>${label}</a>`)}
    </nav>`;
  }

  /* ---------------- the app ---------------- */

  function App() {
    const a = useAddr();
    const [theme, setTheme] = useTheme();
    const [version, setVersion] = useState(0);
    const [busy, setBusy] = useState(false);

    useEffect(() => {
      D.startPolling();
      return D.onChanged(() => setVersion((v) => v + 1));
    }, []);

    // the project summary feeds the breadcrumb and the freshness ages; the data layer caches it
    const summary = D.useApi(() => (a.view === "project" && a.pid ? D.api.summary(a.pid) : null), [a.pid, a.view, version]);
    const projects = D.useApi(() => (a.view === "projects" ? D.api.projects() : null), [a.view, version]);

    const refresh = useCallback(() => {
      setBusy(true);
      // ask the server to run its Slurm queries now (rate-limited there), then reload what is shown
      const done = () => {
        D.invalidate(a.pid);
        setVersion((v) => v + 1);
        setTimeout(() => setBusy(false), 300);
      };
      (D.can("refresh") ? D.api.refresh() : Promise.resolve()).then(done, done);
    }, [a.pid]);

    useEffect(() => {
      const t = summary.data && summary.data.title;
      document.title = a.view === "project" ? (t || a.pid) + " · simmgr" : "simmgr dashboard";
    }, [a.view, a.pid, summary.data]);

    let regAt, liveAt, behind;
    if (a.view === "project" && summary.data) {
      regAt = summary.data.registry_as_of || null;
      behind = summary.data.not_collected || null;
      liveAt = summary.data.live_as_of || null;
    } else if (a.view === "projects" && projects.data) {
      liveAt = (projects.data.queue && projects.data.queue.as_of) || projects.data.live_as_of || null;
    }

    // the attempt's number reads better in the breadcrumb than its id
    const crumbA = Object.assign({}, a, { attemptLabel: SD.node && SD.node.attemptLabel ? SD.node.attemptLabel(a) : null });

    let body;
    const withPanel = a.view === "project" && a.page === "tree" && (a.study || a.node || a.attempt);
    if (a.view === "projects") {
      if (a.page === "tree") body = html`<${ProjectsPage} version=${version} />`;
      else {
        const Pg = SD.pages[a.page + "_all"];
        body = html`<div class="page">${Pg ? html`<${Pg} a=${a} version=${version} />` : html`<${Placeholder} name=${a.page} />`}</div>`;
      }
    } else {
      const Pg = a.page === "tree" ? SD.tree && SD.tree.TreePage : SD.pages[a.page];
      body = html`<div class="page">
        ${SD.tree ? html`<${SD.tree.ProjectHeader} a=${a} summary=${summary} version=${version} />` : null}
        <${SubNav} a=${a} />
        ${Pg ? html`<${Pg} a=${a} summary=${summary} version=${version} />` : html`<div style=${{ marginTop: "14px" }}><${Placeholder} name=${a.page} /></div>`}
      </div>`;
    }

    return html`<${Fragment}>
      <header class="topbar">
        <a class="brand" href="#/" title="All projects"><${P.Logo} />simmgr</a>
        <${Crumbs} a=${crumbA} summary=${summary.data} />
        <${Search} />
        <${Freshness} registryAt=${regAt} behind=${behind} liveAt=${liveAt} onRefresh=${refresh} busy=${busy} />
        <${ThemeButton} theme=${theme} setTheme=${setTheme} />
      </header>
      <div class=${"main" + (withPanel ? " with-panel" : "")}>
        <main class="content" id="content">${body}</main>
        ${withPanel && SD.node ? html`<${SD.node.SidePanel} a=${a} summary=${summary.data} version=${version} />` : null}
      </div>
    </${Fragment}>`;
  }

  SD.app = { parseHash, toHash, go, href, useAddr };

  function start() {
    applyTheme(readTheme());
    render(html`<${App} />`, document.getElementById("app"));
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape" || /INPUT|TEXTAREA/.test((e.target && e.target.tagName) || "")) return;
      const cur = parseHash(location.hash);
      if (cur.attempt) go({ attempt: null, log: null });
      else if (cur.node) go({ node: null });
      else if (cur.study) go({ study: null });
    });
  }
  SD.start = start;
})();
