/* parts.js: the small shared pieces. Formatting, the status vocabulary (design 2.2), the status
 * bar and squares, copy controls, use-against-allocation bars, the timeline and the small graph.
 * Every chart is a few lines of SVG of our own; there is no chart library (design 7.3).
 */
(function () {
  "use strict";
  const SD = (window.SD = window.SD || {});
  const { h, render } = preact;
  const { useState, useEffect, useRef, useMemo } = preactHooks;
  const html = htm.bind(h);

  /* ---------------- the status vocabulary ---------------- */

  /** The six groups, in bar order. */
  const GROUPS = ["done", "running", "queued", "pending", "blocked", "failed"];
  const GROUP_LABEL = {
    done: "done",
    running: "running",
    queued: "queued",
    pending: "pending",
    blocked: "blocked",
    failed: "failed",
  };
  /** simmgr's exact statuses (simmgr/status.py) to the six groups. */
  function groupOf(exact) {
    if (!exact) return "pending";
    if (GROUPS.includes(exact)) return exact;
    if (exact === "succeeded") return "done";
    if (exact === "running") return "running";
    if (exact === "submitted" || exact === "submitting") return "queued";
    if (exact === "ready" || exact === "waiting") return "pending";
    if (exact === "blocked" || exact === "blocked_by_parent") return "blocked";
    if (exact.startsWith("failed") || exact === "not_started_due_to_group_failure" || exact === "submission_failed")
      return "failed";
    if (exact === "claimed_elsewhere") return "pending";
    return "pending";
  }
  function total(counts) {
    if (!counts) return 0;
    if (typeof counts.total === "number") return counts.total;
    return GROUPS.reduce((a, g) => a + (counts[g] || 0), 0);
  }

  /* ---------------- formatting ---------------- */

  const nf = new Intl.NumberFormat("en-US");
  function fmtInt(n) {
    return n === null || n === undefined ? "–" : nf.format(n);
  }
  /** Elapsed time: "45 s", "12 m", "1 h 52 m", "2 d 3 h". */
  function fmtDur(s) {
    if (s === null || s === undefined || isNaN(s)) return "–";
    s = Math.round(s);
    if (s < 60) return s + " s";
    const m = Math.round(s / 60);
    if (m < 60) return m + " m";
    const hh = Math.floor(s / 3600);
    const mm = Math.round((s - hh * 3600) / 60);
    if (hh < 48) return hh + " h" + (mm ? " " + mm + " m" : "");
    const d = Math.floor(hh / 24);
    return d + " d " + (hh - d * 24) + " h";
  }
  /** Accumulated time in hours, as in the tree's time column: "5.1 h". */
  function fmtHours(seconds) {
    if (seconds === null || seconds === undefined) return "–";
    const hrs = seconds / 3600;
    if (hrs === 0) return "–";
    if (hrs < 0.1) return fmtDur(seconds);
    return (hrs < 10 ? hrs.toFixed(1) : nf.format(Math.round(hrs))) + " h";
  }
  function fmtCpuH(x) {
    if (x === null || x === undefined) return "–";
    return (x < 10 ? x.toFixed(1) : nf.format(Math.round(x))) + " CPU h";
  }
  function fmtGB(x) {
    if (x === null || x === undefined) return "–";
    if (x === 0) return "0 GB";
    if (x < 0.1) return Math.max(1, Math.round(x * 1024)) + " MB";
    return (x < 10 ? x.toFixed(1) : nf.format(Math.round(x))) + " GB";
  }
  function fmtBytes(b) {
    if (b === null || b === undefined) return "–";
    const u = ["B", "KB", "MB", "GB", "TB"];
    let i = 0;
    while (b >= 1024 && i < u.length - 1) {
      b /= 1024;
      i++;
    }
    return (i === 0 ? b : b < 10 ? b.toFixed(1) : Math.round(b)) + " " + u[i];
  }
  function parseTime(t) {
    if (!t) return null;
    const d = new Date(t);
    return isNaN(d) ? null : d;
  }
  /** "12 min ago", "20 s ago", "3 h ago", "2 d ago". */
  function fmtAgo(t, now) {
    const d = parseTime(t);
    if (!d) return "never";
    const s = Math.max(0, ((now || Date.now()) - d.getTime()) / 1000);
    if (s < 60) return Math.round(s) + " s ago";
    if (s < 3600) return Math.round(s / 60) + " min ago";
    if (s < 86400 * 2) return Math.round(s / 3600) + " h ago";
    return Math.round(s / 86400) + " d ago";
  }
  function fmtTime(t) {
    const d = parseTime(t);
    if (!d) return "–";
    const p = (n) => String(n).padStart(2, "0");
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
  }
  function short(id, n) {
    if (!id) return "";
    return String(id).slice(0, n || 8);
  }
  /** The text shown for a group key: null and "" become a visible "(none)". */
  function keyText(k) {
    if (k === null || k === undefined || k === "") return "(none)";
    if (Array.isArray(k)) return k.join(", ");
    return String(k);
  }

  /* ---------------- a ticking clock, so "ago" texts stay true ---------------- */
  function useNow(ms) {
    const [now, setNow] = useState(Date.now());
    useEffect(() => {
      const t = setInterval(() => setNow(Date.now()), ms || 5000);
      return () => clearInterval(t);
    }, [ms]);
    return now;
  }

  /* ---------------- icons (16 px strokes) ---------------- */
  const ICONS = {
    chevron: "M6 4l4 4-4 4",
    chevronLeft: "M10 4L6 8l4 4",
    refresh: "M13.5 8a5.5 5.5 0 1 1-1.6-3.9M13.5 2.5v3h-3",
    copy: "M5.5 5.5h7v7h-7zM3.5 10.5v-7h7",
    check: "M3.5 8.5l3 3 6-7",
    x: "M4.5 4.5l7 7M11.5 4.5l-7 7",
    left: "M9.5 4.5L6 8l3.5 3.5",
    right: "M6.5 4.5L10 8l-3.5 3.5",
    focus: "M6 3H3v3M10 3h3v3M6 13H3v-3M10 13h3v-3",
    sun: "M8 5.2a2.8 2.8 0 1 0 0 5.6 2.8 2.8 0 0 0 0-5.6zM8 1.5v1.5M8 13v1.5M1.5 8H3M13 8h1.5M3.4 3.4l1 1M11.6 11.6l1 1M3.4 12.6l1-1M11.6 4.4l1-1",
    moon: "M12.8 9.8A5.3 5.3 0 0 1 6.2 3.2a5.3 5.3 0 1 0 6.6 6.6z",
    auto: "M8 2a6 6 0 1 0 0 12A6 6 0 0 0 8 2zM8 2v12",
    plus: "M8 3.5v9M3.5 8h9",
    external: "M9.5 3.5h3v3M12.5 3.5l-5 5M11 9.5v3h-7.5v-7.5h3",
    search: "M7 2.5a4.5 4.5 0 1 0 0 9 4.5 4.5 0 0 0 0-9zM10.3 10.3l3.2 3.2",
    close: "M4.5 4.5l7 7M11.5 4.5l-7 7",
    grip: "M6 4h.01M10 4h.01M6 8h.01M10 8h.01M6 12h.01M10 12h.01",
    terminal: "M3 4.5l3 3-3 3M7.5 11.5h5",
  };
  function Icon({ name, size }) {
    const s = size || 14;
    return html`<svg width=${s} height=${s} viewBox="0 0 16 16" fill="none" stroke="currentColor"
      stroke-width=${name === "grip" ? 2.4 : 1.5} stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d=${ICONS[name] || ""} />
    </svg>`;
  }
  function Logo() {
    return html`<svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
      <rect x="1" y="3" width="16" height="3" rx="1.5" fill="var(--s-done)" />
      <rect x="1" y="7.5" width="11" height="3" rx="1.5" fill="var(--s-running)" />
      <rect x="1" y="12" width="6" height="3" rx="1.5" fill="var(--s-queued)" />
    </svg>`;
  }

  /* ---------------- tooltip: one floating element for the whole page ---------------- */
  let tipHost = null;
  function showTip(evt, content) {
    if (!tipHost) {
      tipHost = document.createElement("div");
      document.body.appendChild(tipHost);
    }
    const x = evt.clientX,
      y = evt.clientY;
    render(html`<div class="tip" role="tooltip" style=${{ left: x + 14 + "px", top: y + 14 + "px" }}>${content}</div>`, tipHost);
    const el = tipHost.firstChild;
    if (el) {
      const r = el.getBoundingClientRect();
      if (r.right > window.innerWidth - 8) el.style.left = x - r.width - 10 + "px";
      if (r.bottom > window.innerHeight - 8) el.style.top = y - r.height - 10 + "px";
    }
  }
  function hideTip() {
    if (tipHost) render(null, tipHost);
  }
  function CountsTip({ counts, title, live }) {
    return html`<div>
      ${title ? html`<div class="title">${title}</div>` : null}
      ${GROUPS.map(
        (g) => html`<div class="row" style=${{ opacity: counts[g] ? 1 : 0.5 }}>
          <span><i class=${"sdot " + g}></i>${GROUP_LABEL[g]}</span><b class="num">${fmtInt(counts[g] || 0)}</b>
        </div>`
      )}
      <div class="row" style=${{ borderTop: "1px solid var(--line)", marginTop: "4px", paddingTop: "4px" }}>
        <span>total</span><b class="num">${fmtInt(total(counts))}</b>
      </div>
      ${live ? html`<div class="row muted" style=${{ marginTop: "4px" }}><span><i class="live-dot"></i>${live} live, not yet collected</span></div>` : null}
    </div>`;
  }

  /* ---------------- status bar and squares ---------------- */

  /** The status bar: six stacked segments in fixed order, 2 px gaps, rounded ends.
   * @param {{counts: Object, width?: number, height?: number, title?: string, live?: number}} p
   */
  function StatusBar({ counts, width, height, title, live, fluid }) {
    const [measured, setMeasured] = useState(null);
    const ref = useRef(null);
    useEffect(() => {
      if (!fluid || !ref.current || !window.ResizeObserver) return;
      const host = ref.current.parentElement;
      const ro = new ResizeObserver(() => setMeasured(Math.max(40, Math.floor(host.clientWidth))));
      ro.observe(host);
      return () => ro.disconnect();
    }, [fluid]);
    const W = (fluid && measured) || width || 220,
      H = height || 10,
      gap = 2;
    const n = total(counts);
    const segs = [];
    if (n > 0) {
      const present = GROUPS.filter((g) => (counts[g] || 0) > 0);
      const avail = W - gap * (present.length - 1);
      let x = 0;
      present.forEach((g, i) => {
        // every present segment keeps at least 2 px so a single failure stays visible
        let w = Math.max(2, (avail * counts[g]) / n);
        if (i === present.length - 1) w = Math.max(2, W - x);
        segs.push({ g, x, w });
        x += w + gap;
      });
    }
    const label = n
      ? GROUPS.filter((g) => counts[g]).map((g) => counts[g] + " " + g).join(", ")
      : "no nodes";
    return html`<svg class="sbar" ref=${ref} width=${W} height=${H} viewBox=${"0 0 " + W + " " + H} role="img" aria-label=${label}
      onMouseMove=${(e) => showTip(e, html`<${CountsTip} counts=${counts} title=${title} live=${live} />`)}
      onMouseLeave=${hideTip}>
      ${n === 0
        ? html`<rect class="track" x="0" y="0" width=${W} height=${H} rx=${H / 2} />`
        : segs.map(
            (s) => html`<rect class="seg" x=${s.x} y="0" width=${s.w} height=${H} rx=${Math.min(3, s.w / 2)}
              style=${{ fill: "var(--s-" + s.g + ")" }} />`
          )}
    </svg>`;
  }

  /** One square per child, colored by group (design 2.2, for up to about sixty). */
  function Squares({ items, max, dense }) {
    const m = max || 60;
    const shown = items.slice(0, m);
    return html`<span class=${"squares" + (dense ? " dense" : "")} role="img" aria-label=${items.length + " items"}>
      ${shown.map((s, i) => {
        const g = groupOf(typeof s === "string" ? s : s.status);
        const t = typeof s === "string" ? s : (s.label ? s.label + ": " : "") + s.status;
        return html`<i class=${"sq " + g} key=${i}
          onMouseMove=${(e) => showTip(e, html`<span class="status"><i class=${"sdot " + g}></i>${t}</span>`)}
          onMouseLeave=${hideTip}></i>`;
      })}
      ${items.length > m ? html`<span class="faint" style=${{ fontSize: "11px", marginLeft: "4px" }}>+${items.length - m}</span>` : null}
    </span>`;
  }

  function Legend({ counts }) {
    return html`<div class="legend">
      ${GROUPS.map(
        (g) => html`<span class=${"item" + ((counts && counts[g]) ? "" : " zero")}>
          <i class=${"sdot " + g}></i><b>${fmtInt((counts && counts[g]) || 0)}</b> ${GROUP_LABEL[g]}
        </span>`
      )}
    </div>`;
  }

  /** A status as a dot, its group, and the exact status when it says more. */
  function Status({ status, group, live }) {
    const g = group || groupOf(status);
    const exact = status && status !== g && !(g === "done" && status === "succeeded");
    return html`<span class=${"status " + g}>
      <i class=${"sdot " + g}></i><span class="label">${g}</span>
      ${exact ? html`<span class="exact mono">${status}</span>` : null}
      ${live ? html`<i class="live-dot" title="live: from Slurm and the logs, not yet collected"></i>` : null}
    </span>`;
  }

  /* ---------------- copying ---------------- */
  let toastHost = null;
  function toast(msg) {
    if (!toastHost) {
      toastHost = document.createElement("div");
      document.body.appendChild(toastHost);
    }
    render(html`<div class="toast" role="status">${msg}</div>`, toastHost);
    clearTimeout(toast._t);
    toast._t = setTimeout(() => render(null, toastHost), 1600);
  }
  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else throw new Error("no clipboard api");
    } catch (e) {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand("copy");
      } catch (e2) {
        /* nothing more to try */
      }
      ta.remove();
    }
    window.__lastCopied = text; // read by the interface tests
    toast("Copied");
  }
  function Copy({ text, label }) {
    const [ok, setOk] = useState(false);
    return html`<button class=${"copy" + (ok ? " ok" : "")} title=${"Copy " + (label || text)} aria-label=${"Copy " + (label || "")}
      onClick=${(e) => {
        e.stopPropagation();
        copyText(text);
        setOk(true);
        setTimeout(() => setOk(false), 1200);
      }}><${Icon} name=${ok ? "check" : "copy"} size=${13} /></button>`;
  }
  /** An id shown short, copied whole. */
  function IdChip({ id, n }) {
    if (!id) return html`<span class="faint">–</span>`;
    return html`<span class="idchip" title=${id}>${short(id, n)}<${Copy} text=${id} label=${"id " + id} /></span>`;
  }
  /** A link from a card or a panel. An address on the web opens in a new tab; a path on the
   * cluster (absolute, "~/..." or file://), which a browser on a laptop cannot open through the
   * server, is shown as the label with its path to copy instead of as a link that would fail. */
  function isClusterPath(href) {
    return typeof href === "string" && (/^\s*(\/(?!\/)|~\/|file:)/i.test(href));
  }
  function ExtLink({ href, label }) {
    if (typeof href !== "string" || /^\s*(javascript|data|vbscript):/i.test(href)) return null;
    if (isClusterPath(href)) {
      const path = href.replace(/^file:\/\//i, "");
      return html`<span class="extpath" title=${"A file on the cluster, which the dashboard does not serve: " + path}>${label}<${Copy} text=${path} label=${"the path of " + label} /></span>`;
    }
    return html`<a href=${href} target="_blank" rel="noopener">${label} <${Icon} name="external" size=${11} /></a>`;
  }
  /** A command to copy (version 1 runs nothing, design section 6). */
  function Cmd({ cmd, label, warning }) {
    return html`<div>
      ${label ? html`<div class="cmd-label">${label}</div>` : null}
      ${warning ? html`<div class="cmd-warning" data-testid="cmd-warning">${warning}</div>` : null}
      <div class="cmd"><code>${cmd}</code><${Copy} text=${cmd} label="command" /></div>
    </div>`;
  }

  /* ---------------- use against allocation ---------------- */
  function UseBar({ used, alloc, fmt, width }) {
    const W = width || 70,
      H = 6;
    const frac = used !== null && used !== undefined && alloc ? Math.min(1, used / alloc) : null;
    const over = alloc && used > alloc;
    const color = frac === null ? "var(--s-pending)" : over || frac > 0.95 ? "var(--s-failed)" : frac > 0.8 ? "var(--s-blocked)" : "var(--s-running)";
    return html`<span class="usebar">
      <svg width=${W} height=${H} aria-hidden="true">
        <rect x="0" y="0" width=${W} height=${H} rx="3" fill="var(--surface-3)" />
        ${frac !== null ? html`<rect x="0" y="0" width=${Math.max(2, W * frac)} height=${H} rx="3" fill=${color} />` : null}
      </svg>
      <span class="num">${fmt(used)}${alloc ? html`<span class="faint"> / ${fmt(alloc)}</span>` : null}</span>
    </span>`;
  }

  /* ---------------- timeline ---------------- */
  /** Events and attempt spans on one line of time.
   * @param {{events: Array<{time: string, event: string, attempt?: number}>, spans?: Array<{start: string, end?: string, status: string, label: string}>}} p
   */
  function Timeline({ events, spans }) {
    const W = 600,
      rowH = 18,
      pad = 8;
    const ts = [];
    (events || []).forEach((e) => {
      const d = parseTime(e.time);
      if (d) ts.push(d.getTime());
    });
    (spans || []).forEach((s) => {
      [s.submit, s.start, s.end].forEach((t) => {
        const d = parseTime(t);
        if (d) ts.push(d.getTime());
      });
    });
    if (!ts.length) return html`<div class="faint">No events recorded.</div>`;
    const now = Date.now();
    let t0 = Math.min(...ts),
      t1 = Math.max(...ts, ...(spans || []).filter((s) => !s.end && s.start).map(() => now));
    if (t1 - t0 < 60000) t1 = t0 + 60000;
    const x = (t) => pad + ((t - t0) / (t1 - t0)) * (W - 2 * pad);
    const lanes = spans || [];
    const H = 22 + lanes.length * rowH + 30;
    const evY = 22 + lanes.length * rowH + 8;
    const color = (g) => "var(--s-" + g + ")";
    return html`<svg class="timeline" viewBox=${"0 0 " + W + " " + H} preserveAspectRatio="xMinYMin meet" role="img" aria-label="timeline of events">
      <text x=${pad} y="12">${fmtTime(new Date(t0))}</text>
      <text x=${W - pad} y="12" text-anchor="end">${fmtTime(new Date(t1))}</text>
      ${lanes.map((s, i) => {
        const g = groupOf(s.status);
        const sub = parseTime(s.submit),
          st = parseTime(s.start),
          en = parseTime(s.end);
        const y = 22 + i * rowH;
        const a = sub ? x(sub.getTime()) : st ? x(st.getTime()) : pad;
        const b = st ? x(st.getTime()) : a;
        const c = en ? x(en.getTime()) : st ? x(now) : b + 2;
        return html`<g onMouseMove=${(e) =>
            showTip(
              e,
              html`<div><div class="title">${s.label}</div>
                <div>submitted ${fmtTime(s.submit)}</div><div>started ${fmtTime(s.start)}</div>
                <div>ended ${s.end ? fmtTime(s.end) : "–"}</div><div><${Status} status=${s.status} /></div></div>`
            )} onMouseLeave=${hideTip}>
          <line x1=${a} x2=${b} y1=${y + 6} y2=${y + 6} stroke="var(--line-2)" stroke-dasharray="2 2" />
          <rect class="span" x=${b} y=${y} width=${Math.max(3, c - b)} height="12" rx="3" fill=${color(g)} />
          ${c + 40 < W
            ? html`<text x=${c + 5} y=${y + 10}>${s.label}</text>`
            : c - b > 30
              ? html`<text class="on-bar" x=${c - 5} y=${y + 10} text-anchor="end">${s.label}</text>`
              : html`<text x=${b - 5} y=${y + 10} text-anchor="end">${s.label}</text>`}
        </g>`;
      })}
      <line class="axis" x1=${pad} x2=${W - pad} y1=${evY} y2=${evY} />
      ${(events || []).map((e) => {
        const d = parseTime(e.time);
        if (!d) return null;
        const g = /fail|error|oom|timeout/i.test(e.event) ? "failed" : /succeed|done/.test(e.event) ? "done" : /start|claim/.test(e.event) ? "running" : "pending";
        return html`<circle class="ev" cx=${x(d.getTime())} cy=${evY} r="5" fill=${color(g)}
          onMouseMove=${(ev) => showTip(ev, html`<div><b>${e.event}</b><div class="muted">${fmtTime(e.time)}${e.attempt ? " · attempt " + e.attempt : ""}</div>${e.detail ? html`<div>${e.detail}</div>` : null}</div>`)}
          onMouseLeave=${hideTip} />`;
      })}
    </svg>`;
  }

  /* ---------------- the small graph ---------------- */
  /** Nodes laid out by depth from left to right, colored by status (design 3.4, 3.5).
   * @param {{nodes: Array<{id: string, kind: string, status: string}>, edges: Array<[string, string]>, me?: string, onPick?: (id: string) => void}} p
   */
  function MiniGraph({ nodes, edges, me, onPick }) {
    const layout = useMemo(() => {
      const ids = new Set(nodes.map((n) => n.id));
      const parents = new Map(nodes.map((n) => [n.id, []]));
      (edges || []).forEach(([a, b]) => {
        if (ids.has(a) && ids.has(b)) parents.get(b).push(a);
      });
      const depth = new Map();
      const d = (id, seen) => {
        if (depth.has(id)) return depth.get(id);
        if (seen.has(id)) return 0;
        seen.add(id);
        const ps = parents.get(id) || [];
        const v = ps.length ? 1 + Math.max(...ps.map((p) => d(p, seen))) : 0;
        depth.set(id, v);
        return v;
      };
      nodes.forEach((n) => d(n.id, new Set()));
      const cols = [];
      nodes.forEach((n) => {
        const c = depth.get(n.id);
        (cols[c] = cols[c] || []).push(n);
      });
      const bw = 128,
        bh = 34,
        gx = 44,
        gy = 10;
      const pos = new Map();
      const rows = Math.max(...cols.map((c) => (c ? c.length : 0)));
      cols.forEach((col, ci) =>
        (col || []).forEach((n, ri) => {
          const off = ((rows - col.length) * (bh + gy)) / 2;
          pos.set(n.id, { x: ci * (bw + gx), y: off + ri * (bh + gy) });
        })
      );
      return { pos, bw, bh, W: cols.length * (bw + gx) - gx, H: rows * (bh + gy) - gy };
    }, [nodes, edges]);
    const { pos, bw, bh, W, H } = layout;
    return html`<svg class="graph" viewBox=${"-2 -2 " + (W + 4) + " " + (H + 4)} style=${{ maxWidth: W + 4 + "px" }} role="img" aria-label="graph of nodes">
      ${(edges || []).map(([a, b]) => {
        const p = pos.get(a),
          q = pos.get(b);
        if (!p || !q) return null;
        const x1 = p.x + bw,
          y1 = p.y + bh / 2,
          x2 = q.x,
          y2 = q.y + bh / 2,
          mx = (x1 + x2) / 2;
        return html`<path class="edge" d=${`M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`} />`;
      })}
      ${nodes.map((n) => {
        const p = pos.get(n.id);
        const g = groupOf(n.status);
        const click = onPick && n.id !== me;
        return html`<g class=${"gn" + (n.id === me ? " me" : "") + (click ? " click" : "")} transform=${`translate(${p.x},${p.y})`}
          onClick=${click ? () => onPick(n.id) : null} data-node=${n.id}
          onMouseMove=${(e) => showTip(e, html`<div><div class="title mono">${n.id}</div><div>${n.kind}</div><${Status} status=${n.status} /></div>`)}
          onMouseLeave=${hideTip}>
          <rect width=${bw} height=${bh} rx="6" />
          <rect x="0" y="0" width="4" height=${bh} rx="2" fill=${"var(--s-" + g + ")"} />
          <text x="12" y="14">${n.kind}</text>
          <text class="sub" x="12" y="27">${short(n.id)} · ${g}</text>
        </g>`;
      })}
    </svg>`;
  }

  /* ---------------- spec as a collapsible tree ---------------- */
  function SpecTree({ spec, axisPaths }) {
    const marks = new Set(axisPaths || []);
    const walk = (v, path, k, depth) => {
      const isObj = v && typeof v === "object";
      const mark = marks.has(path);
      const key = k !== null ? html`<span class=${"k" + (mark ? " axis" : "")}>${k}</span>: ` : null;
      if (!isObj) {
        return html`<div class="leaf">${key}<span>${JSON.stringify(v)}</span>${mark ? html`<span class="axis-mark">axis</span>` : null}</div>`;
      }
      const entries = Array.isArray(v) ? v.map((x, i) => [i, x]) : Object.entries(v);
      const brief = Array.isArray(v) ? "[" + entries.length + "]" : "{" + entries.length + "}";
      return html`<details open=${depth < 2}>
        <summary>${key}<span class="faint">${brief}</span>${mark ? html`<span class="axis-mark">axis</span>` : null}</summary>
        ${entries.map(([ck, cv]) =>
          walk(cv, path ? path + (Array.isArray(v) ? "[" + ck + "]" : "." + ck) : String(ck), ck, depth + 1)
        )}
      </details>`;
    };
    if (!spec) return html`<div class="faint">No spec.</div>`;
    return html`<div class="spec">${Object.entries(spec).map(([k, v]) => walk(v, k, k, 1))}</div>`;
  }

  /* ---------------- sections ---------------- */
  function Section({ title, count, open, children, id }) {
    return html`<details class="section" open=${open !== false} id=${id}>
      <summary>${title}${count !== undefined && count !== null ? html` <span class="count">${count}</span>` : null}</summary>
      <div class="section-body">${children}</div>
    </details>`;
  }
  function Loading({ text }) {
    return html`<div class="loading-box"><div class="skeleton" style=${{ width: "60%", margin: "0 auto 8px" }}></div>${text || "Loading"}</div>`;
  }
  function ErrorBox({ error }) {
    return html`<div class="errbox" role="alert">${(error && error.message) || String(error)}</div>`;
  }

  SD.parts = {
    html, GROUPS, GROUP_LABEL, groupOf, total,
    fmtInt, fmtDur, fmtHours, fmtCpuH, fmtGB, fmtBytes, fmtAgo, fmtTime, short, keyText, parseTime,
    useNow, Icon, Logo, showTip, hideTip, CountsTip, StatusBar, Squares, Legend, Status,
    toast, copyText, Copy, IdChip, Cmd, ExtLink, isClusterPath, UseBar, Timeline, MiniGraph, SpecTree, Section, Loading, ErrorBox,
  };
})();
