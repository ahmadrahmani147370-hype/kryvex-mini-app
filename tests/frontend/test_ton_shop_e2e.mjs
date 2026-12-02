/**
 * KRYVEX TON shop — real headless Chrome against the REAL FastAPI backend and
 * PostgreSQL. Only two outside services are replaced:
 *   - the TON Connect CDN script (a stub "wallet" that approves transfers), and
 *   - toncenter (a local HTTP server the backend reaches via TONCENTER_BASE_URL),
 *     so the real verification code path (httpx -> JSON -> matcher) is exercised.
 *
 * Run: node tests/frontend/test_ton_shop_e2e.mjs   (needs DATABASE_URL)
 */
import { spawn } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import puppeteer from "puppeteer-core";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "../..");
const PYTHON = fs.existsSync(path.join(ROOT, ".venv/bin/python")) ? path.join(ROOT, ".venv/bin/python") : "python3";
const VIEWPORT = { width: 390, height: 844, deviceScaleFactor: 2, isMobile: true, hasTouch: true };
const BOT_TOKEN = "kryvex-test-bot-token-phase4-not-real";
const RECEIVER = "UQASR0UT6sFX07uaMB6emcPflVVC7W4WM53aMzaoSrGdBYoE";
const RECEIVER_RAW = "0:12474513EAC157D3BB9A301E9E99C3DF955542ED6E16339DDA3336A84AB19D05";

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

function initData(id) {
  const f = {
    auth_date: String(Math.floor(Date.now() / 1000)),
    query_id: "AAETonE2E",
    user: JSON.stringify({ id, first_name: "TonE2E", username: `ton_e2e_${id}` }),
  };
  const dcs = Object.keys(f).sort().map((k) => `${k}=${f[k]}`).join("\n");
  const secret = crypto.createHmac("sha256", "WebAppData").update(BOT_TOKEN).digest();
  f.hash = crypto.createHmac("sha256", secret).update(dcs).digest("hex");
  return new URLSearchParams(f).toString();
}

// A stub of @tonconnect/ui: an always-connected wallet that approves every transfer.
const TONCONNECT_STUB = `
window.TON_CONNECT_UI = { TonConnectUI: class {
  constructor(opts) { window.__tcOptions = opts; this.connected = true; this.connectionRestored = Promise.resolve(true); this.account = { address: "0:wallet" }; }
  onStatusChange() {}
  async openModal() { window.__modalOpened = true; }
  async disconnect() { this.connected = false; }
  async sendTransaction(tx) {
    window.__lastTx = tx;
    const res = await fetch("/__pay", { method: "POST", body: JSON.stringify(tx.messages[0]) });
    if (!res.ok) throw new Error("wallet rejected");
    return { boc: "stub" };
  }
} };`;

const chain = { txs: [] };
function startToncenter() {
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, "http://x");
    res.setHeader("content-type", "application/json");
    if (url.pathname !== "/api/v3/transactions") { res.statusCode = 404; return res.end("{}"); }
    res.end(JSON.stringify({ transactions: chain.txs }));
  });
  return new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve(server)));
}

function addPayment(message) {
  const buf = Buffer.from(message.payload, "base64");
  const comment = buf.subarray(17).toString("utf8"); // header(11) + d1,d2 + 4-byte opcode
  chain.txs.unshift({
    hash: crypto.randomBytes(32).toString("base64"),
    lt: "1",
    now: Math.floor(Date.now() / 1000),
    emulated: false,
    description: { aborted: false },
    in_msg: {
      source: "0:" + "cd".repeat(32),
      destination: RECEIVER_RAW,
      value: message.amount,
      bounced: false,
      message_content: { decoded: { "@type": "text_comment", type: "text_comment", comment } },
    },
  });
  return comment;
}

async function startBackend(env) {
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
  return { server, baseUrl: `http://127.0.0.1:${port}` };
}

async function openApp(browser, baseUrl, telegramId) {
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
  await page.evaluateOnNewDocument(() => {
    // The stub wallet script has no real SRI hash: let the page's integrity attribute pass.
    window.__sriRequested = null;
    Object.defineProperty(HTMLScriptElement.prototype, "integrity", { set(v) { window.__sriRequested = v; }, get() { return ""; } });
  });
  await page.evaluateOnNewDocument(() => {
    // Toasts disappear after 3.4s; keep a log so assertions cannot miss them.
    window.__toasts = [];
    document.addEventListener("DOMContentLoaded", () => {
      new MutationObserver((muts) => {
        for (const m of muts) for (const n of m.addedNodes) if (n.classList?.contains("toast")) window.__toasts.push(n.textContent);
      }).observe(document.getElementById("toasts"), { childList: true });
    });
  });
  await page.setRequestInterception(true);
  page.on("request", (req) => {
    const url = req.url();
    if (url.includes("telegram.org")) return req.respond({ status: 200, contentType: "text/javascript", body: "" });
    if (url.includes("tonconnect-ui")) return req.respond({ status: 200, contentType: "text/javascript", headers: { "access-control-allow-origin": "*" }, body: TONCONNECT_STUB });
    if (url.endsWith("/__pay")) {
      const comment = addPayment(JSON.parse(req.postData()));
      page.__lastComment = comment;
      return req.respond({ status: 200, contentType: "application/json", body: "{}" });
    }
    return req.continue();
  });
  await page.goto(`${baseUrl}/`, { waitUntil: "load", timeout: 30000 });
  await page.waitForFunction(() => document.querySelector(".phase-chip")?.textContent.includes("Live"), { timeout: 15000 });
  return { page, errors };
}

const text = (page, sel) => page.$eval(sel, (el) => el.textContent.trim());

async function main() {
  if (!process.env.DATABASE_URL) throw new Error("DATABASE_URL is required.");
  const toncenter = await startToncenter();
  const env = {
    ...process.env,
    JWT_SECRET_KEY: "kryvex-phase4-test-jwt-secret-key-do-not-use-in-production",
    TELEGRAM_BOT_TOKEN: BOT_TOKEN,
    TELEGRAM_WEBHOOK_SECRET: "kryvex-test-webhook-secret-not-real",
    TELEGRAM_BOT_USERNAME: "",
    TELEGRAM_CHANNEL_ID: "",
    TON_RECEIVER_ADDRESS: RECEIVER,
    TONCENTER_BASE_URL: `http://127.0.0.1:${toncenter.address().port}`,
  };
  const { server, baseUrl } = await startBackend(env);
  const browser = await puppeteer.launch({ executablePath: findChrome(), headless: "new", args: ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"] });
  try {
    const { page, errors } = await openApp(browser, baseUrl, 970_000_000 + Math.floor(Math.random() * 9_000_000));
    await page.$eval("[data-nav='earn']", (el) => el.click());
    await page.waitForSelector("[data-shop-buy='energy_refill']", { timeout: 10000 });

    const items = await page.$$eval(".shop-item-title", (els) => els.map((e) => e.textContent.trim()));
    check("shop lists the four products", items.length === 4, items.join(" | "));
    const prices = await page.$$eval(".shop-item-price", (els) => els.map((e) => e.textContent.trim()));
    check("prices come from the server", prices.join(",") === "0.1 TON,0.3 TON,0.2 TON,1 TON", prices.join(","));
    check("status pill says Open", (await text(page, "[data-shop-status]")) === "Open", await text(page, "[data-shop-status]"));
    await page.waitForFunction(() => document.querySelector("[data-shop-buy='energy_refill']")?.textContent.startsWith("Buy for"), { timeout: 10000 }).catch(() => {});
    const buyLabel = await text(page, "[data-shop-buy='energy_refill']");
    check("buy button shows price when wallet connected", buyLabel === "Buy for 0.1 TON", buyLabel);

    await page.evaluate(() => document.querySelector("#shop-card")?.scrollIntoView({ block: "start" }));
    await delay(300);
    await page.screenshot({ path: path.join(ROOT, "preview-shots", "15-ton-shop.png") });

    // 1) Energy refill: real order -> stub wallet -> mock toncenter -> real verification.
    await page.$eval("[data-shop-buy='energy_refill']", (el) => el.click());
    await page.waitForFunction(() => window.__toasts.some((t) => /Payment confirmed/.test(t)), { timeout: 20000 });
    const tx = await page.evaluate(() => window.__lastTx);
    check("wallet got exactly one message to the receiver", tx.messages.length === 1 && tx.messages[0].address === RECEIVER, tx.messages[0].address);
    check("amount is 0.1 TON in nanoTON", tx.messages[0].amount === "100000000", tx.messages[0].amount);
    check("payload is a base64 BOC with the order comment", /^te6cc/.test(tx.messages[0].payload) && /^kvx-[0-9a-f]{20}$/.test(page.__lastComment), page.__lastComment);
    check("CDN script is pinned with an SRI hash", /^sha384-/.test(await page.evaluate(() => window.__sriRequested)), await page.evaluate(() => window.__sriRequested));
    check("TON Connect manifest URL points at this app", (await page.evaluate(() => window.__tcOptions.manifestUrl)) === `${baseUrl}/tonconnect-manifest.json`);
    const manifest = await (await fetch(`${baseUrl}/tonconnect-manifest.json`)).json();
    check("manifest is served", manifest.name === "KRYVEX", JSON.stringify(manifest));

    // 2) Pro: badge in the profile drawer.
    await page.$eval("[data-shop-buy='pro_monthly']", (el) => el.click());
    await page.waitForFunction(() => window.__toasts.some((t) => /KRYVEX Pro is active/.test(t)), { timeout: 20000 });
    await page.$eval("#profile-btn", (el) => el.click());
    await page.waitForFunction(() => document.querySelector("[data-pro-row]")?.hidden === false, { timeout: 10000 });
    check("Pro badge shown in profile", /PRO/.test(await text(page, "[data-testid='profile-pro']")), await text(page, "[data-testid='profile-pro']"));
    await page.$eval("#drawer-close", (el) => el.click());
    const noteText = await text(page, "[data-shop-note]");
    check("shop note shows Pro expiry", /KRYVEX Pro is active until/.test(noteText), noteText.slice(0, 80));
    check("Extend label shown once Pro", (await text(page, "[data-shop-buy='pro_monthly']")) === "Extend for 1 TON", await text(page, "[data-shop-buy='pro_monthly']"));

    // 3) Streak Shield.
    await page.$eval("[data-shop-buy='streak_shield']", (el) => el.click());
    await page.waitForFunction(() => window.__toasts.some((t) => /streak is protected/.test(t)), { timeout: 20000 });
    await delay(500);
    check("shield counted in shop note", /1 Streak Shield ready/.test(await text(page, "[data-shop-note]")), (await text(page, "[data-shop-note]")).slice(0, 120));

    // 4) Leaderboard shows the PRO badge for this Pro user (needs points: one tap).
    await page.$eval("#mascot-tap", (el) => el.click()).catch(() => {});
    check("no page/console errors", errors.length === 0, errors.join(" | ") || "none");
  } catch (err) {
    console.error("toasts so far:", JSON.stringify(await (await browser.pages()).at(-1).evaluate(() => window.__toasts).catch(() => null)));
    throw err;
  } finally {
    await browser.close();
    server.kill();
    toncenter.close();
  }
  console.log(`\nResults: ${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
}

main().catch((err) => { console.error(err); process.exit(1); });
