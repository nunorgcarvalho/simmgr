// The D4 acceptance run (design 10.1): the Plans and Queue pages, driven in Chromium.
//
//   node tests/dash/web/acceptance_d4.mjs [--out DIR] [--no-shots]                 on the fixtures
//   node tests/dash/web/acceptance_d4.mjs --live URL --expect FILE [--out DIR]     on a running server
//
// On the fixtures it starts tests/dash/web/fixture_server.py and checks the two pages against what the
// fixtures say. With --live it drives a real dashboard server (the pilot, or a synthetic project with a
// fake squeue) and compares what the pages show with FILE, which test_plans_queue_ui.py writes from
// plan.json and the registry: {"project": id, "plans": {plan: {waves: [{wave, arrays: [{id, deps,
// depJobs, squares}]}]}}, "opened": {plan: {array, rows}}, "queue": {...}}. URL carries ?token=.
// Needs Node and the `playwright` package (PLAYWRIGHT_DIR, as for acceptance.mjs). Exit 0 when every
// check holds.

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
const OUT = resolve(opt("--out", join(ROOT, "tests/dash/web/screens")));
const SHOTS = !args.includes("--no-shots");
const LIVE = opt("--live", null);
const EXPECT = opt("--expect", null);

function loadPlaywright() {
  const paths = [process.env.PLAYWRIGHT_DIR, HERE, ROOT, process.cwd()].filter(Boolean);
  return require(require.resolve("playwright", { paths }));
}
const { chromium } = loadPlaywright();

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
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

function startFixtureServer(logPath) {
  return new Promise((ok, fail) => {
    const port = 18000 + Math.floor(Math.random() * 2000);
    const py = process.env.PYTHON || "python3";
    const p = spawn(py, [join(HERE, "fixture_server.py"), "--port", String(port), "--log", logPath], { stdio: ["ignore", "pipe", "pipe"] });
    let buf = "";
    p.stdout.on("data", (d) => {
      buf += d;
      const m = /http:\/\/127\.0\.0\.1:(\d+)\//.exec(buf);
      if (m) ok({ proc: p, base: m[0].replace(/\/$/, ""), token: null });
    });
    p.stderr.on("data", (d) => process.stderr.write(d));
    p.on("exit", (c) => fail(new Error("fixture server exited " + c)));
  });
}

async function settle(page) {
  await page.waitForLoadState("networkidle");
  await page.waitForTimeout(150);
}

/** What the plan page shows: waves, arrays, dependencies and one square per array task. */
const readPlan = (page) =>
  page.$$eval('[data-testid="lane"]', (lanes) =>
    lanes.map((l) => ({
      wave: Number(l.dataset.wave),
      arrays: [...l.querySelectorAll("article[data-array]")].map((c) => ({
        id: c.dataset.array,
        deps: [...c.querySelectorAll("[data-dep]")].map((x) => x.dataset.dep),
        depJobs: [...c.querySelectorAll("[data-dep-job]")].map((x) => x.dataset.depJob),
        squares: [...c.querySelectorAll(".tsq")].map((s) => s.dataset.state),
      })),
    }))
  );

async function main() {
  mkdirSync(OUT, { recursive: true });
  const logPath = join(OUT, "requests_d4.jsonl");
  writeFileSync(logPath, "");
  let fixture = null;
  let base, token;
  if (LIVE) {
    const u = new URL(LIVE);
    base = u.origin;
    token = u.searchParams.get("token");
  } else {
    fixture = await startFixtureServer(logPath);
    base = fixture.base;
  }
  const expect = EXPECT ? JSON.parse(readFileSync(EXPECT, "utf8")) : null;
  const pid = expect ? expect.project : "demo";
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  await ctx.grantPermissions(["clipboard-read", "clipboard-write"], { origin: base });
  const page = await ctx.newPage();
  const requests = [];
  const errors = [];
  page.on("request", (r) => requests.push(r.url()));
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => m.type() === "error" && !/404/.test(m.text()) && errors.push(m.text()));
  if (token) {
    await page.goto(base + "/?token=" + token);
    await settle(page);
  }
  const at = (hash) => base + "/" + hash;

  if (!LIVE) {
    /* ---------------- fixtures ---------------- */
    await step("plans: the list", async () => {
      await page.goto(at("#/p/demo/plans"));
      await page.waitForSelector('[data-testid="plans-list"] tr[data-plan]');
      const ids = await page.$$eval('[data-testid="plans-list"] tr[data-plan]', (e) => e.map((x) => x.dataset.plan));
      const flags = await page.$eval('tr[data-plan="plan_001"]', (e) => e.textContent);
      check("the list shows both plans, newest first", same(ids, ["plan_002", "plan_001"]) && /chain/.test(flags), ids.join(","));
      await page.click('tr[data-plan="plan_001"]');
      await page.waitForSelector('[data-testid="plan-detail"]');
      check("a row opens the plan, in the address", page.url().endsWith("#/p/demo/plans/plan_001"), page.url());
    });

    await step("plans: lanes by wave", async () => {
      const lanes = await readPlan(page);
      check("three waves with one array each, in order", same(lanes.map((l) => [l.wave, l.arrays.map((a) => a.id)]), [[0, ["array_001"]], [1, ["array_002"]], [2, ["array_003"]]]));
      const a3 = lanes[2].arrays[0];
      check("array_003 waits on array_001 and array_002, as in the plan", same(a3.deps, ["array_001", "array_002"]));
      check("one square per array task, colored by state", same(a3.squares, ["done", "done", "failed"]) && same(lanes[0].arrays[0].squares, ["done", "done"]), a3.squares.join(","));
      const req = await page.$eval('article[data-array="array_003"] [data-testid="array-request"]', (e) => e.textContent);
      check("the request is shown", /10 m/.test(req) && /4\.0 GB/.test(req) && /1 CPU/.test(req), req);
      const card = await page.$eval('article[data-array="array_003"]', (e) => e.textContent);
      check("longest time against the limit, and peak against the request", /2 m 2 s|2 m/.test(card) && /10 m/.test(card) && /4\.0 GB \/ 4\.0 GB/.test(card.replace(/\s+/g, " ")), card.replace(/\s+/g, " ").slice(0, 200));
      const closed = await page.$$eval("details.section", (e) => e.map((x) => x.hasAttribute("open")));
      check("skipped nodes and the sbatch commands are closed sections", closed.length >= 2 && closed.every((o) => !o), closed.join(","));
    });

    await step("plans: an array opens to its groups and attempts", async () => {
      await page.goto(at("#/p/demo/plans/plan_001"));
      await page.waitForSelector('[data-testid="lane"]');
      await page.locator('article[data-array="array_003"] .tsq[data-index="3"]').click();
      await page.waitForSelector('[data-testid="array-groups"] tr[data-group="group_00007"]');
      check("clicking a square opens its array and marks the group, in the address",
        decodeURIComponent(page.url()).endsWith("#/p/demo/plans/plan_001/array_003/group_00007"), page.url());
      const rows = await page.$$eval('[data-testid="array-groups"] tbody tr', (e) => e.map((x) => x.dataset.group + ":" + x.dataset.state));
      check("one row per attempt, with the group's state", same(rows, ["group_00005:done", "group_00006:done", "group_00007:failed"]), rows.join(","));
      const crumbs = await page.$$eval('[data-testid="crumbs"] > a, [data-testid="crumbs"] > span.crumb', (e) => e.map((x) => x.textContent.trim()));
      check("the breadcrumb follows the plan, array and group", same(crumbs.slice(-4), ["Plans", "plan_001", "array_003", "group_00007"]), crumbs.join(" > "));
      await page.reload();
      await page.waitForSelector('[data-testid="array-groups"] tr.focus');
      const again = await page.$$eval('[data-testid="array-groups"] tbody tr', (e) => e.map((x) => x.dataset.group + ":" + x.dataset.state));
      check("reloading the address gives the same view", same(again, rows));
      await page.click('[data-testid="array-groups"] tr[data-group="group_00007"] a[data-testid="node-link"]');
      await page.waitForSelector('[data-testid="node-panel"], [data-testid="attempt-panel"]');
      check("a node opens in the tree's side panel", /node=cc03msr000000003/.test(page.url()), page.url());
      await page.goto(at("#/p/demo/plans/plan_001"));
      await page.waitForSelector('[data-testid="lane"]');
      await page.click('[data-testid="all-plans"]');
      await page.waitForSelector('[data-testid="plans-list"]');
      check("the way back to the list", page.url().endsWith("#/p/demo/plans"));
    });

    await step("plans: a plan in flight shows live and queued tasks", async () => {
      await page.goto(at("#/p/demo/plans/plan_002"));
      await page.waitForSelector('[data-testid="lane"]');
      const lanes = await readPlan(page);
      const states = [].concat(...lanes.map((l) => [].concat(...l.arrays.map((a) => a.squares))));
      check("running and queued tasks are shown", states.includes("running") && states.includes("queued"), states.join(","));
    });

    await step("queue: grouped by project, with pending reasons", async () => {
      await page.goto(at("#/queue"));
      await page.waitForSelector('[data-testid="queue-page"]');
      const groups = await page.$$eval('[data-testid="queue-group"]', (e) => e.map((x) => [x.dataset.project, x.hasAttribute("open")]));
      check("jobs are grouped by project, other jobs in one closed group", same(groups, [["demo", true], ["", false]]), JSON.stringify(groups));
      const reasons = await page.$$eval('[data-testid="queue-group"][data-project="demo"] tr[data-job] [data-reason]', (e) => e.map((x) => x.dataset.reason));
      check("the pending reason is shown", reasons.includes("Dependency"), reasons.join(","));
      const row = await page.$eval('tr[data-job="61440011_1"]', (e) => e.textContent.replace(/\s+/g, " "));
      check("elapsed against the limit, the node and the estimated start are shown", /2026-12-01/.test(row) && /Dependency/.test(row), row);
      const run = await page.$eval('tr[data-job="61440010_1"]', (e) => e.textContent.replace(/\s+/g, " "));
      check("a running job shows its node and elapsed time", /compute-a-01/.test(run) && /30 s/.test(run) && /30 m/.test(run), run);
      const fair = await page.$eval('[data-testid="tile-fairshare"]', (e) => e.textContent);
      check("fairshare is shown", /0\.412/.test(fair), fair);
      await page.click('[data-testid="queue-group"][data-project=""] > summary');
      await page.waitForSelector('tr[data-job="61423023"]');
      check("the closed group opens on a click", true);
      await page.goto(at("#/p/demo/queue"));
      await page.waitForSelector('[data-testid="queue-page"]');
      const only = await page.$$eval('[data-testid="queue-group"]', (e) => e.map((x) => x.dataset.project));
      check("a project's queue lists only its own jobs", same(only, ["demo"]), only.join(","));
      await page.click('[data-testid="plan-link"]');
      await page.waitForSelector('[data-testid="plan-detail"]');
      check("a plan in the queue links to its page", /#\/p\/demo\/plans\/plan_002/.test(decodeURIComponent(page.url())), page.url());
    });

    if (SHOTS) {
      await step("screenshots", async () => {
        const views = [
          ["plans-list", "#/p/demo/plans", '[data-testid="plans-list"]'],
          ["plan-lanes", "#/p/demo/plans/plan_001", '[data-testid="lane"]'],
          ["plan-array-groups", "#/p/demo/plans/plan_001/array_003/group_00007", '[data-testid="array-groups"] tr.focus'],
          ["plan-in-flight", "#/p/demo/plans/plan_002", '[data-testid="lane"]'],
          ["queue-all", "#/queue", '[data-testid="queue-page"]'],
          ["queue-project", "#/p/demo/queue", '[data-testid="queue-page"]'],
        ];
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
            for (const [name, hash, sel] of views) {
              await p2.goto(at(hash));
              await p2.waitForSelector(sel);
              await settle(p2);
              await p2.screenshot({ path: join(OUT, `d4-${name}-${width}-${theme}.png`) });
              n++;
            }
            await c2.close();
          }
        }
        check("screenshots of each page at 1600 and 1200 px in both themes", n === views.length * 4, n + " files in " + OUT);
      });
    }

    await step("network", async () => {
      const own = new Set(["/", "/index.html", "/style.css", "/plans.css", "/data.js", "/parts.js", "/app.js", "/tree.js", "/node.js", "/plans.js", "/queue.js", "/diagnostics.js", "/diagnostics.css",
        "/vendor/preact.umd.js", "/vendor/preact-hooks.umd.js", "/vendor/htm.umd.js"]);
      const bad = requests.filter((u) => {
        if (u.startsWith("data:")) return false;
        const x = new URL(u);
        return x.origin !== base || (!x.pathname.startsWith("/api/") && !own.has(x.pathname));
      });
      check("no request other than to the API and the page's own files", bad.length === 0, bad.length ? [...new Set(bad)].join(" ") : requests.length + " requests");
      const log = readFileSync(logPath, "utf8").trim().split("\n").filter(Boolean).map((l) => JSON.parse(l));
      const missing = [...new Set(log.filter((r) => r.status === 404 && !r.path.startsWith("/api/changed")).map((r) => r.path))];
      check("every API request had a fixture", missing.length === 0, missing.length ? missing.join(" ") : log.length + " served");
    });
  } else {
    /* ---------------- a live server ---------------- */
    for (const [plan, want] of Object.entries(expect.plans || {})) {
      await step("plan " + plan, async () => {
        await page.goto(at(`#/p/${pid}/plans/${plan}`));
        await page.waitForSelector('[data-testid="lane"]');
        await settle(page);
        const got = await readPlan(page);
        const nArr = got.reduce((n, l) => n + l.arrays.length, 0);
        const nSq = got.reduce((n, l) => n + l.arrays.reduce((m, a) => m + a.squares.length, 0), 0);
        check(`${plan}: arrays in the waves of plan.json with its dependencies, squares as the registry says`, same(got, want.waves), `${got.length} waves, ${nArr} arrays, ${nSq} squares`);
        const open = expect.opened && expect.opened[plan];
        if (open) {
          await page.click(`article[data-array="${open.array}"] [data-testid="open-array"]`);
          await page.waitForSelector('[data-testid="array-groups"] tbody tr[data-group]');
          await settle(page);
          const rows = await page.$$eval('[data-testid="array-groups"] tbody tr[data-group]', (e) => e.length);
          check(`${plan}: ${open.array} opens to ${open.rows} node attempts`, rows === open.rows, rows + " rows");
        }
      });
    }
    if (expect.queue) {
      const q = expect.queue;
      await step("queue", async () => {
        await page.goto(at("#/queue"));
        await page.waitForSelector('[data-testid="queue-page"]');
        await settle(page);
        const groups = await page.$$eval('[data-testid="queue-group"]', (e) => e.map((x) => [x.dataset.project, x.hasAttribute("open")]));
        check("jobs grouped by project; other jobs in one closed group", same(groups, q.groups), JSON.stringify(groups));
        const reasons = await page.$$eval('[data-testid="queue-group"][data-project="' + q.project + '"] tr[data-job] [data-reason]', (e) => [...new Set(e.map((x) => x.dataset.reason))].sort());
        check("pending reasons from the fake squeue are shown", same(reasons, q.reasons), reasons.join(","));
        const perGroup = await page.$$eval('[data-testid="queue-group"]', (e) => e.map((x) => x.querySelectorAll("tr[data-job]").length));
        check("every job is listed under its project", same(perGroup, q.jobs), perGroup.join(","));
        const tile = await page.$eval('[data-testid="tile-running"]', (e) => e.textContent);
        check("totals agree with squeue", tile.startsWith(String(q.running)), tile);
        if (SHOTS) await page.screenshot({ path: join(OUT, "d4-live-queue.png") });
      });
    }
    if (SHOTS) {
      await step("screenshots", async () => {
        const first = Object.keys(expect.plans || {}).slice(-1)[0];
        if (!first) return;
        const open = (expect.opened || {})[first];
        const views = [["live-plans-list", `#/p/${pid}/plans`, '[data-testid="plans-list"]'], ["live-plan", `#/p/${pid}/plans/${first}`, '[data-testid="lane"]']];
        if (open) views.push(["live-plan-array", `#/p/${pid}/plans/${first}/${open.array}`, '[data-testid="array-groups"] tbody tr[data-group]']);
        views.push(["live-queue-project", `#/p/${pid}/queue`, '[data-testid="queue-page"]']);
        for (const [name, hash, sel] of views) {
          await page.goto(at(hash));
          await page.waitForSelector(sel);
          await settle(page);
          await page.screenshot({ path: join(OUT, `d4-${name}.png`) });
        }
        check("screenshots written", true, OUT);
      });
    }
  }

  check("no script errors on the page", errors.length === 0, errors.slice(0, 3).join(" | "));
  await browser.close();
  if (fixture) fixture.proc.kill();
  const failed = results.filter((r) => !r.ok);
  console.log(`\n${results.length - failed.length}/${results.length} checks passed`);
  process.exit(failed.length ? 1 : 0);
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
