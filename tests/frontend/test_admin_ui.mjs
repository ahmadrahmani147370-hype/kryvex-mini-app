/**
 * KRYVEX Phase 11 — headless Chrome tests for the mobile admin dashboard.
 * Boots a local FastAPI server (frontend + admin mounted) against PostgreSQL.
 */
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import puppeteer from "puppeteer-core";
import crypto from "node:crypto";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "../..");
const VIEWPORT = { width: 390, height: 844, deviceScaleFactor: 2, isMobile: true, hasTouch: true };
const PYTHON = fs.existsSync(path.join(ROOT, ".venv/bin/python"))
  ? path.join(ROOT, ".venv/bin/python")
  : "python3";

function loadDotEnv(filePath) {
  if (!fs.existsSync(filePath)) return;
  for (const line of fs.readFileSync(filePath, "utf8").split("\n")) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const idx = trimmed.indexOf("=");
    if (idx <= 0) continue;
    const key = trimmed.slice(0, idx);
    let value = trimmed.slice(idx + 1);
    if ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))) {
      value = value.slice(1, -1);
    }
    if (process.env[key] === undefined) process.env[key] = value;
  }
}

loadDotEnv(path.join(ROOT, ".env"));

function findChrome() {
  const candidates = [
    process.env.CHROME_PATH,
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
  ].filter(Boolean);
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) return candidate;
  }
  throw new Error("Chrome/Chromium not found. Set CHROME_PATH.");
}

function run(command, args, env) {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, { cwd: ROOT, env, stdio: ["ignore", "pipe", "pipe"] });
    let stdout = "";
    let stderr = "";
    child.stdout.on("data", (chunk) => { stdout += chunk; });
    child.stderr.on("data", (chunk) => { stderr += chunk; });
    child.on("exit", (code) => {
      if (code === 0) resolve({ stdout, stderr });
      else reject(new Error(`${command} ${args.join(" ")} failed (${code}): ${stderr || stdout}`));
    });
  });
}

async function waitForUrl(url, timeoutMs = 20000) {
  const start = Date.now();
  let lastError = "";
  while (Date.now() - start < timeoutMs) {
    try {
      const result = await new Promise((resolve, reject) => {
        const req = http.get(url, (res) => {
          res.resume();
          resolve(res.statusCode);
        });
        req.on("error", reject);
      });
      if (result && result < 500) return;
    } catch (err) {
      lastError = String(err);
    }
    await delay(200);
  }
  throw new Error(`Server did not start at ${url}: ${lastError}`);
}

const results = [];
let failed = 0;
function pass(name, detail = "") {
  results.push({ name, ok: true, detail });
  console.log(`PASS  ${name}${detail ? ` — ${detail}` : ""}`);
}
function fail(name, detail) {
  failed += 1;
  results.push({ name, ok: false, detail });
  console.error(`FAIL  ${name} — ${detail}`);
}
async function assert(name, condition, detail) {
  if (condition) pass(name, typeof detail === "string" ? detail : "");
  else fail(name, detail || "assertion failed");
}

async function noOverflow(page, label) {
  const box = await page.evaluate(() => {
    const doc = document.documentElement;
    const offenders = [];
    const maxW = doc.clientWidth;
    for (const el of document.querySelectorAll("body, #app, .app, .app-main, .view, .card, .app-header, .panel")) {
      if (!el || el.hidden) continue;
      if (el.scrollWidth > maxW + 1) {
        offenders.push(`${el.tagName}.${el.className} scroll=${el.scrollWidth} client=${el.clientWidth}`);
      }
    }
    return { documentScroll: doc.scrollWidth, documentClient: doc.clientWidth, offenders };
  });
  const ok = box.documentScroll <= box.documentClient + 1 && box.offenders.length === 0;
  await assert(
    `no horizontal overflow (${label})`,
    ok,
    ok ? `scrollWidth=${box.documentScroll}` : `offenders=${box.offenders.join(" | ")}`,
  );
}

async function main() {
  if (!process.env.DATABASE_URL) {
    throw new Error("DATABASE_URL is required for the admin UI test.");
  }

  const env = {
    ...process.env,
    JWT_SECRET_KEY: process.env.JWT_SECRET_KEY || "kryvex-phase4-test-jwt-secret-key-do-not-use-in-production",
    TELEGRAM_BOT_TOKEN: process.env.TELEGRAM_BOT_TOKEN || "kryvex-test-bot-token-phase4-not-real",
    TELEGRAM_WEBHOOK_SECRET: process.env.TELEGRAM_WEBHOOK_SECRET || "kryvex-test-webhook-secret-not-real",
    JWT_ALGORITHM: "HS256",
    JWT_EXPIRE_MINUTES: process.env.JWT_EXPIRE_MINUTES || "1440",
    ADMIN_JWT_EXPIRE_MINUTES: process.env.ADMIN_JWT_EXPIRE_MINUTES || "480",
  };

  const username = `admin_ui_${crypto.randomBytes(4).toString("hex")}`;
  const password = `Ui-${crypto.randomBytes(6).toString("hex")}!A2`;
  await run(PYTHON, ["-m", "backend.db.create_admin", "--username", username, "--password", password, "--email", `${username}@kryvex.test`], env);

  const server = spawn(
    PYTHON,
    ["-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "0"],
    { cwd: ROOT, env, stdio: ["ignore", "pipe", "pipe"] },
  );
  let serverOutput = "";
  let port = 0;
  server.stdout.on("data", (chunk) => { serverOutput += chunk; });
  server.stderr.on("data", (chunk) => {
    serverOutput += chunk;
    const match = String(chunk).match(/Uvicorn running on http:\/\/127\.0\.0\.1:(\d+)/);
    if (match) port = Number(match[1]);
  });

  const started = Date.now();
  while (!port && Date.now() - started < 15000) {
    await delay(100);
  }
  if (!port) {
    server.kill("SIGTERM");
    throw new Error(`Uvicorn did not report a port. Output: ${serverOutput}`);
  }
  const baseUrl = `http://127.0.0.1:${port}`;
  await waitForUrl(`${baseUrl}/admin/`);

  const browser = await puppeteer.launch({
    executablePath: findChrome(),
    headless: "new",
    args: ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--font-render-hinting=none"],
    defaultViewport: VIEWPORT,
  });
  const page = await browser.newPage();
  await page.setViewport(VIEWPORT);

  const consoleErrors = [];
  const pageErrors = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("pageerror", (err) => pageErrors.push(String(err)));

  try {
    await page.goto(`${baseUrl}/admin/`, { waitUntil: "load", timeout: 30000 });
    await page.waitForSelector("[data-testid='login-form']", { timeout: 10000 });
    await page.waitForFunction(() => {
      const img = document.getElementById("admin-mascot");
      return img && img.complete && img.naturalWidth > 0;
    }, { timeout: 10000 });

    await assert("zero page errors on login screen", pageErrors.length === 0, pageErrors.join(" || ") || "none");
    await assert("zero console errors on login screen", consoleErrors.length === 0, consoleErrors.join(" || ") || "none");

    const mascot = await page.evaluate(() => {
      const img = document.getElementById("admin-mascot");
      return { src: img?.getAttribute("src"), width: img?.naturalWidth || 0, complete: img?.complete === true };
    });
    await assert(
      "admin mascot emblem loaded",
      mascot.src === "assets/kryvex-mascot.jpg" && mascot.complete && mascot.width > 0,
      JSON.stringify(mascot),
    );
    await noOverflow(page, "login");

    await page.type("[data-testid='login-username']", username, { delay: 10 });
    await page.type("[data-testid='login-password']", password, { delay: 10 });
    await page.click("[data-testid='login-submit']");
    await page.waitForSelector("[data-testid='dashboard']:not([hidden])", { timeout: 10000 });
    await page.waitForFunction(() => {
      const el = document.querySelector("[data-metric='total_users']");
      return el && el.textContent.trim() !== "—";
    }, { timeout: 10000 });

    const loggedIn = await page.evaluate(() => ({
      dashboardVisible: !document.querySelector("[data-testid='dashboard']").hidden,
      loginHidden: document.querySelector("[data-testid='view-login']").hidden,
      users: document.querySelector("[data-metric='total_users']")?.textContent.trim(),
    }));
    await assert(
      "admin login reaches the analytics dashboard",
      loggedIn.dashboardVisible && loggedIn.loginHidden && /^\d/.test(loggedIn.users || ""),
      JSON.stringify(loggedIn),
    );
    await assert("zero page errors after login", pageErrors.length === 0, pageErrors.join(" || ") || "none");
    await assert("zero console errors after login", consoleErrors.length === 0, consoleErrors.join(" || ") || "none");
    await noOverflow(page, "analytics");

    // Energy-based tap settings are viewable and savable by the admin.
    await page.click("[data-testid='tab-game']");
    await page.waitForSelector("[data-testid='setting-max_energy']", { timeout: 10000 });
    const energySettings = await page.evaluate(() => {
      const val = (key) => document.querySelector(`[data-testid='setting-${key}']`)?.value;
      return {
        tap_reward: val("tap_reward"),
        max_energy: val("max_energy"),
        energy_per_tap: val("energy_per_tap"),
        energy_regen_seconds: val("energy_regen_seconds"),
        tap_cooldown_ms: val("tap_cooldown_ms"),
        tapping_enabled: document.querySelector("[data-testid='tapping-enabled']")?.checked,
      };
    });
    await assert(
      "admin energy settings render (points/tap 1, max 1000, 1 per tap, 3s regen, 0ms cooldown, tapping on)",
      energySettings.tap_reward === "1" && energySettings.max_energy === "1000" && energySettings.energy_per_tap === "1" &&
        energySettings.energy_regen_seconds === "3" && energySettings.tap_cooldown_ms === "0" && energySettings.tapping_enabled === true,
      JSON.stringify(energySettings),
    );
    await page.click("button[form='settings-form']");
    await page.waitForFunction(() => /Game settings saved/.test(document.body.innerText), { timeout: 10000 });
    await assert("admin can save energy settings", true, "saved unchanged values");
    await noOverflow(page, "game settings");
    await assert("zero console errors on game settings", consoleErrors.length === 0, consoleErrors.join(" || ") || "none");

    // Boss Battle admin tab: create (scheduled), manage, preset image, subviews, stop.
    await page.click("[data-testid='tab-boss']");
    await page.waitForSelector("[data-testid='panel-boss']:not([hidden])", { timeout: 10000 });
    await page.waitForFunction(() => document.querySelector("[data-testid='boss-create-preset'] option"), { timeout: 10000 });
    const bossName = `UI Golem ${Date.now() % 100000}`;
    await page.evaluate((name) => {
      const form = document.querySelector("[data-testid='boss-create-form']");
      form.elements.name.value = name;
      form.elements.total_hp.value = "250000";
      form.elements.duration_hours.value = "12";
      form.elements.image_preset.value = "cyber-golem";
      form.elements.start_mode.value = "schedule";
      form.elements.start_mode.dispatchEvent(new Event("change", { bubbles: true }));
      const start = new Date(Date.now() + 3 * 3600 * 1000);
      const pad = (n) => String(n).padStart(2, "0");
      form.elements.start_time.value = `${start.getFullYear()}-${pad(start.getMonth() + 1)}-${pad(start.getDate())}T${pad(start.getHours())}:${pad(start.getMinutes())}`;
    }, bossName);
    await page.click("[data-testid='boss-create-submit']");
    await page.waitForFunction((name) => /created \(upcoming\)/.test(document.body.innerText) && document.querySelector("[data-testid='boss-list']").innerText.includes(name), { timeout: 10000 }, bossName);
    await assert("admin can schedule an upcoming Boss from the Boss Battle tab", true, bossName);
    await page.waitForFunction(() => !document.querySelector("[data-testid='boss-detail']").hidden, { timeout: 10000 });
    const bossDetail = await page.evaluate(() => ({
      name: document.querySelector("#boss-detail-name").textContent,
      img: document.querySelector("#boss-detail-img").getAttribute("src"),
      hp: document.querySelector("[data-testid='boss-edit-form']").elements.total_hp.value,
      cooldown: document.querySelector("[data-testid='boss-edit-form']").elements.attack_cooldown_seconds.value,
      regen: document.querySelector("[data-testid='boss-edit-form']").elements.energy_regen_seconds.value,
      maxEnergy: document.querySelector("[data-testid='boss-edit-form']").elements.max_attack_energy.value,
      rank1: document.querySelector("[data-testid='boss-edit-form']").elements.rank_1_reward.value,
    }));
    await assert(
      "Boss manage panel shows preset image and default rules (100 energy, 60s regen, 2s cooldown)",
      bossDetail.name.includes(bossName) && bossDetail.img === "/assets/bosses/cyber-golem.svg" && bossDetail.hp === "250000" &&
        bossDetail.maxEnergy === "100" && bossDetail.regen === "60" && bossDetail.cooldown === "2" && bossDetail.rank1 === "10000",
      JSON.stringify(bossDetail),
    );
    await page.select("[data-testid='boss-preset-select']", "void-titan");
    await page.click("[data-testid='boss-preset-apply']");
    await page.waitForFunction(() => document.querySelector("#boss-detail-img").getAttribute("src") === "/assets/bosses/void-titan.svg", { timeout: 10000 });
    await assert("admin can switch the Boss image to a preset", true);
    await page.evaluate(() => { document.querySelector("[data-testid='boss-edit-form']").elements.participation_reward.value = "750"; });
    await page.click("[data-testid='boss-save']");
    await page.waitForFunction(() => /Boss updated/.test(document.body.innerText), { timeout: 10000 });
    for (const view of ["attacks", "rewards", "events", "participants"]) {
      await page.click(`[data-testid='boss-view-${view}']`);
      await page.waitForFunction((v) => document.querySelector(`[data-testid='boss-view-${v}']`).classList.contains("is-active") && document.querySelector("[data-testid='boss-subview']").innerText.trim().length > 0, { timeout: 10000 }, view);
    }
    const events = await page.evaluate(async () => {
      document.querySelector("[data-testid='boss-view-events']").click();
      await new Promise((r) => setTimeout(r, 600));
      return document.querySelector("[data-testid='boss-subview']").innerText;
    });
    await assert("Boss events list shows created + edited history", /created/.test(events) && /edited/.test(events), events.slice(0, 200));
    await noOverflow(page, "boss admin");
    fs.mkdirSync(path.join(ROOT, "preview-shots"), { recursive: true });
    await page.screenshot({ path: path.join(ROOT, "preview-shots", "11-admin-boss.png"), type: "png", fullPage: false });
    await page.evaluate(() => { window.confirm = () => true; });
    const stopSelector = await page.evaluate((name) => {
      const item = [...document.querySelectorAll(".boss-item")].find((el) => el.innerText.includes(name));
      return item ? `[data-testid='${item.dataset.testid}'] [data-boss-stop]` : null;
    }, bossName);
    await page.click(stopSelector);
    await page.waitForFunction((name) => {
      const item = [...document.querySelectorAll(".boss-item")].find((el) => el.innerText.includes(name));
      return item && /stopped/.test(item.innerText);
    }, { timeout: 10000 }, bossName);
    await assert("admin can stop a Boss battle", true);
    await assert("zero console/page errors on Boss Battle admin tab", consoleErrors.length === 0 && pageErrors.length === 0, [...consoleErrors, ...pageErrors].join(" || ") || "none");

    await page.click("[data-testid='tab-analytics']").catch(() => {});

    const shotsDir = path.join(ROOT, "preview-shots");
    fs.mkdirSync(shotsDir, { recursive: true });
    const shotPath = path.join(shotsDir, "07-admin-mobile.png");
    await page.screenshot({ path: shotPath, type: "png", fullPage: false, captureBeyondViewport: false });
    const shotBytes = fs.statSync(shotPath).size;
    await assert(
      "logged-in admin dashboard screenshot saved",
      fs.existsSync(shotPath) && shotBytes > 10_000,
      `${shotPath} (${shotBytes} bytes)`,
    );
  } catch (err) {
    fail("test runner", err.stack || String(err));
  } finally {
    await browser.close();
    server.kill("SIGTERM");
  }

  console.log("");
  console.log(`Results: ${results.length - failed} passed, ${failed} failed, ${results.length} total`);
  if (failed > 0) process.exitCode = 1;
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
