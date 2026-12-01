// The D3 acceptance run (design 10.1): a scripted Playwright run of the interface on fixtures.
//
//   node tests/dash/web/acceptance.mjs [--out DIR] [--no-shots]
//
// Needs Node and the `playwright` package with its Chromium. Playwright is not a dependency of
// simmgr; point PLAYWRIGHT_DIR at a directory whose node_modules has it if it is not found from
// here. The run starts tests/dash/web/fixture_server.py itself (Python 3, standard library only)
// and exits 0 when every check holds, 1 otherwise.
//
// Checks: descend from the list of projects to a log tail and return by the breadcrumb; reorder
// two levels and see the tree regroup; apply a filter and copy it as a `simmgr select` command;
// reload an address and get the same view; screenshots of each level at 1600 and 1200 px in both
// themes; no network request other than to the API (and the page's own files).

import { createRequire } from "node:module";
import { spawn } from "node:child_process";
import { mkdirSync, readFileSync, existsSync } from "node:fs";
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
const OUT = resolve(opt("--out", join(ROOT, "tests/dash/web/screens")));
const SHOTS = !args.includes("--no-shots");

function loadPlaywright() {
  const paths = [process.env.PLAYWRIGHT_DIR, HERE, ROOT, process.cwd()].filter(Boolean);
  return require(require.resolve("playwright", { paths }));
}
const { chromium } = loadPlaywright();

/* ---------------- a tiny check harness ---------------- */
const results = [];
function check(name, ok, detail) {
  results.push({ name, ok: !!ok, detail });
  console.log((ok ? "PASS " : "FAIL ") + name + (detail ? "  (" + detail + ")" : ""));
}
async function step(name, fn) {
  try {
    await fn();
  } catch (e) {
    check(name, false, String(e && e.message ? e.message.split("\n")[0] : e));
  }
}

/* ---------------- the fixture server ---------------- */
function startServer(logPath) {
  return new Promise((ok, fail) => {
    const port = 18000 + Math.floor(Math.random() * 2000);
    const py = process.env.PYTHON || "python3";
    const p = spawn(py, [join(HERE, "fixture_server.py"), "--port", String(port), "--log", logPath], { stdio: ["ignore", "pipe", "pipe"] });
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

/* ---------------- helpers on the page ---------------- */
const crumbs = (page) => page.$$eval('[data-testid="crumbs"] > a, [data-testid="crumbs"] > span.crumb', (els) => els.map((e) => e.textContent.trim()));
const treeKeys = (page) => page.$$eval('[data-testid="tree"] tbody tr[data-key]', (els) => els.map((e) => e.getAttribute("data-depth") + ":" + e.getAttribute("data-key")));
const headerFirst = (page) => page.$eval('[data-testid="tree"] thead th', (e) => e.textContent.trim());
async function openRow(page, key, depth) {
  const row = page.locator(`[data-testid="tree"] tr[data-key="${key}"][data-depth="${depth}"]`);
  await row.locator("button.caret").click();
  await page.waitForSelector(`[data-testid="tree"] tr[data-depth="${depth + 1}"], [data-testid="tree"] tr.leaf`, { timeout: 5000 });
}
async function settle(page) {
  await page.waitForLoadState("networkidle");
  await page.waitForTimeout(150);
}

async function main() {
  mkdirSync(OUT, { recursive: true });
  const logPath = join(OUT, "requests.jsonl");
  try {
    require("node:fs").writeFileSync(logPath, "");
  } catch (e) {}
  const { proc, base } = await startServer(logPath);
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  await ctx.grantPermissions(["clipboard-read", "clipboard-write"], { origin: base });
  const page = await ctx.newPage();
  const requests = [];
  const errors = [];
  page.on("request", (r) => requests.push(r.url()));
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => m.type() === "error" && !/404/.test(m.text()) && errors.push(m.text()));

  /* 1. descend from the list of projects to a log tail, and return by the breadcrumb */
  await step("descend to a log tail and return by the breadcrumb", async () => {
    await page.goto(base + "/#/");
    await page.waitForSelector('.prow[data-pid="demo"]');
    await page.click('.prow[data-pid="demo"]');
    await page.waitForSelector('[data-testid="tree"] tr[data-key="am_from_rm"]');
    await openRow(page, "am_from_rm", 0);
    await openRow(page, "(none)", 1);
    await openRow(page, "0", 2);
    await openRow(page, "measure", 3);
    await page.click('[data-testid="tree"] tr.leaf[data-node="cc03msr000000003"]');
    await page.waitForSelector('[data-testid="node-panel"]');
    await page.click('[data-testid="attempts"] tr[data-attempt="cc03msr000000003_a1"]');
    await page.waitForSelector('[data-testid="log-lines"] .ln');
    const tail = await page.$eval('[data-testid="log-lines"]', (e) => e.textContent);
    const c = await crumbs(page);
    check("L0 → project → 4 levels → node → attempt → stderr tail", /MemoryError/.test(tail) && c[c.length - 1].endsWith("stderr"), "breadcrumb: " + c.join(" › "));
    await page.click('[data-testid="crumbs"] a[data-crumb="root"]');
    await page.waitForSelector('[data-testid="projects-page"]');
    check("breadcrumb returns to the list of projects", (await page.url()).endsWith("#/"));
    await page.goBack();
    await page.waitForSelector('[data-testid="attempt-panel"]');
    await page.click('[data-testid="crumbs"] a[data-crumb="project"]');
    await page.waitForSelector('[data-testid="panel"]', { state: "detached", timeout: 5000 });
    await page.waitForSelector('[data-testid="tree-page"]');
    const c2 = await crumbs(page);
    check("breadcrumb returns to the project, panel closed", c2.length === 2 && !page.url().includes("attempt="), c2.join(" › "));
  });

  /* 2. reorder two levels and see the tree regroup */
  await step("reorder two levels", async () => {
    await page.goto(base + "/#/p/demo");
    await page.waitForSelector('[data-testid="tree"] tr[data-key="am_from_rm"]');
    const before = await treeKeys(page);
    await page.locator('.chip[data-level="label.sweep"]').dragTo(page.locator('.chip[data-level="label.scenario"]'), { targetPosition: { x: 4, y: 10 } });
    await page.waitForSelector('[data-testid="tree"] tr[data-key="Large-Me"][data-depth="0"]', { timeout: 5000 });
    const after = await treeKeys(page);
    const chips = await page.$$eval('[data-testid="levels"] .chip', (els) => els.map((e) => e.getAttribute("data-level")));
    check("dragging sweep before scenario regroups the tree", chips[0] === "label.sweep" && chips[1] === "label.scenario" && (await headerFirst(page)) === "sweep",
      "levels " + chips.join(" › ") + "; rows " + before.join(",") + " → " + after.join(","));
    check("the address carries the new order", decodeURIComponent(page.url()).includes("by=label.sweep,label.scenario"));
  });

  /* 3. apply a filter and copy it as a `simmgr select` command */
  await step("filter and copy as simmgr select", async () => {
    await page.goto(base + "/#/p/demo");
    await page.waitForSelector('[data-testid="tree"] tr[data-key="rm"]');
    await page.fill('[data-testid="where"]', "status=failed");
    await page.press('[data-testid="where"]', "Enter");
    await page.waitForFunction(() => !document.querySelector('[data-testid="tree"] tr[data-key="rm"]'), null, { timeout: 5000 });
    const keys = await treeKeys(page);
    check("the filter narrows the tree", keys.length >= 1 && !keys.some((k) => k.endsWith(":rm")), "rows " + keys.join(","));
    await page.click('[data-testid="copy-select"]');
    await page.waitForTimeout(100);
    let clip = await page.evaluate(() => window.__lastCopied);
    try {
      clip = (await page.evaluate(() => navigator.clipboard.readText())) || clip;
    } catch (e) {}
    check("copied as a simmgr select command", clip === "simmgr select --project-config /scratch/demo/project/project_config.yaml --where 'status=failed'", clip);
    // the quick filter "failed" asks for the same thing
    await page.goto(base + "/#/p/demo");
    await page.click('[data-quick="failed"]');
    await page.waitForFunction(() => !document.querySelector('[data-testid="tree"] tr[data-key="rm"]'), null, { timeout: 5000 });
    check("the quick filter gives the same tree", JSON.stringify(await treeKeys(page)) === JSON.stringify(keys));
  });

  /* 4. reload an address and get the same view */
  await step("reload an address", async () => {
    const addr = base + '/#/p/demo?open=' + encodeURIComponent(JSON.stringify([["am_from_rm"], ["am_from_rm", null], ["am_from_rm", null, 0], ["am_from_rm", null, 0, "measure"]])) +
      "&study=s3a0000000000003&node=cc03msr000000003&attempt=cc03msr000000003_a1&log=out";
    await page.goto(addr);
    await page.waitForSelector('[data-testid="log-lines"] .ln');
    await settle(page);
    const view = async () => JSON.stringify({ c: await crumbs(page), t: await treeKeys(page), log: await page.$eval('[data-testid="log-lines"]', (e) => e.textContent), url: page.url() });
    const v1 = await view();
    await page.reload();
    await page.waitForSelector('[data-testid="log-lines"] .ln');
    await settle(page);
    const v2 = await view();
    check("the same address gives the same view after a reload", v1 === v2 && JSON.parse(v1).t.length >= 8, JSON.parse(v1).c.join(" › "));
  });

  /* 5. screenshots of each level at 1600 and 1200 px in both themes */
  const open = encodeURIComponent(JSON.stringify([["am_from_rm"], ["am_from_rm", null], ["am_from_rm", null, 0], ["am_from_rm", null, 0, "measure"]]));
  const views = [
    ["L0-projects", "/#/", '[data-testid="projects-page"]'],
    ["L1-project", "/#/p/demo", '[data-testid="tree"] tr[data-key="rm"]'],
    ["L2-tree", "/#/p/demo?open=" + open, '[data-testid="tree"] tr.leaf'],
    ["L2-zoomed", "/#/p/demo?path=" + encodeURIComponent('["am_from_rm"]') + "&open=" + encodeURIComponent('[["Large-Me"]]'), '[data-testid="here"]'],
    ["L3-study", "/#/p/demo?open=" + open + "&study=s3a0000000000003", '[data-testid="study-panel"]'],
    ["L4-node", "/#/p/demo?open=" + open + "&study=s3a0000000000003&node=cc03msr000000003", '[data-testid="node-panel"]'],
    ["L5-attempt-L6-log", "/#/p/demo?open=" + open + "&study=s3a0000000000003&node=cc03msr000000003&attempt=cc03msr000000003_a1", '[data-testid="log-lines"] .ln'],
  ];
  if (SHOTS) {
    await step("screenshots", async () => {
      let n = 0;
      for (const theme of ["light", "dark"]) {
        for (const width of [1600, 1200]) {
          const c2 = await browser.newContext({ viewport: { width, height: 1000 }, colorScheme: theme });
          await c2.addInitScript((t) => {
            try {
              localStorage.setItem("simmgr.dashboard.theme", t);
            } catch (e) {}
          }, theme);
          const p2 = await c2.newPage();
          p2.on("request", (r) => requests.push(r.url()));
          p2.on("pageerror", (e) => errors.push(e.message));
          for (const [name, path, sel] of views) {
            await p2.goto(base + path);
            await p2.waitForSelector(sel);
            await settle(p2);
            const got = await p2.evaluate(() => document.documentElement.getAttribute("data-theme"));
            if (got !== theme) throw new Error("theme " + got + " for " + name);
            await p2.screenshot({ path: join(OUT, `${name}-${width}-${theme}.png`) });
            n++;
          }
          await c2.close();
        }
      }
      check("screenshots of each level at 1600 and 1200 px in both themes", n === views.length * 4, n + " files in " + OUT);
    });
  }

  /* 6. no network request other than to the API and the page's own files */
  await step("network", async () => {
    const own = new Set(["/", "/index.html", "/style.css", "/data.js", "/parts.js", "/app.js", "/tree.js", "/node.js", "/plans.js", "/queue.js", "/plans.css", "/diagnostics.js", "/diagnostics.css",
      "/vendor/preact.umd.js", "/vendor/preact-hooks.umd.js", "/vendor/htm.umd.js"]);
    const bad = requests.filter((u) => {
      if (u.startsWith("data:")) return false;
      const x = new URL(u);
      if (x.origin !== base) return true;
      return !x.pathname.startsWith("/api/") && !own.has(x.pathname);
    });
    const api = requests.filter((u) => u.startsWith(base + "/api/")).length;
    check("no request other than to the API and the page's own files", bad.length === 0, bad.length ? "unexpected: " + [...new Set(bad)].join(" ") : requests.length + " requests, " + api + " to the API");
    const log = readFileSync(logPath, "utf8").trim().split("\n").filter(Boolean).map((l) => JSON.parse(l));
    const missing = [...new Set(log.filter((r) => r.status === 404 && !r.path.startsWith("/api/changed")).map((r) => r.path))];
    check("every API request had a fixture", missing.length === 0, missing.length ? missing.join(" ") : log.length + " served");
  });

  check("no script errors on the page", errors.length === 0, errors.slice(0, 3).join(" | "));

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
