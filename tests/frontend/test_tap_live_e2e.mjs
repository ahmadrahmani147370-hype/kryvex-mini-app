/**
 * KRYVEX tap flow — real headless Chrome against the REAL FastAPI backend and
 * PostgreSQL (no mocked balances). Covers the 1-tap display bug and the
 * required tap scenarios end-to-end: UI value vs. database balance/ledger.
 *
 * Run: node tests/frontend/test_tap_live_e2e.mjs   (needs DATABASE_URL / .env)
 */
import { spawn, execFileSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import puppeteer from "puppeteer-core";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "../..");
const PYTHON = fs.existsSync(path.join(ROOT, ".venv/bin/python")) ? path.join(ROOT, ".venv/bin/python") : "python3";
const VIEWPORT = { width: 390, height: 844, deviceScaleFactor: 2, isMobile: true, hasTouch: true };
const BOT_TOKEN = "kryvex-test-bot-token-phase4-not-real";

function loadDotEnv(file) {
  if (!fs.existsSync(file)) return;
  for (const line of fs.readFileSync(file, "utf8").split("\n")) {
    const t = line.trim();
    if (!t || t.startsWith("#")) continue;
    const i = t.indexOf("=");
    if (i <= 0) continue;
    let v = t.slice(i + 1);
    if ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'"))) v = v.slice(1, -1);
    if (process.env[t.slice(0, i)] === undefined) process.env[t.slice(0, i)] = v;
  }
}
loadDotEnv(path.join(ROOT, ".env"));

function findChrome() {
  for (const c of [process.env.CHROME_PATH, "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/usr/bin/chromium", "/usr/bin/chromium-browser"].filter(Boolean)) {
    if (fs.existsSync(c)) return c;
  }
  throw new Error("Chrome/Chromium not found. Set CHROME_PATH.");
}

let failed = 0;
let passed = 0;
function check(name, cond, detail = "") {
  if (cond) { passed += 1; console.log(`PASS  ${name}${detail ? ` — ${detail}` : ""}`); }
  else { failed += 1; console.error(`FAIL  ${name} — ${detail}`); }
}

const env = {
  ...process.env,
  JWT_SECRET_KEY: "kryvex-phase4-test-jwt-secret-key-do-not-use-in-production",
  TELEGRAM_BOT_TOKEN: BOT_TOKEN,
  TELEGRAM_WEBHOOK_SECRET: "kryvex-test-webhook-secret-not-real",
  JWT_ALGORITHM: "HS256",
  JWT_EXPIRE_MINUTES: "1440",
  TELEGRAM_BOT_USERNAME: "",
  TELEGRAM_CHANNEL_ID: "",
};

function db(...args) {
  return JSON.parse(execFileSync(PYTHON, [path.join(__dirname, "db_helper.py"), ...args.map(String)], { cwd: ROOT, env }).toString().trim());
}

function initData(id) {
  const f = {
    auth_date: String(Math.floor(Date.now() / 1000)),
    query_id: "AAEtapE2E",
    user: JSON.stringify({ id, first_name: "TapE2E", username: `tap_e2e_${id}` }),
  };
  const dcs = Object.keys(f).sort().map((k) => `${k}=${f[k]}`).join("\n");
  const secret = crypto.createHmac("sha256", "WebAppData").update(BOT_TOKEN).digest();
  f.hash = crypto.createHmac("sha256", secret).update(dcs).digest("hex");
  return new URLSearchParams(f).toString();
}

let nextId = 970_000_000 + Math.floor(Math.random() * 9_000_000);

async function openApp(browser, baseUrl, { telegramId = nextId++, tapHandler = null } = {}) {
  const page = await browser.newPage();
  await page.setViewport(VIEWPORT);
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push(m.text()); });
  const data = initData(telegramId);
  await page.evaluateOnNewDocument((d) => {
    const wa = {
      initData: d, initDataUnsafe: {}, ready() {}, expand() {}, onEvent() {}, setHeaderColor() {}, setBackgroundColor() {},
      HapticFeedback: { impactOccurred() {}, notificationOccurred() {} },
    };
    Object.defineProperty(window, "Telegram", { value: { WebApp: wa }, writable: false, configurable: false });
  }, data);
  await page.setRequestInterception(true);
  const stats = { tapRequests: 0, tapStatuses: [] };
  page.on("response", (res) => {
    if (res.url().endsWith("/api/v1/taps") && res.request().method() === "POST") stats.tapStatuses.push(res.status());
  });
  page.on("request", (req) => {
    const url = req.url();
    if (url.includes("telegram.org")) return req.respond({ status: 200, contentType: "text/javascript", body: "" });
    if (url.endsWith("/api/v1/taps") && req.method() === "POST") {
      stats.tapRequests += 1;
      if (page.__tapHandler) return page.__tapHandler(req, stats.tapRequests);
    }
    return req.continue();
  });
  page.__tapHandler = tapHandler;
  await page.goto(`${baseUrl}/`, { waitUntil: "load", timeout: 30000 });
  await page.waitForFunction(() => document.querySelector(".phase-chip")?.textContent.includes("Live"), { timeout: 15000 });
  await page.waitForFunction(() => /\/ 1,000/.test(document.querySelector("[data-testid='energy-value']")?.textContent || ""), { timeout: 10000 });
  return { page, telegramId, errors, stats };
}

const uiBalance = (page) => page.$eval("[data-testid='balance']", (el) => Number(el.textContent.replace(/,/g, "")));
const uiEnergy = (page) => page.$eval("[data-testid='energy-value']", (el) => el.textContent.trim());
const toasts = (page) => page.$$eval("#toasts .toast", (els) => els.map((e) => e.textContent));
async function tapMascot(page) {
  await page.$eval("#mascot-tap", (el) => el.click());
}
async function waitIdle(page, timeout = 15000) {
  await page.waitForFunction(() => {
    const el = document.querySelector("[data-testid='balance']");
    return el && (el.dataset.pending === "0" || el.dataset.pending === undefined);
  }, { timeout });
  await delay(150);
}

async function main() {
  if (!process.env.DATABASE_URL) throw new Error("DATABASE_URL is required.");
  const server = spawn(PYTHON, ["-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "0"], { cwd: ROOT, env, stdio: ["ignore", "pipe", "pipe"] });
  let port = 0;
  let out = "";
  server.stderr.on("data", (c) => {
    out += c;
    const m = String(c).match(/Uvicorn running on http:\/\/127\.0\.0\.1:(\d+)/);
    if (m) port = Number(m[1]);
  });
  const started = Date.now();
  while (!port && Date.now() - started < 20000) await delay(100);
  if (!port) { server.kill(); throw new Error(`uvicorn did not start: ${out}`); }
  const baseUrl = `http://127.0.0.1:${port}`;
  const browser = await puppeteer.launch({ executablePath: findChrome(), headless: "new", args: ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"] });
  // Network latency like Telegram -> Render (each tap request is delayed).
  const slow = (ms) => (req) => setTimeout(() => req.continue().catch(() => {}), typeof ms === "function" ? ms() : ms);

  try {
    // ---- 1: ONE tap shows +1 immediately and the backend credits exactly 1 ----
    {
      const app = await openApp(browser, baseUrl, { tapHandler: slow(600) });
      const before = await uiBalance(app.page);
      await tapMascot(app.page);
      await delay(40);
      const immediate = await uiBalance(app.page);
      check("1 tap: balance shows +1 immediately (40ms, request still in flight)", immediate === before + 1, `before=${before} after40ms=${immediate}`);
      const plus = await app.page.$$eval("#plus-layer .plus-float", (els) => els.map((e) => e.textContent));
      check("1 tap: +1 animation appears immediately", plus.includes("+1"), plus.join(","));
      await waitIdle(app.page);
      const dbb = db("balance", app.telegramId);
      check("1 tap: backend balance +1, one ledger row, UI = backend", dbb.current_points === before + 1 && dbb.tap_ledger_sum === 1 && dbb.total_taps === 1 && (await uiBalance(app.page)) === dbb.current_points, JSON.stringify(dbb));
      check("1 tap: exactly one POST /taps request", app.stats.tapRequests === 1, `requests=${app.stats.tapRequests}`);
      check("1 tap: energy 999 / 1,000 from server", (await uiEnergy(app.page)).startsWith("999 /"), await uiEnergy(app.page));

      // ---- 2, 3, 4: 2, 5 and 10 taps ----
      let expected = dbb.current_points;
      for (const n of [2, 5, 10]) {
        for (let i = 0; i < n; i += 1) { await tapMascot(app.page); await delay(30); }
        const shown = await uiBalance(app.page);
        check(`${n} taps: UI shows +${n} right away`, shown === expected + n, `shown=${shown} expected=${expected + n}`);
        await waitIdle(app.page);
        const d = db("balance", app.telegramId);
        expected += n;
        check(`${n} taps: backend credited exactly ${n} (UI = backend = ledger)`, d.current_points === expected && (await uiBalance(app.page)) === expected && d.tap_ledger_sum === d.total_taps && d.taps_rows_sum === d.total_taps, JSON.stringify(d));
      }
      check("no page/console errors (1/2/5/10 taps)", app.errors.length === 0, app.errors.join(" | ") || "none");

      // ---- Audit regressions on the same real account (18 tap points) ----
      const page = app.page;
      const checkinLabel = await page.$eval("#checkin-btn", (el) => el.textContent.trim());
      check("check-in button shows the server reward", checkinLabel === "Claim 500 pts", checkinLabel);
      await page.$eval("#checkin-btn", (el) => el.click());
      await page.waitForFunction(() => document.querySelector("#checkin-btn").disabled, { timeout: 8000 });
      const afterCheckin = db("balance", app.telegramId);
      await page.waitForFunction((v) => document.querySelector("[data-testid='balance']").textContent.replace(/,/g, "") === String(v), { timeout: 8000 }, afterCheckin.current_points);
      check("check-in credited once and UI balance = backend (18 + 500)", afterCheckin.current_points === 518, JSON.stringify(afterCheckin));
      await tapMascot(page);
      await waitIdle(page);
      check("tap after check-in: UI = backend (519)", (await uiBalance(page)) === 519 && db("balance", app.telegramId).current_points === 519, String(await uiBalance(page)));
      await page.reload({ waitUntil: "load" });
      await page.waitForFunction(() => document.querySelector(".phase-chip")?.textContent.includes("Live"), { timeout: 15000 });
      check("reopen: balance restored from backend (519)", (await uiBalance(page)) === 519, String(await uiBalance(page)));
      const firstTx = await page.$eval("[data-testid='tx-list'] .tx-item .tx-top span", (el) => el.textContent.trim()).catch(() => "");
      check("transaction history lists newest first (tap after check-in)", firstTx === "tap", firstTx);
      const firstCheckin = await page.$$eval("[data-testid='checkin-history'] li", (els) => els.length);
      check("check-in history rendered from backend", firstCheckin === 1, String(firstCheckin));
      await page.$eval("[data-testid='nav-leaderboard']", (el) => el.click());
      await page.waitForFunction(() => document.querySelectorAll("[data-testid='leaderboard-list'] li").length > 0, { timeout: 8000 });
      const daily = await page.evaluate(() => ({
        rows: [...document.querySelectorAll("[data-testid='leaderboard-list'] li")].map((li) => li.textContent.replace(/\s+/g, " ").trim()),
        rank: document.querySelector("[data-testid='user-rank']").textContent,
        pts: document.querySelector("[data-testid='user-rank-points']").textContent,
        emptyHidden: document.querySelector("[data-testid='leaderboard-empty']").hidden,
      }));
      check("leaderboard renders real DB rows incl. the current player", daily.emptyHidden && daily.rows.some((r) => r.includes(`@tap_e2e_${app.telegramId}`) && r.includes("(you)")), daily.rows.slice(0, 3).join(" | "));
      check("leaderboard rank card uses server period points (519)", /^Rank: \d+$/.test(daily.rank) && daily.pts === "519 pts", `${daily.rank} ${daily.pts}`);
      await page.$eval("[data-testid='lb-all-time']", (el) => el.click());
      await delay(800);
      const allTime = await page.evaluate(() => ({
        label: document.querySelector("[data-testid='lb-period-label']").textContent,
        rows: document.querySelectorAll("[data-testid='leaderboard-list'] li").length,
        toasts: [...document.querySelectorAll("#toasts .toast")].map((t) => t.textContent),
      }));
      check("All-Time tab loads from the API without errors", allTime.label === "All-Time" && allTime.rows > 0 && !allTime.toasts.some((t) => /period|failed|Could not/i.test(t)), JSON.stringify(allTime));
      await page.$eval("[data-testid='nav-earn']", (el) => el.click()).catch(() => {});
      await page.$eval("[data-social-claim='youtube']", (el) => el.click());
      await page.waitForFunction(() => /Pending/.test(document.querySelector("[data-testid='social-youtube-status']").textContent), { timeout: 8000 });
      check("live social claim submits for verification (no points added)", db("balance", app.telegramId).current_points === 519, "pending verification");
      check("no page/console errors (audit flows)", app.errors.length === 0, app.errors.join(" | ") || "none");
      await app.page.close();
    }

    // ---- 5 + 12: rapid taps with random latency (responses out of order) ----
    {
      let seed = 11;
      const rnd = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647; };
      const app = await openApp(browser, baseUrl, { tapHandler: slow(() => 30 + Math.floor(rnd() * 500)) });
      const before = await uiBalance(app.page);
      await app.page.evaluate(() => {
        window.__samples = [];
        window.__sampler = setInterval(() => window.__samples.push(Number(document.querySelector("[data-testid='balance']").textContent.replace(/,/g, ""))), 5);
      });
      for (let i = 0; i < 40; i += 1) { await tapMascot(app.page); await delay(8); }
      await waitIdle(app.page, 30000);
      const samples = await app.page.evaluate(() => { clearInterval(window.__sampler); return window.__samples; });
      const monotonic = samples.every((v, i) => i === 0 || v >= samples[i - 1]);
      const d = db("balance", app.telegramId);
      check("40 rapid taps: backend credited exactly 40 (none lost, none duplicated)", d.current_points === before + 40 && d.total_taps === 40 && d.tap_ledger_sum === 40, JSON.stringify(d));
      check("rapid taps: final UI balance equals backend balance", (await uiBalance(app.page)) === d.current_points, String(await uiBalance(app.page)));
      check("rapid taps: out-of-order responses never moved the UI balance backwards", monotonic, `${samples.length} samples`);
      check("rapid taps: one request per tap (40 requests, all 200)", app.stats.tapRequests === 40 && app.stats.tapStatuses.every((s) => s === 200), `requests=${app.stats.tapRequests} statuses=${[...new Set(app.stats.tapStatuses)]}`);
      await app.page.close();
    }

    // ---- 13a: network failure -> no fake points, rollback, visible error ----
    {
      const app = await openApp(browser, baseUrl);
      const before = await uiBalance(app.page);
      app.page.__tapHandler = (req) => req.abort("failed");
      await tapMascot(app.page);
      await delay(30);
      const optimistic = await uiBalance(app.page);
      await waitIdle(app.page);
      const after = await uiBalance(app.page);
      const msgs = await toasts(app.page);
      const d = db("balance", app.telegramId);
      check("network failure: tap rolled back in UI (no silent points)", optimistic === before + 1 && after === before, `before=${before} optimistic=${optimistic} after=${after}`);
      check("network failure: backend unchanged", d.current_points === before && d.total_taps === 0, JSON.stringify(d));
      check("network failure: clear error message shown", msgs.some((m) => /Connection problem/.test(m)), msgs.join(" | "));
      check("network failure: retried with the same idempotency id (3 attempts)", app.stats.tapRequests === 3, `requests=${app.stats.tapRequests}`);

      // ---- 13b: HTTP 500 -> rollback + error ----
      app.page.__tapHandler = (req) => req.respond({ status: 500, contentType: "application/json", body: JSON.stringify({ detail: "Internal error" }) });
      await delay(1600);
      await tapMascot(app.page);
      await waitIdle(app.page);
      const msgs2 = await toasts(app.page);
      check("HTTP 500: rolled back, backend unchanged, error shown", (await uiBalance(app.page)) === before && db("balance", app.telegramId).current_points === before && msgs2.some((m) => /Server error/.test(m)), msgs2.join(" | "));

      // ---- 6 (E2E): response lost AFTER the server credited -> same id retried, credited once ----
      let n = 0;
      app.page.__tapHandler = async (req) => {
        n += 1;
        if (n === 1) {
          // Forward to the real backend, then drop the response.
          await fetch(req.url(), { method: "POST", headers: req.headers(), body: req.postData() });
          return req.abort("failed");
        }
        return req.continue();
      };
      await tapMascot(app.page);
      await waitIdle(app.page);
      const d2 = db("balance", app.telegramId);
      check("lost response: retry with same id credits exactly 1 (no duplicate)", d2.current_points === before + 1 && d2.tap_ledger_sum === 1 && (await uiBalance(app.page)) === before + 1, JSON.stringify(d2));
      await app.page.close();
    }

    // ---- 7 + 8: rejected taps / insufficient energy ----
    {
      const id = nextId++;
      // Create the user, then give them only 3 energy before loading the app.
      const first = await openApp(browser, baseUrl, { telegramId: id });
      await first.page.close();
      db("set-energy", id, 3, 0);
      const app = await openApp(browser, baseUrl, { telegramId: id });
      check("insufficient energy: app shows server energy 3 / 1,000", (await uiEnergy(app.page)).startsWith("3 /"), await uiEnergy(app.page));
      const before = await uiBalance(app.page);
      for (let i = 0; i < 6; i += 1) { await tapMascot(app.page); await delay(20); }
      await waitIdle(app.page);
      const d = db("balance", id);
      const locked = await app.page.$eval("#mascot-tap", (el) => el.disabled);
      check("insufficient energy: only 3 of 6 taps counted (backend + UI)", d.current_points === before + 3 && (await uiBalance(app.page)) === before + 3 && app.stats.tapRequests === 3, `${JSON.stringify(d)} requests=${app.stats.tapRequests}`);
      check("insufficient energy: mascot locked at 0 energy", locked && (await uiEnergy(app.page)).startsWith("0 /"), await uiEnergy(app.page));

      // Server-side rejection: the client thinks it has energy but the DB says 0.
      db("set-energy", id, 5, 0);
      await app.page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
      await app.page.waitForFunction(() => /^5 \//.test(document.querySelector("[data-testid='energy-value']").textContent), { timeout: 8000 });
      db("set-energy", id, 0, 0);
      const before2 = await uiBalance(app.page);
      await tapMascot(app.page);
      await waitIdle(app.page);
      const msgs = await toasts(app.page);
      const d2 = db("balance", id);
      check("rejected tap (server energy 0): no points, UI rolled back", d2.current_points === before2 && (await uiBalance(app.page)) === before2, JSON.stringify(d2));
      check("rejected tap: clear message shown", msgs.some((m) => /Energy depleted/.test(m)), msgs.join(" | "));
      await app.page.close();
    }

    // ---- 10: energy regenerates while the app is closed (close + reopen) ----
    {
      const id = nextId++;
      const first = await openApp(browser, baseUrl, { telegramId: id });
      await first.page.close();
      db("set-energy", id, 10, 30); // 30s ago -> +10 energy
      const app = await openApp(browser, baseUrl, { telegramId: id });
      const e1 = await uiEnergy(app.page);
      check("reopen after 30s closed: energy 10 -> 20 from server timestamps", e1.startsWith("20 /"), e1);
      await app.page.close();
      db("set-energy", id, 900, 300); // 300s ago -> full
      const app2 = await openApp(browser, baseUrl, { telegramId: id });
      const e2 = await uiEnergy(app2.page);
      check("reopen after 5 min closed: energy 900 -> 1,000 (capped at max)", e2 === "1,000 / 1,000", e2);
      await app2.page.close();
    }

    // ---- 9: cooldown configured to 200ms is enforced (then restored to 0) ----
    try {
      db("set-setting", "tap_cooldown_ms", 200);
      const app = await openApp(browser, baseUrl, { tapHandler: slow(60) });
      const before = await uiBalance(app.page);
      const startAt = Date.now();
      let clicks = 0;
      while (Date.now() - startAt < 1000) { await tapMascot(app.page); clicks += 1; await delay(50); }
      await waitIdle(app.page, 20000);
      const d = db("balance", app.telegramId);
      const credited = d.current_points - before;
      check("cooldown 200ms: taps every 50ms for 1s -> only ~5 credited", credited >= 4 && credited <= 6, `clicks=${clicks} credited=${credited}`);
      check("cooldown 200ms: UI balance equals backend", (await uiBalance(app.page)) === d.current_points, `${await uiBalance(app.page)} vs ${d.current_points}`);
      check("cooldown 200ms: honest client never hit a server cooldown rejection", app.stats.tapStatuses.every((s) => s === 200), `statuses=${app.stats.tapStatuses.join(",")}`);
      const cooldownText = await app.page.$eval("[data-testid='tap-cooldown']", (el) => el.textContent);
      check("cooldown 200ms: UI shows the live server cooldown", /0\.2s cooldown|Wait/.test(cooldownText), cooldownText);
      await app.page.close();
    } finally {
      db("set-setting", "tap_cooldown_ms", 0);
    }
  } finally {
    await browser.close();
    server.kill("SIGTERM");
  }
  console.log(`\n${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
}

main().catch((err) => {
  console.error(err);
  try { db("set-setting", "tap_cooldown_ms", 0); } catch { /* ignore */ }
  process.exit(1);
});
