/* data.js: the one way the interface reads data (design section 5).
 *
 * In a live server every read is a GET to /api/...; in a static export the same reads are
 * looked up in window.SIMMGR_EXPORT, which the export writes as a script loaded before this one:
 *
 *   window.SIMMGR_EXPORT = {
 *     schema: "simmgr.dashboard_export/1", taken_at: "...",
 *     responses: {"/api/projects": {...}, "/api/p/<pid>/tree?by=...": {...}, ...}
 *   }
 *
 * Keys are the request URL as built by url() below, so the export and the page agree by
 * construction. Everything here is plain script on the SD namespace (no modules), so the page
 * also opens from disk.
 */
(function () {
  "use strict";
  const SD = (window.SD = window.SD || {});
  const { useState, useEffect, useRef } = preactHooks;

  const EXPORT = window.SIMMGR_EXPORT || null;
  const mode = EXPORT ? "static" : "live";

  /** Features an export cannot offer; the interface hides them. */
  const STATIC_CANNOT = new Set(["logs", "custom_levels", "filter", "refresh", "poll", "find"]);
  function can(feature) {
    return mode === "live" || !STATIC_CANNOT.has(feature);
  }

  /** Build a request URL with its query in a stable order (sorted keys, empty values dropped).
   * @param {string} route  for example "/api/p/pilot/tree"
   * @param {Object<string, any>} [params]
   */
  function url(route, params) {
    const q = new URLSearchParams();
    Object.keys(params || {})
      .sort()
      .forEach((k) => {
        const v = params[k];
        if (v === undefined || v === null || v === "") return;
        if (Array.isArray(v)) {
          if (!v.length) return;
          q.set(k, v.join(","));
        } else q.set(k, String(v));
      });
    const s = q.toString();
    return s ? route + "?" + s : route;
  }

  /** A tree path is always sent, as a JSON array, since group keys may be any string, a number,
   * or null for "(none)". */
  function pathParam(path) {
    return JSON.stringify(path || []);
  }

  class ApiError extends Error {
    constructor(status, message, detail) {
      super(message);
      this.status = status;
      this.detail = detail;
    }
  }

  const cache = new Map(); // url -> {at, data}
  const inflight = new Map();

  /** GET one response. Cached per URL until invalidate() is called for its project.
   * @returns {Promise<any>}
   */
  function get(route, params, opts) {
    const u = url(route, params);
    if (EXPORT) {
      const hit = EXPORT.responses && EXPORT.responses[u];
      if (hit === undefined) return Promise.reject(new ApiError(404, "This view is not part of the static export: filtered trees, custom levels and logs need the live server (simmgr dashboard).", u));
      return Promise.resolve(hit);
    }
    if (!(opts && opts.fresh) && cache.has(u)) return Promise.resolve(cache.get(u).data);
    if (inflight.has(u)) return inflight.get(u);
    const p = fetch(u, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(async (r) => {
        let body = null;
        try {
          body = await r.json();
        } catch (e) {
          body = null;
        }
        if (!r.ok) {
          const msg =
            (body && body.error && body.error.message) ||
            (r.status === 401 || r.status === 403
              ? "This page needs its access token: open the address that `simmgr dashboard` printed."
              : "The server answered " + r.status);
          throw new ApiError(r.status, msg, body);
        }
        cache.set(u, { at: Date.now(), data: body });
        return body;
      })
      .finally(() => inflight.delete(u));
    inflight.set(u, p);
    return p;
  }

  /** Forget cached responses, for one project or all. */
  function invalidate(pid) {
    if (!pid) return cache.clear();
    const pre = "/api/p/" + encodeURIComponent(pid) + "/";
    for (const k of Array.from(cache.keys())) if (k.startsWith(pre)) cache.delete(k);
    cache.delete("/api/projects");
  }

  /** The routes of design section 7.4, in one place. */
  const P = (pid) => "/api/p/" + encodeURIComponent(pid);
  const api = {
    projects: () => get("/api/projects"),
    summary: (pid) => get(P(pid) + "/summary"),
    dimensions: (pid) => get(P(pid) + "/dimensions"),
    tree: (pid, q) =>
      get(P(pid) + "/tree", {
        by: q.by,
        unit: q.unit,
        where: q.where,
        path: pathParam(q.path),
        sort: q.sort,
      }),
    study: (pid, id) => get(P(pid) + "/study/" + encodeURIComponent(id)),
    node: (pid, id) => get(P(pid) + "/node/" + encodeURIComponent(id)),
    attempt: (pid, id) => get(P(pid) + "/attempt/" + encodeURIComponent(id)),
    log: (pid, attempt, stream, tail) => get(P(pid) + "/log", { attempt, stream, tail }),
    plans: (pid) => get(P(pid) + "/plans"),
    plan: (pid, id) => get(P(pid) + "/plan/" + encodeURIComponent(id)),
    planArray: (pid, id, array) => get(P(pid) + "/plan/" + encodeURIComponent(id) + "/array/" + encodeURIComponent(array)),
    queue: () => get("/api/queue", {}, { fresh: true }), // Slurm's state: always asked again (the server rate-limits Slurm)
    changed: (since) => get("/api/changed", { since }, { fresh: true }),
    refresh: () => get("/api/refresh", {}, { fresh: true }),
    find: (q) => get("/api/find", { q }, { fresh: true }),
  };

  /* ---------- polling: ask every 15 s whether anything changed, only while visible ---------- */
  const listeners = new Set();
  let since = null;
  let timer = null;
  async function poll() {
    if (!can("poll") || document.hidden) return;
    try {
      const r = await api.changed(since);
      if (r && r.fingerprints) since = JSON.stringify(r.fingerprints);
      const changed = (r && r.changed) || [];
      if (changed.length) {
        changed.forEach((pid) => invalidate(pid));
        listeners.forEach((fn) => fn(changed));
      }
    } catch (e) {
      /* a failed poll is retried at the next tick */
    }
  }
  function startPolling() {
    if (timer || !can("poll")) return;
    poll();
    timer = setInterval(poll, 15000);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) poll();
    });
  }
  function onChanged(fn) {
    listeners.add(fn);
    return () => listeners.delete(fn);
  }

  /** Hook: run an api call when its key changes; {data, error, loading}.
   * The previous data stays visible while a new request is in flight, so views do not flash.
   * @param {() => Promise<any>} fn
   * @param {any[]} deps
   */
  function useApi(fn, deps) {
    const [st, set] = useState({ data: null, error: null, loading: true });
    const seq = useRef(0);
    useEffect(() => {
      const n = ++seq.current;
      set((s) => ({ data: s.data, error: null, loading: true }));
      let p;
      try {
        p = fn();
      } catch (e) {
        p = Promise.reject(e);
      }
      if (!p) {
        set({ data: null, error: null, loading: false });
        return;
      }
      p.then(
        (data) => n === seq.current && set({ data, error: null, loading: false }),
        (error) => n === seq.current && set({ data: null, error, loading: false })
      );
    }, deps);
    return st;
  }

  const takenAt = EXPORT ? EXPORT.taken_at || null : null;
  SD.data = { mode, takenAt, can, url, get, api, invalidate, startPolling, onChanged, useApi, ApiError, pathParam };
})();
