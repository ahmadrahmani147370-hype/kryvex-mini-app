/**
 * KRYVEX streak tiers, achievements and profile stats — real headless Chrome
 * against the REAL FastAPI backend and PostgreSQL (no mocked data).
 *
 * Run: node tests/frontend/test_features_live_e2e.mjs   (needs DATABASE_URL / .env)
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
    user: JSON.stringify({ id, first_name: "FeatE2E", username: `feat_e2e_${id}` }),
  };
  const dcs = Object.keys(f).sort().map((k) => `${k}=${f[k]}`).join("\n");
  const secret = crypto.createHmac("sha256", "WebAppData").update(BOT_TOKEN).digest();
  f.hash = crypto.createHmac("sha256", secret).update(dcs).digest("hex");
  return new URLSearchParams(f).toString();
}

let nextId = 960_000_000 + Math.floor(Math.random() * 9_000_000);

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

const SHOTS = path.join(ROOT, "preview-shots");
const text = (page, sel) => page.$eval(sel, (el) => el.textContent.trim());

async function main() {
  if (!process.env.DATABASE_URL) throw new Error("DATABASE_URL is required.");
  fs.mkdirSync(SHOTS, { recursive: true });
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
  try {
    const app = await openApp(browser, baseUrl);
    const { page } = app;

    // Streak tiers render from the server.
    await page.evaluate(() => document.querySelector("[data-testid='checkin-card']")?.scrollIntoView({ block: "center" }));
    await delay(300);
    const tiers = await page.$$eval("[data-testid='checkin-tiers'] li b", (els) => els.map((e) => e.textContent));
    check("check-in tiers D1..D7 from server", tiers.join(",") === "500,600,700,800,900,1,000,2,000", tiers.join(","));
    check("check-in button shows day-1 reward", (await text(page, "#checkin-btn")) === "Claim 500 pts", await text(page, "#checkin-btn"));
    await page.screenshot({ path: path.join(SHOTS, "12-checkin-streak-tiers.png"), fullPage: false });

    await page.$eval("#checkin-btn", (el) => el.click());
    await page.waitForFunction(() => document.querySelector("#checkin-btn")?.disabled === true, { timeout: 10000 });
    const afterCheckin = db("balance", app.telegramId);
    check("check-in credited 500 in the database", afterCheckin.current_points === 500, JSON.stringify(afterCheckin));
    check("chip shows tomorrow's reward (600)", (await text(page, "[data-testid='checkin-reward-chip']")) === "600 pts", await text(page, "[data-testid='checkin-reward-chip']"));

    // One real tap unlocks "First Tap".
    await page.$eval("#mascot-tap", (el) => el.click());
    await page.waitForFunction(() => document.querySelector("[data-testid='balance']")?.dataset.pending === "0", { timeout: 15000 });
    await page.$eval("[data-nav='tasks']", (el) => el.click());
    // Achievements refresh on the next live refresh; force one via a check-in-free path: reload.
    await page.reload({ waitUntil: "load" });
    await page.waitForFunction(() => document.querySelector(".phase-chip")?.textContent.includes("Live"), { timeout: 15000 });
    await page.$eval("[data-nav='tasks']", (el) => el.click());
    await page.waitForSelector("[data-testid='achievement-claim-first_tap']", { timeout: 15000 });
    check("streak-3 achievement still locked", !(await page.$("[data-testid='achievement-claim-streak_3']")));
    await page.evaluate(() => document.querySelector("[data-testid='achievements-card']")?.scrollIntoView({ block: "start" }));
    await delay(600);
    await page.screenshot({ path: path.join(SHOTS, "13-achievements.png"), fullPage: false });
    const before = db("balance", app.telegramId).current_points;
    await page.$eval("[data-testid='achievement-claim-first_tap']", (el) => el.click());
    await page.waitForFunction(() => /Claimed/.test(document.querySelector("[data-testid='achievement-first_tap']")?.textContent || ""), { timeout: 15000 });
    const after = db("balance", app.telegramId).current_points;
    check("First Tap achievement credited exactly 100", after - before === 100, `before=${before} after=${after}`);
    check("achievement counter 1 / 11", (await text(page, "[data-testid='achievements-count']")) === "1 / 11", await text(page, "[data-testid='achievements-count']"));

    // Profile stats.
    await page.$eval("#profile-btn", (el) => el.click());
    await delay(400);
    check("profile shows achievements 1 / 11", (await text(page, "[data-testid='profile-achievements']")) === "1 / 11", await text(page, "[data-testid='profile-achievements']"));
    check("profile shows best streak 1 day", (await text(page, "[data-testid='profile-best-streak']")) === "1 day", await text(page, "[data-testid='profile-best-streak']"));
    check("profile shows a real rank", /^#\d/.test(await text(page, "[data-testid='profile-rank']")), await text(page, "[data-testid='profile-rank']"));
    check("profile shows the verified Telegram username", (await text(page, "[data-testid='profile-username']")) === `@feat_e2e_${app.telegramId}`, await text(page, "[data-testid='profile-username']"));
    check("profile referral stats wired (0 invited)", (await text(page, "[data-testid='profile-invited']")) === "0", await text(page, "[data-testid='profile-invited']"));
    await page.screenshot({ path: path.join(SHOTS, "14-profile-stats.png"), fullPage: false });

    check("no page/console errors", app.errors.length === 0, app.errors.join(" | ") || "none");
    await page.close();
  } finally {
    await browser.close();
    server.kill("SIGTERM");
  }
  console.log(`\n${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
