// The D5 acceptance run (design 10.1): the problems, resources and results pages in a browser.
//
//   node tests/dash/web/acceptance_d5.mjs [--out DIR] [--no-shots] [--pilot URL --token T]
//
// On the fixtures (the fixture server, which this script starts): one instance of every problem of 4.1
// with its command; verdict counts that open the tree filtered to those nodes; the two scatter plots; the
// suggested config block last on the resources page, copied exactly; a tool's panel drawn as given;
// screenshots at 1600 and 1200 px in both themes. With --pilot URL (a running `python -m simmgr.dash
// serve`, read-only) and its --token: the same pages on the pilot, with the verdict counts on the page
// equal to those of the API, and the problems counts printed. Exits 0 when every check holds.
// Needs Node and the playwright package (PLAYWRIGHT_DIR), as acceptance.mjs does.

import { createRequire } from "node:module";
import { spawn } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(HERE, "../../..");
const args = process.argv.slice(2);
const opt = (name, dflt) => {
  const i = args.indexOf(name);
  return i >= 0 ? args[i + 1] : dflt;
};
const OUT = resolve(opt("--out", join(ROOT, "tests/dash/web/screens_d5")));
const SHOTS = !args.includes("--no-shots");
const PILOT = opt("--pilot", null);
const TOKEN = opt("--token", null);
const { chromium } = require(require.resolve("playwright", { paths: [process.env.PLAYWRIGHT_DIR, HERE, ROOT, process.cwd()].filter(Boolean) }));

const results = [];
function check(name, ok, detail) {
  results.push({ name, ok: !!ok });
  console.log((ok ? "PASS " : "FAIL ") + name + (detail ? "  (" + detail + ")" : ""));
}
async function step(name, fn) {
  try {
    await fn();
  } catch (e) {
    check(name, false, String(e && e.message ? e.message.split("\n")[0] : e));
  }
}

function startServer(logPath) {
  return new Promise((ok, fail) => {
    const port = 18000 + Math.floor(Math.random() * 2000);
    const p = spawn(process.env.PYTHON || "python3", [join(HERE, "fixture_server.py"), "--port", String(port), "--log", logPath], { stdio: ["ignore", "pipe", "pipe"] });
    let buf = "";
    p.stdout.on("data", (d) => {
      buf += d;
      const m = /http:\/\/127\.0\.0\.1:(\d+)\//.exec(buf);
      if (m) ok({ proc: p, base: m[0].replace(/\/$/, "") });
    });
    p.stderr.on("data", (d) => process.stderr.write(d));
    p.on("exit", (c) => fail(new Error("fixture server exited " + c)));
  });
}

const fixtures = (name) => JSON.parse(readFileSync(join(ROOT, "tests/dash/fixtures", name), "utf8"));
const settle = async (page) => {
  await page.waitForLoadState("networkidle");
  await page.waitForTimeout(150);
};
const CODES = ["oom", "timeout", "at_ceiling", "tool_error", "attempts_exhausted", "blocked", "finished_with_errors", "plan_partly_submitted",
  "stale_claim", "ended_not_collected", "pending_long", "other_version", "time_capped", "sidecar_error"];
const WITH_COMMAND = ["oom", "timeout", "tool_error", "attempts_exhausted", "plan_partly_submitted", "stale_claim", "ended_not_collected", "other_version"];

async function fixtureChecks(browser, base, requests, errors) {
  const ctx = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  await ctx.grantPermissions(["clipboard-read", "clipboard-write"], { origin: base });
  const page = await ctx.newPage();
  page.on("request", (r) => requests.push(r.url()));
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => m.type() === "error" && !/404/.test(m.text()) && errors.push(m.text()));

  await step("problems: one of each, with its command", async () => {
    await page.goto(base + "/#/p/demo/problems");
    await page.waitForSelector('[data-testid="problem"]');
    const got = await page.$$eval('[data-testid="problem"]', (els) => els.map((e) => ({ code: e.dataset.code, cmd: !!e.querySelector(".cmd code") })));
    const codes = got.map((g) => g.code);
    check("every problem of 4.1 is listed once", CODES.every((c) => codes.filter((x) => x === c).length === 1) && codes.length === CODES.length, codes.join(","));
    check("each problem the design gives a command for shows it, the others say there is nothing to type",
      got.every((g) => g.cmd === WITH_COMMAND.includes(g.code)), got.filter((g) => g.cmd !== WITH_COMMAND.includes(g.code)).map((g) => g.code).join(",") || "all agree");
    const oom = await page.$eval('[data-testid="problem"][data-code="oom"] .cmd code', (e) => e.textContent);
    check("the retry command carries the config path and the policy", /simmgr plan --project-config \S+ .*--retry-policy oom/.test(oom), oom.slice(0, 90));
  });

  await step("problems: open in the tree, open a node, filter by type", async () => {
    await page.goto(base + "/#/p/demo/problems");
    await page.waitForSelector('[data-testid="problem"]');
    await page.click('[data-testid="problem"][data-code="oom"] [data-testid="open-in-tree"]');
    await page.waitForSelector('[data-testid="tree-page"]');
    check("Open in the tree filters the tree by the problem's expression", decodeURIComponent(page.url()).includes("where=status=failed_oom"), decodeURIComponent(page.url()).split("#")[1]);
    await page.goto(base + "/#/p/demo/problems");
    await page.waitForSelector('[data-testid="problem"]');
    await page.click('[data-testid="problem"][data-code="oom"] a.idlink');
    await page.waitForSelector('[data-testid="node-panel"]');
    check("a node named in a problem opens its panel", page.url().includes("node=cc03msr000000003"));
    await page.goto(base + "/#/p/demo/problems");
    await page.waitForSelector('[data-testid="problem"]');
    await page.click('[data-code-filter="blocked"]');
    check("a type can be switched off", (await page.$$('[data-testid="problem"][data-code="blocked"]')).length === 0);
  });

  await step("problems across projects", async () => {
    await page.goto(base + "/#/problems");
    await page.waitForSelector('[data-testid="problem"] a.tag');
    check("the all-projects list names each problem's project", (await page.$$eval('[data-testid="problem"] a.tag', (e) => e.map((x) => x.textContent))).every((t) => t === "demo"));
  });

  await step("resources: verdicts open the tree", async () => {
    await page.goto(base + "/#/p/demo/resources");
    await page.waitForSelector('[data-testid="verdicts"]');
    const want = fixtures("resources.json");
    const cell = async (kind, verdict) => Number(await page.$eval(`[data-testid="verdicts"] tr[data-kind="${kind}"] td[data-verdict="${verdict}"]`, (e) => e.textContent.replace(/[^0-9].*$/, "")));
    const ok = [];
    for (const k of want.kinds) for (const [v, n] of Object.entries(k.verdicts)) ok.push((await cell(k.kind, v)) === n);
    check("the verdict counts are those of the response", ok.length > 0 && ok.every(Boolean), ok.length + " cells");
    await page.click('[data-testid="verdicts"] tr[data-kind="measure"] td[data-verdict="oom"] a');
    await page.waitForSelector('[data-testid="tree-page"]');
    check("a count opens the tree filtered to those nodes", decodeURIComponent(page.url().replace(/\+/g, " ")).includes("where=kind=measure and verdict=oom"), decodeURIComponent(page.url()).split("#")[1]);
  });

  await step("resources: scatter plots, kinds, the block", async () => {
    await page.goto(base + "/#/p/demo/resources");
    await page.waitForSelector('[data-testid="scatter-time"] circle');
    const want = fixtures("resources.json");
    const nPoints = want.kinds.reduce((s, k) => s + k.points.length, 0);
    const drawn = await page.$$eval('[data-testid="scatter-time"] g.pt', (e) => e.length);
    check("the time plot draws one marker per attempt", drawn === nPoints, drawn + " of " + nPoints);
    const lines = await page.$$eval('[data-testid="scatter-time"] line.equality', (e) => e.length);
    check("the line of equality and the allocation are drawn", lines === 1 && (await page.$$eval('[data-testid="scatter-time"] line.alloc', (e) => e.length)) > 0);
    await page.click('[data-testid="kind-legend"] [data-kind="measure"]');
    const after = await page.$$eval('[data-testid="scatter-time"] g.pt', (e) => e.length);
    check("switching a kind off removes its markers", after === nPoints - want.kinds.find((k) => k.kind === "measure").points.length, after + " left");
    const hollow = await page.$$eval('[data-testid="scatter-memory"] g.pt circle[fill="var(--surface)"]', (e) => e.length);
    check("a group peak is drawn hollow", hollow === want.kinds.reduce((s, k) => s + k.points.filter((p) => p.max_rss_source === "group_peak" && p.predicted_ram_gb > 0).length, 0), hollow + " hollow");
    const last = await page.$$eval('[data-testid="resources-page"] > section', (els) => els[els.length - 1].querySelector('[data-testid="suggested-yaml"]') !== null);
    check("the page ends with the block to paste into the next run's config", last);
    await page.click('[data-testid="suggested-yaml"] button.copy');
    await page.waitForTimeout(100);
    let clip = await page.evaluate(() => window.__lastCopied);
    check("the block is copied exactly", clip === want.suggested_yaml);
    const text = await page.$eval('[data-testid="suggested-yaml"] code', (e) => e.textContent);
    check("the block holds the predictions, not the ceiling", /resources:\n {2}kinds:/.test(text) && !/max_job_time_minutes/.test(text));
    check("an at-least figure is marked", (await page.$$('[data-testid="suggestions"] .atleast')).length >= 1);
    check("the ceiling notice is a separate line with the lines to change", (await page.$('[data-testid="ceiling-notice"] .cmd code')) !== null);
  });

  await step("results: kinds, groups, a panel as given", async () => {
    await page.goto(base + "/#/p/demo/results");
    await page.waitForSelector('[data-testid="panel"]');
    const want = fixtures("results.json");
    const row = await page.$eval('[data-testid="results-kinds"] tr[data-kind="measure"]', (e) => e.textContent.replace(/\s+/g, " "));
    const m = want.kinds.find((k) => k.kind === "measure");
    check("records and error rows per kind", row.includes(String(m.n_records)), row);
    const groups = await page.$$eval('[data-testid="results-groups"] tbody tr', (e) => e.map((x) => x.dataset.key));
    check("one row per group of the tree's first level", groups.join(",") === fixtures("results_by_scenario.json").groups.map((g) => g.key).join(","), groups.join(","));
    const panel = want.panels[0];
    const tiles = await page.$$eval('[data-testid="panel"] .tile', (e) => e.map((x) => x.textContent.replace(/\s+/g, " ").trim()));
    check("the panel's tiles are drawn", panel.tiles.every((t, i) => tiles[i] && tiles[i].includes(t.label) && tiles[i].includes(String(t.value))), tiles.join(" | "));
    const rows = await page.$$eval('[data-testid="panel"] tbody tr', (e) => e.length);
    const href = await page.$eval('[data-testid="panel"] tbody a', (e) => e.getAttribute("href"));
    check("the panel's table rows and links are drawn as given", rows === panel.tables[0].rows.length && href === panel.tables[0].rows[0][0].href, rows + " rows");
    const link = await page.$eval('[data-testid="panel"] .links a', (e) => e.getAttribute("href"));
    check("the panel's links are drawn", link === panel.links[0].href);
  });

  const views = [
    ["problems", "/#/p/demo/problems", '[data-testid="problem"]'],
    ["problems-all", "/#/problems", '[data-testid="problem"]'],
    ["resources", "/#/p/demo/resources", '[data-testid="suggested-yaml"]'],
    ["results", "/#/p/demo/results", '[data-testid="panel"]'],
  ];
  if (SHOTS) {
    await step("screenshots on the fixtures", async () => {
      let n = 0;
      for (const theme of ["light", "dark"]) for (const width of [1600, 1200]) {
        const c2 = await browser.newContext({ viewport: { width, height: 1000 }, colorScheme: theme });
        await c2.addInitScript((t) => { try { localStorage.setItem("simmgr.dashboard.theme", t); } catch (e) {} }, theme);
        const p2 = await c2.newPage();
        p2.on("request", (r) => requests.push(r.url()));
        p2.on("pageerror", (e) => errors.push(e.message));
        for (const [name, path, sel] of views) {
          await p2.goto(base + path);
          await p2.waitForSelector(sel);
          await settle(p2);
          await p2.screenshot({ path: join(OUT, `fixture-${name}-${width}-${theme}.png`), fullPage: true });
          n++;
        }
        await c2.close();
      }
      check("screenshots of the pages at 1600 and 1200 px in both themes", n === views.length * 4, n + " files in " + OUT);
    });
  }
  await ctx.close();
}

async function pilotChecks(browser, base, token, errors) {
  const ctx = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  const page = await ctx.newPage();
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  await page.goto(base + "/?token=" + encodeURIComponent(token));
  const api = (path) => page.evaluate(async (p) => (await fetch(p)).json(), path);
  const pid = (await api("/api/projects")).projects.find((p) => p.readable !== false).id;
  await step("pilot: the resources page equals the API", async () => {
    const res = await api(`/api/p/${pid}/resources`);
    await page.goto(base + `/#/p/${pid}/resources`);
    await page.waitForSelector('[data-testid="verdicts"]');
    const totals = await page.$$eval('[data-testid="verdicts"] td[data-total]', (e) => Object.fromEntries(e.map((x) => [x.dataset.total, Number(x.textContent.replace(/[^0-9].*$/, ""))])));
    check("the verdict totals on the page equal the response (which equals the plans' assessment files, tested in pytest)", JSON.stringify(totals) === JSON.stringify(res.verdicts), JSON.stringify(totals));
    const yaml = await page.$eval('[data-testid="suggested-yaml"] code', (e) => e.textContent);
    check("the suggested block is the response's block", yaml.trim() === res.suggested_yaml.trim());
    const n = await page.$$eval('[data-testid="scatter-time"] g.pt', (e) => e.length);
    check("the time plot draws the attempts that have a prediction", n > 0, n + " markers");
  });
  await step("pilot: problems", async () => {
    const probs = await api(`/api/p/${pid}/problems`);
    await page.goto(base + `/#/p/${pid}/problems`);
    await page.waitForSelector('[data-testid="problem"], [data-testid="no-problems"]');
    const shown = await page.$$eval('[data-testid="problem"]', (e) => e.map((x) => x.dataset.code));
    check("the page lists every problem of the response", shown.length === probs.problems.length, probs.problems.map((p) => p.code + ":" + p.count).join(", ") || "none");
  });
  await step("pilot: results", async () => {
    await page.goto(base + `/#/p/${pid}/results`);
    await page.waitForSelector('[data-testid="results-kinds"]');
    check("results render", (await page.$$('[data-testid="results-kinds"] tbody tr')).length >= 2);
  });
  if (SHOTS) {
    for (const theme of ["light", "dark"]) for (const width of [1600, 1200]) {
      const c2 = await browser.newContext({ viewport: { width, height: 1000 }, colorScheme: theme });
      await c2.addInitScript((t) => { try { localStorage.setItem("simmgr.dashboard.theme", t); } catch (e) {} }, theme);
      const p2 = await c2.newPage();
      await p2.goto(base + "/?token=" + encodeURIComponent(token));
      for (const [name, page_, sel] of [["problems", "problems", '[data-testid="problem"], [data-testid="no-problems"]'], ["resources", "resources", '[data-testid="suggested-yaml"]'], ["results", "results", '[data-testid="results-kinds"]']]) {
        await p2.goto(base + `/#/p/${pid}/${page_}`);
        await p2.waitForSelector(sel);
        await settle(p2);
        await p2.screenshot({ path: join(OUT, `pilot-${name}-${width}-${theme}.png`), fullPage: true });
      }
      await c2.close();
    }
    check("pilot screenshots written", true, OUT);
  }
  await ctx.close();
}

async function main() {
  mkdirSync(OUT, { recursive: true });
  const logPath = join(OUT, "requests_d5.jsonl");
  writeFileSync(logPath, "");
  const { proc, base } = await startServer(logPath);
  const browser = await chromium.launch();
  const requests = [];
  const errors = [];
  await fixtureChecks(browser, base, requests, errors);
  await step("network", async () => {
    const own = new Set(["/", "/index.html", "/style.css", "/diagnostics.css", "/plans.css", "/plans.js", "/queue.js", "/data.js", "/parts.js", "/app.js", "/tree.js", "/node.js", "/diagnostics.js",
      "/vendor/preact.umd.js", "/vendor/preact-hooks.umd.js", "/vendor/htm.umd.js"]);
    const bad = requests.filter((u) => {
      if (u.startsWith("data:")) return false;
      const x = new URL(u);
      return x.origin !== base || (!x.pathname.startsWith("/api/") && !own.has(x.pathname));
    });
    check("no request other than to the API and the page's own files", bad.length === 0, bad.length ? [...new Set(bad)].join(" ") : requests.length + " requests");
    const log = readFileSync(logPath, "utf8").trim().split("\n").filter(Boolean).map((l) => JSON.parse(l));
    const missing = [...new Set(log.filter((r) => r.status === 404 && !r.path.startsWith("/api/changed")).map((r) => r.path))];
    check("every API request had a fixture", missing.length === 0, missing.join(" ") || log.length + " served");
  });
  if (PILOT) await pilotChecks(browser, PILOT.replace(/\/$/, ""), TOKEN, errors);
  check("no script errors on the pages", errors.length === 0, errors.slice(0, 3).join(" | "));
  await browser.close();
  proc.kill();
  const failed = results.filter((r) => !r.ok);
  console.log(`\n${results.length - failed.length}/${results.length} checks passed`);
  process.exit(failed.length ? 1 : 0);
}
main().catch((e) => {
  console.error(e);
  process.exit(1);
});
