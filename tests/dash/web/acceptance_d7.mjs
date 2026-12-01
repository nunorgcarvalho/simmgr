// The D7 acceptance run (design 10.1): each question of design 1.1 answered in at most three clicks
// from the list of projects, on a running dashboard and on a static export opened from disk.
//
//   node tests/dash/web/acceptance_d7.mjs --base URL --token T [--project ID] [--out DIR] [--no-shots]
//   node tests/dash/web/acceptance_d7.mjs --export DIR [--project ID] [--out DIR] [--no-shots]
//
// --base is a running `simmgr dashboard` (read-only) and --token its access token; --export is a
// directory written by `simmgr dashboard export`. For each question the script clicks its way from
// the list of projects, counts the clicks, checks that the answer is on the page, and writes a
// screenshot of that view at 1600 and 1200 px in both themes to --out (default screens_d7/, not
// committed). On an export it also checks that every preset of the tree opens. Exits 0 when every
// check holds. Needs Node and the playwright package (PLAYWRIGHT_DIR), as acceptance.mjs does.

import { createRequire } from "node:module";
import { mkdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const require = createRequire(import.meta.url);
const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(HERE, "../../..");
const args = process.argv.slice(2);
const opt = (name, dflt) => {
  const i = args.indexOf(name);
  return i >= 0 ? args[i + 1] : dflt;
};
const BASE = opt("--base", null);
const TOKEN = opt("--token", null);
const EXPORT = opt("--export", null);
const OUT = resolve(opt("--out", join(ROOT, "tests/dash/web/screens_d7")));
const SHOTS = !args.includes("--no-shots");
if (!BASE === !EXPORT) {
  console.error("give either --base URL --token T, or --export DIR");
  process.exit(2);
}
const { chromium } = require(require.resolve("playwright", { paths: [process.env.PLAYWRIGHT_DIR, HERE, ROOT, process.cwd()].filter(Boolean) }));
const MODE = EXPORT ? "export" : "live";
const PAGE = EXPORT ? pathToFileURL(resolve(EXPORT, "index.html")).href : BASE.replace(/\/$/, "") + "/";

const results = [];
function check(name, ok, detail) {
  results.push({ name, ok: !!ok });
  console.log((ok ? "PASS " : "FAIL ") + `[${MODE}] ` + name + (detail ? "  (" + detail + ")" : ""));
}

const settle = async (page) => {
  await page.waitForLoadState("networkidle");
  await page.waitForTimeout(250);
};

/** Each question: the clicks from the list of projects, then what must be on the page. */
const QUESTIONS = [
  {
    id: "q1_all_right", q: "Is everything all right?",
    clicks: [],
    answer: async (page) => {
      const row = page.locator(".prow").first();
      await row.waitFor();
      return (await row.locator(".statusbar, svg").count()) > 0 && /problems/i.test(await row.innerText());
    },
  },
  {
    id: "q2_running_waiting", q: "What is running, what is waiting, and why?",
    clicks: [(page) => page.locator(".prow").first().click(), (page) => page.locator(".lines .lv a").nth(0).click()],
    answer: async (page) => {
      await page.locator('[data-testid="queue-page"]').waitFor();
      return (await page.locator('[data-testid="tile-running"]').count()) === 1;
    },
  },
  {
    id: "q3_failed_what_to_type", q: "What failed, why, and what do I type to fix it?",
    clicks: [(page) => page.locator(".prow").first().click(), (page) => page.locator(".lines .lv a").nth(1).click()],
    answer: async (page) => {
      await page.locator('[data-testid="problems-page"]').waitFor();
      const none = await page.locator('[data-testid="no-problems"]').count();
      if (none) return true;
      const card = page.locator('[data-testid="problem"]').first();
      return (await card.locator(".detail").count()) === 1 && (await page.locator('[data-testid="problem"] .cmd code').count()) > 0;
    },
  },
  {
    id: "q4_how_far_scenario", q: "How far is this scenario, sweep or replicate?",
    clicks: [(page) => page.locator(".prow").first().click(), (page) => page.locator('table.tree tbody tr[data-depth="0"] button.caret').first().click()],
    answer: async (page) => {
      await page.locator('table.tree tbody tr[data-depth="1"]').first().waitFor();
      const first = page.locator('table.tree tbody tr[data-depth="0"]').first();
      return (await first.locator("td.barcell").count()) === 1 && (await page.locator('table.tree tbody tr[data-depth="1"]').count()) > 0;
    },
  },
  {
    id: "q5_allocations", q: "Were the allocations right? What should the next run ask for?",
    clicks: [(page) => page.locator(".prow").first().click(), (page) => page.locator(".lines .lv a").nth(2).click()],
    answer: async (page) => {
      await page.locator('[data-testid="resources-page"]').waitFor();
      return (await page.locator('[data-testid="verdicts"]').count()) > 0 && (await page.locator('[data-testid="next-run"]').count()) > 0;
    },
  },
  {
    id: "q6_what_happened_node", q: "What happened to this node: when, on which job, with how much memory, what did it print?",
    clicks: [
      (page) => page.locator(".prow").first().click(),
      (page) => page.locator(".lines .lv a").nth(1).click(),
      (page) => page.locator('[data-testid="problem-nodes"] a').first().click(),
    ],
    answer: async (page) => {
      await page.locator('[data-testid="node-panel"]').waitFor();
      return (await page.locator('[data-testid="attempts"]').count()) === 1 && (await page.locator('[data-testid="explain"]').count()) === 1;
    },
  },
  {
    id: "q7_results", q: "Are the results in, and what do they say?",
    clicks: [(page) => page.locator(".prow").first().click(), (page) => page.locator('.subnav a[data-page="results"]').click()],
    answer: async (page) => {
      await page.locator('[data-testid="results-page"]').waitFor();
      return (await page.locator('[data-testid="results-kinds"]').count()) === 1;
    },
  },
];

async function newPage(browser, width, theme, errors, foreign) {
  const ctx = await browser.newContext({ viewport: { width, height: 1000 }, colorScheme: theme });
  await ctx.addInitScript((t) => {
    try {
      localStorage.setItem("simmgr.dashboard.theme", t);
    } catch (e) {}
  }, theme);
  const page = await ctx.newPage();
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("request", (r) => {
    const u = r.url();
    if (EXPORT ? !u.startsWith("file:") && !u.startsWith("data:") : !u.startsWith(BASE.replace(/\/$/, ""))) foreign.push(u);
  });
  if (!EXPORT) await page.goto(PAGE + "?token=" + encodeURIComponent(TOKEN));
  return { ctx, page };
}

async function run() {
  const browser = await chromium.launch();
  const errors = [];
  const foreign = [];
  if (SHOTS) mkdirSync(OUT, { recursive: true });
  const variants = SHOTS ? [[1600, "light"], [1600, "dark"], [1200, "light"], [1200, "dark"]] : [[1600, "light"]];
  for (const [width, theme] of variants) {
    const { ctx, page } = await newPage(browser, width, theme, errors, foreign);
    for (const qq of QUESTIONS) {
      const first = width === 1600 && theme === "light";
      try {
        await page.goto(PAGE + "#/");
        await settle(page);
        for (const click of qq.clicks) {
          await click(page);
          await settle(page);
        }
        const ok = await qq.answer(page);
        if (first) check(`${qq.q} in ${qq.clicks.length} click${qq.clicks.length === 1 ? "" : "s"}`, ok && qq.clicks.length <= 3);
        if (SHOTS) await page.screenshot({ path: join(OUT, `${MODE}_${qq.id}_${width}_${theme}.png`), fullPage: true });
      } catch (e) {
        if (first) check(qq.q, false, String(e.message || e).split("\n")[0]);
      }
    }
    if (!EXPORT && width === 1600 && theme === "light") {
      // the search box (design 3.2): a node's id prefix opens its panel
      try {
        await page.goto(PAGE + "#/");
        await settle(page);
        await page.locator(".prow").first().click();
        await settle(page);
        await page.locator('table.tree tbody tr[data-depth="0"]').first().waitFor();
        const pid = /#\/p\/([^/?]+)/.exec(page.url())[1];
        const id = await page.evaluate(async (pid) => {
          const s = await SD.data.api.dimensions(pid);
          const k = s.dimensions.find((d) => d.name === "kind").values[0];
          const lv = await SD.data.api.tree(pid, { by: ["kind"], unit: "node", path: [k.value !== undefined ? k.value : k] });
          return lv.leaves[0].node;
        }, pid);
        await page.locator('[data-testid="find"]').fill(id.slice(0, 8));
        await page.locator('[data-testid="find"]').press("Enter");
        await page.locator('[data-testid="node-panel"]').waitFor({ timeout: 5000 });
        check("search box: a node id prefix opens the node", page.url().includes("node=" + id));
        if (SHOTS) await page.screenshot({ path: join(OUT, `${MODE}_search_node.png`), fullPage: true });
      } catch (e) {
        check("search box: a node id prefix opens the node", false, String(e.message || e).split("\n")[0]);
      }
    }
    if (EXPORT && width === 1600 && theme === "light") {
      // every preset of the tree opens from disk
      await page.goto(PAGE + "#/");
      await settle(page);
      await page.locator(".prow").first().click();
      await settle(page);
      const presets = await page.locator(".seg-ctl[aria-label=presets] button[data-preset]").allInnerTexts();
      for (let i = 0; i < presets.length; i++) {
        await page.locator(".seg-ctl[aria-label=presets] button[data-preset]").nth(i).click();
        await settle(page);
        const rows = await page.locator('table.tree tbody tr[data-depth="0"]').count();
        const err = await page.locator("table.tree .errbox, table.tree .error").count();
        check(`export: preset ${presets[i]} opens (${rows} rows)`, rows > 0 && err === 0);
        if (SHOTS) await page.screenshot({ path: join(OUT, `export_preset_${i}.png`), fullPage: true });
      }
    }
    await ctx.close();
  }
  await browser.close();
  check("no script errors", errors.length === 0, errors.slice(0, 3).join(" | "));
  check(EXPORT ? "no network request (the export is self-contained)" : "no request other than to the dashboard", foreign.length === 0, foreign.slice(0, 3).join(" "));
  const failed = results.filter((r) => !r.ok).length;
  console.log(`${results.length - failed}/${results.length} checks hold` + (SHOTS ? `; screenshots in ${OUT}` : ""));
  process.exit(failed ? 1 : 0);
}

run().catch((e) => {
  console.error(e);
  process.exit(1);
});
