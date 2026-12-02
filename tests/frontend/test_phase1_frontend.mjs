/**
 * KRYVEX Phase 1 — real headless Chromium tests at 390x844.
 * Starts a static server for frontend/, asserts required behaviors,
 * and writes mobile screenshots to preview-shots/.
 */
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import puppeteer from "puppeteer-core";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "../..");
const FRONTEND = path.join(ROOT, "frontend");
const SHOTS = path.join(ROOT, "preview-shots");
const VIEWPORT = { width: 390, height: 844, deviceScaleFactor: 2, isMobile: true, hasTouch: true };

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".json": "application/json",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".png": "image/png",
  ".svg": "image/svg+xml",
  ".ico": "image/x-icon",
  ".woff2": "font/woff2",
  ".woff": "font/woff",
};

function startStaticServer(rootDir) {
  return new Promise((resolve, reject) => {
    const server = http.createServer((req, res) => {
      const url = new URL(req.url, "http://127.0.0.1");
      let rel = decodeURIComponent(url.pathname);
      if (rel === "/") rel = "/index.html";
      const filePath = path.normalize(path.join(rootDir, rel));
      if (!filePath.startsWith(rootDir)) {
        res.writeHead(403);
        res.end("Forbidden");
        return;
      }
      fs.readFile(filePath, (err, data) => {
        if (err) {
          res.writeHead(404);
          res.end("Not found");
          return;
        }
        res.writeHead(200, { "Content-Type": MIME[path.extname(filePath)] || "application/octet-stream" });
        res.end(data);
      });
    });
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      resolve({ server, port, url: `http://127.0.0.1:${port}/` });
    });
    server.on("error", reject);
  });
}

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
    const body = document.body;
    const app = document.getElementById("app");
    const offenders = [];
    const maxW = doc.clientWidth;
    for (const el of document.querySelectorAll("body, #app, .app, .app-main, .view, .card, .bottom-nav, .app-header, .phase-banner, .drawer")) {
      if (!el || el.hidden) continue;
      if (el.scrollWidth > maxW + 1) {
        offenders.push(`${el.tagName}.${el.className} scroll=${el.scrollWidth} client=${el.clientWidth}`);
      }
    }
    return {
      documentScroll: doc.scrollWidth,
      documentClient: doc.clientWidth,
      bodyScroll: body.scrollWidth,
      appScroll: app ? app.scrollWidth : 0,
      offenders,
    };
  });
  const ok = box.documentScroll <= box.documentClient + 1 && box.offenders.length === 0;
  await assert(
    `no horizontal overflow (${label})`,
    ok,
    ok
      ? `scrollWidth=${box.documentScroll}, clientWidth=${box.documentClient}`
      : `scrollWidth=${box.documentScroll} clientWidth=${box.documentClient} offenders=${box.offenders.join(" | ")}`,
  );
}


async function assertMobileScrollLayout(page, label) {
  const info = await page.evaluate(() => {
    const doc = document.documentElement;
    const body = document.body;
    const app = document.getElementById("app");
    const main = document.querySelector(".app-main");
    const nav = document.querySelector(".bottom-nav");
    const mascot = document.querySelector(".mascot-tap");
    const cs = (el) => (el ? window.getComputedStyle(el) : null);
    const appCs = cs(app);
    const mainCs = cs(main);
    const htmlCs = cs(doc);
    const bodyCs = cs(body);
    const mascotCs = cs(mascot);
    let scrollWorked = false;
    let scrollTopAfter = 0;
    if (main) {
      const previous = main.scrollTop;
      const target = Math.min(main.scrollHeight - main.clientHeight, 80);
      main.scrollTop = target;
      scrollTopAfter = main.scrollTop;
      scrollWorked = main.scrollHeight > main.clientHeight + 1 ? main.scrollTop > 0 : true;
      main.scrollTop = previous;
    }
    const navBox = nav ? nav.getBoundingClientRect() : null;
    const mainBox = main ? main.getBoundingClientRect() : null;
    const contentBottom = main ? main.scrollHeight : 0;
    const mainPadBottom = mainCs ? parseFloat(mainCs.paddingBottom) || 0 : 0;
    const navOverlaps = Boolean(
      navBox && mainBox && mainPadBottom < navBox.height - 1
    );
    const offenders = [];
    const maxW = doc.clientWidth;
    for (const el of document.querySelectorAll("body, #app, .app, .app-main, .view, .card, .bottom-nav, .app-header, .phase-banner")) {
      if (!el || el.hidden) continue;
      if (el.scrollWidth > maxW + 1) {
        offenders.push(`${el.tagName}.${el.className} scroll=${el.scrollWidth} client=${el.clientWidth}`);
      }
    }
    const touch = (style) => (style ? style.touchAction : null);
    return {
      viewport: { w: window.innerWidth, h: window.innerHeight },
      docOverflow: htmlCs?.overflow,
      bodyOverflow: bodyCs?.overflow,
      appOverflow: appCs?.overflow,
      mainOverflowY: mainCs?.overflowY,
      htmlTouch: touch(htmlCs),
      bodyTouch: touch(bodyCs),
      mainTouch: touch(mainCs),
      mascotTouch: touch(mascotCs),
      mainScrollHeight: main ? main.scrollHeight : 0,
      mainClientHeight: main ? main.clientHeight : 0,
      scrollWorked,
      scrollTopAfter,
      mainPadBottom,
      navHeight: navBox ? navBox.height : 0,
      navOverlaps,
      documentScrollWidth: doc.scrollWidth,
      documentClientWidth: doc.clientWidth,
      offenders,
    };
  });
  await assert(
    `no horizontal overflow at ${label}`,
    info.documentScrollWidth <= info.documentClientWidth + 1 && info.offenders.length === 0,
    JSON.stringify(info),
  );
  await assert(
    `1-finger vertical scroller is .app-main at ${label}`,
    (info.docOverflow || "").includes("hidden")
      && (info.bodyOverflow || "").includes("hidden")
      && (info.appOverflow || "").includes("hidden")
      && (info.mainOverflowY === "auto" || info.mainOverflowY === "scroll")
      && String(info.htmlTouch || "").includes("pan-y")
      && String(info.bodyTouch || "").includes("pan-y")
      && String(info.mainTouch || "").includes("pan-y")
      && String(info.mascotTouch || "").includes("manipulation")
      && info.scrollWorked === true
      && info.navOverlaps === false,
    JSON.stringify(info),
  );
}


async function settle(page, ms = 450) {
  await new Promise((r) => setTimeout(r, ms));
}

async function visibleClick(page, selector) {
  await page.$eval(selector, (el) => {
    el.scrollIntoView({ block: "center", inline: "nearest" });
    el.click();
  });
}

async function main() {

  fs.mkdirSync(SHOTS, { recursive: true });
  const { server, url } = await startStaticServer(FRONTEND);
  const chrome = findChrome();
  console.log(`Serving ${FRONTEND} at ${url}`);
  console.log(`Chrome: ${chrome}`);

  const browser = await puppeteer.launch({
    executablePath: chrome,
    headless: "new",
    args: [
      "--no-sandbox",
      "--disable-dev-shm-usage",
      "--disable-gpu",
      "--font-render-hinting=none",
    ],
    defaultViewport: VIEWPORT,
  });

  const page = await browser.newPage();
  await page.setViewport(VIEWPORT);
  await page.emulateTimezone("Asia/Karachi");
  await page.evaluateOnNewDocument(() => {
    window.__openedUrls = [];
    window.open = (url) => {
      window.__openedUrls.push(String(url));
      return null;
    };
  });
  await page.setRequestInterception(true);
  page.on("request", (req) => {
    const reqUrl = req.url();
    // Do not wait on the official Telegram SDK during local preview tests.
    if (reqUrl.includes("telegram.org/js/telegram-web-app.js")) {
      return req.respond({
        status: 200,
        contentType: "application/javascript",
        body: "/* Telegram Web App SDK stubbed for Phase 1 local preview tests */",
      });
    }
    return req.continue();
  });

  const consoleErrors = [];
  const pageErrors = [];
  const failedRequests = [];

  page.on("console", (msg) => {
    if (msg.type() === "error") {
      consoleErrors.push(msg.text());
    }
  });
  page.on("pageerror", (err) => {
    pageErrors.push(String(err));
  });
  page.on("requestfailed", (req) => {
    const reqUrl = req.url();
    // Telegram SDK may be blocked or offline — ignore only that official script.
    if (reqUrl.includes("telegram.org/js/telegram-web-app.js")) return;
    failedRequests.push(`${req.method()} ${reqUrl} ${req.failure()?.errorText || ""}`);
  });

  try {
    await page.goto(url, { waitUntil: "load", timeout: 30000 });
    await page.evaluate(() => localStorage.clear());
    await page.reload({ waitUntil: "load", timeout: 30000 });
    await page.waitForSelector("[data-testid='mascot-tap']", { timeout: 10000 });
    await page.waitForFunction(() => {
      const img = document.getElementById("mascot-img");
      return img && img.complete && img.naturalWidth > 0;
    }, { timeout: 10000 });

    // 1. Console / page / request health
    await assert("zero page errors", pageErrors.length === 0, pageErrors.join(" || ") || "none");
    await assert("zero console errors", consoleErrors.length === 0, consoleErrors.join(" || ") || "none");
    await assert("zero failed local HTTP requests", failedRequests.length === 0, failedRequests.join(" || ") || "none");

    // 2. Mascot image loaded
    const mascot = await page.evaluate(() => {
      const img = document.getElementById("mascot-img");
      const header = document.querySelector(".brand-mascot");
      return {
        src: img?.getAttribute("src"),
        complete: img?.complete === true,
        naturalWidth: img?.naturalWidth || 0,
        headerComplete: header?.complete === true,
        headerWidth: header?.naturalWidth || 0,
      };
    });
    await assert(
      "mascot image assets/kryvex-mascot.jpg loaded",
      mascot.src === "assets/kryvex-mascot.jpg" && mascot.complete && mascot.naturalWidth > 0 && mascot.headerComplete && mascot.headerWidth > 0,
      JSON.stringify(mascot),
    );

    const banner = await page.$eval("[data-testid='phase-banner']", (el) => el.textContent.trim());
    await assert(
      "preview banner visible outside Telegram",
      banner.includes("Preview mode") && banner.includes("open KRYVEX in Telegram"),
      banner,
    );

    // 3. Navigation + overflow + screenshots
    await settle(page);
    await noOverflow(page, "home");
    await assertMobileScrollLayout(page, "390x844 home");
    await page.screenshot({ path: path.join(SHOTS, "01-home.png"), fullPage: false });

    await page.click("[data-testid='nav-earn']");
    await page.waitForSelector("[data-testid='view-earn']:not([hidden])");
    await settle(page);
    await noOverflow(page, "earn");
    await page.screenshot({ path: path.join(SHOTS, "02-earn.png"), fullPage: false });

    await page.click("[data-testid='nav-tasks']");
    await page.waitForSelector("[data-testid='view-tasks']:not([hidden])");
    await page.$eval("#social-tasks", (el) => el.scrollIntoView({ block: "start" }));
    await settle(page, 500);
    await noOverflow(page, "tasks");
    await page.screenshot({ path: path.join(SHOTS, "03-tasks-social.png"), fullPage: false });

    await page.click("[data-testid='nav-friends']");
    await page.waitForSelector("[data-testid='view-friends']:not([hidden])");
    await settle(page);
    await noOverflow(page, "friends");
    await page.screenshot({ path: path.join(SHOTS, "04-friends.png"), fullPage: false });

    await page.click("[data-testid='nav-leaderboard']");
    await page.waitForSelector("[data-testid='view-leaderboard']:not([hidden])");
    await page.click("[data-testid='lb-weekly']");
    await page.click("[data-testid='lb-all-time']");
    await page.click("[data-testid='lb-daily']");
    await settle(page);
    await noOverflow(page, "leaderboard");
    await page.screenshot({ path: path.join(SHOTS, "05-leaderboard.png"), fullPage: false });

    await page.click("[data-testid='nav-home']");
    await page.waitForSelector("[data-testid='view-home']:not([hidden])");
    await page.click("[data-testid='profile-btn']");
    await page.waitForSelector("[data-testid='profile-drawer']");
    const drawerVisible = await page.$eval("#drawer-backdrop", (el) => !el.hidden);
    await assert("profile / transaction history drawer opens", drawerVisible, "drawer visible");
    await settle(page);
    await noOverflow(page, "profile drawer");
    await page.screenshot({ path: path.join(SHOTS, "06-profile-history.png"), fullPage: false });
    await page.click("[data-testid='tab-history']");
    await page.waitForSelector("[data-testid='drawer-panel-history']:not([hidden])");
    await page.click("[data-testid='drawer-close']");
    await page.waitForFunction(() => document.getElementById("drawer-backdrop").hidden);

    // 4. Tap increments balance, remaining 1000 -> 999, logs a transaction
    const before = await page.evaluate(() => ({
      balance: document.querySelector("[data-testid='balance']").textContent.trim(),
      remaining: document.querySelector("[data-testid='remaining-taps']").textContent.trim(),
    }));
    await assert("starting balance is 0", before.balance === "0", before.balance);
    await assert("starting tap pace is Unlimited · Energy-based (no 0.2s cooldown)", before.remaining === "Unlimited · Energy-based", before.remaining);

    await visibleClick(page, "[data-testid='mascot-tap']");
    await page.waitForFunction(() => {
      return document.querySelector("[data-testid='balance']").textContent.trim() === "1";
    }, { timeout: 3000 });

    const afterTap = await page.evaluate(() => {
      const txs = window.KRYVEX.store.getSnapshot().transactions;
      return {
        balance: document.querySelector("[data-testid='balance']").textContent.trim(),
        remaining: document.querySelector("[data-testid='remaining-taps']").textContent.trim(),
        txCount: txs.length,
        last: txs[txs.length - 1],
      };
    });
    await assert("tap increments balance by +1", afterTap.balance === "1", afterTap.balance);
    await assert("unlimited energy-based label stays after a valid tap", afterTap.remaining === "Unlimited · Energy-based", afterTap.remaining);
    await assert(
      "tap is logged in the preview transaction ledger",
      afterTap.txCount === 1 && afterTap.last?.type === "tap" && afterTap.last?.amount === 1 && afterTap.last?.status === "preview",
      JSON.stringify(afterTap.last),
    );

    // 5. Automatic earning starts an 8-hour session and updates status
    await page.click("[data-testid='nav-earn']");
    await page.waitForSelector("[data-testid='view-earn']:not([hidden])");
    const idleStatus = await page.$eval("[data-testid='earning-status']", (el) => el.textContent.trim());
    await assert("earning starts idle", idleStatus === "Idle", idleStatus);
    await visibleClick(page, "[data-testid='start-session']");
    await page.waitForFunction(() => {
      const text = document.querySelector("[data-testid='earning-status']").textContent.trim();
      return text === "Active" || text === "Session complete";
    }, { timeout: 3000 });
    const session = await page.evaluate(() => {
      const snap = window.KRYVEX.store.getState().earning;
      const status = document.querySelector("[data-testid='earning-status']").textContent.trim();
      const collectDisabled = document.querySelector("[data-testid='collect-session']").disabled;
      return { snap, status, collectDisabled };
    });
    const started = session.snap.status === "active" && Boolean(session.snap.startedAt);
    await assert(
      "automatic earning starts an 8-hour session and updates status",
      started && session.status === "Active" && session.collectDisabled === false,
      JSON.stringify(session),
    );

    // 6. Daily check-in awards 500 once and blocks a duplicate claim
    await page.click("[data-testid='nav-home']");
    await page.waitForSelector("[data-testid='view-home']:not([hidden])");
    const balanceBeforeCheckin = await page.$eval("[data-testid='balance']", (el) => el.textContent.trim());
    await visibleClick(page, "[data-testid='checkin-btn']");
    await page.waitForFunction(() => {
      return document.querySelector("[data-testid='balance']").textContent.trim() === "501";
    }, { timeout: 5000 });
    const afterCheckin = await page.evaluate(() => {
      const snap = window.KRYVEX.store.getSnapshot();
      return {
        balance: document.querySelector("[data-testid='balance']").textContent.trim(),
        button: document.querySelector("[data-testid='checkin-btn']").textContent.trim(),
        disabled: document.querySelector("[data-testid='checkin-btn']").disabled,
        claimed: snap.checkinClaimedToday,
        lastTx: snap.transactions[snap.transactions.length - 1],
      };
    });
    await assert(
      "daily check-in awards 500 pts once",
      afterCheckin.balance === "501" && afterCheckin.claimed && afterCheckin.lastTx?.type === "checkin" && afterCheckin.lastTx?.amount === 500,
      `before=${balanceBeforeCheckin} after=${JSON.stringify(afterCheckin)}`,
    );

    await visibleClick(page, "[data-testid='checkin-btn']");
    await settle(page, 300);
    const afterDup = await page.evaluate(() => {
      const snap = window.KRYVEX.store.getSnapshot();
      const checkins = snap.transactions.filter((tx) => tx.type === "checkin");
      return {
        balance: document.querySelector("[data-testid='balance']").textContent.trim(),
        checkinCount: checkins.length,
        toast: document.querySelector(".toast")?.textContent || "",
      };
    });
    await assert(
      "duplicate daily check-in is blocked",
      afterDup.balance === "501" && afterDup.checkinCount === 1,
      JSON.stringify(afterDup),
    );

    // 7. Social cards render; claim/action never verify or award points
    await page.click("[data-testid='nav-tasks']");
    await page.waitForSelector("[data-testid='view-tasks']:not([hidden])");

    const social = await page.evaluate(() => {
      const platforms = ["youtube", "x", "tiktok", "telegram"];
      const expectedActions = {
        youtube: "Subscribe",
        x: "Follow",
        tiktok: "Follow",
        telegram: "Start Bot",
      };
      return platforms.map((id) => {
        const card = document.querySelector(`[data-testid='social-${id}']`);
        const logo = card?.querySelector(".social-logo svg");
        const name = card?.querySelector(".social-account")?.textContent.trim();
        const action = card?.querySelector(`[data-testid='social-${id}-action']`)?.textContent.trim();
        const claim = card?.querySelector(`[data-testid='social-${id}-claim']`)?.textContent.trim();
        const status = card?.querySelector(`[data-testid='social-${id}-status']`)?.textContent.trim();
        const reward = card?.querySelector(".reward-chip")?.textContent.trim();
        return {
          id,
          present: Boolean(card),
          hasLogo: Boolean(logo),
          name,
          action,
          expectedAction: expectedActions[id],
          claim,
          status,
          reward,
        };
      });
    });

    const socialOk = social.every((row) => (
      row.present &&
      row.hasLogo &&
      row.name === "KRYVEX Bot" &&
      row.action === row.expectedAction &&
      row.claim === "Claim" &&
      row.status === "Not started" &&
      /\d/.test(row.reward)
    ));
    await assert(
      "all 4 social media task cards render with logo, KRYVEX Bot, action, reward, status, claim",
      socialOk,
      JSON.stringify(social),
    );

    const balanceBeforeSocial = await page.$eval("[data-testid='balance']", (el) => el.textContent.trim());
    for (const id of ["youtube", "x", "tiktok", "telegram"]) {
      await visibleClick(page, `[data-testid='social-${id}-action']`);
      await settle(page, 200);
      await visibleClick(page, `[data-testid='social-${id}-claim']`);
      await settle(page, 200);
    }
    const afterSocial = await page.evaluate(() => {
      const statuses = ["youtube", "x", "tiktok", "telegram"].map((id) => ({
        id,
        status: document.querySelector(`[data-testid='social-${id}-status']`).textContent.trim(),
      }));
      const snap = window.KRYVEX.store.getSnapshot();
      return {
        statuses,
        balance: document.querySelector("[data-testid='balance']").textContent.trim(),
        socialTx: snap.transactions.filter((tx) => tx.type === "social_task").length,
        anyVerified: statuses.some((s) => s.status === "Verified"),
      };
    });
    await assert(
      "social action/claim never sets Verified and never awards points",
      afterSocial.balance === balanceBeforeSocial &&
        afterSocial.socialTx === 0 &&
        afterSocial.anyVerified === false &&
        afterSocial.statuses.every((s) => s.status === "Not started"),
      JSON.stringify(afterSocial),
    );

    const official = {
      youtube: "https://youtube.com/@kryvexbot",
      x: "https://x.com/KRYVEXBOTBOT",
      tiktok: "https://www.tiktok.com/@kryvexbot",
      telegram: "https://t.me/KRYVEX147",
    };
    const allowed = new Set(Object.values(official));
    const opened = await page.evaluate(() => window.__openedUrls || []);
    const toastText = await page.evaluate(() => {
      const toasts = [...document.querySelectorAll(".toast")].map((el) => el.textContent);
      return toasts.join(" | ");
    });
    await assert(
      "social action opens only the four official KRYVEX account URLs",
      Object.values(official).every((url) => opened.includes(url)) && opened.every((url) => allowed.has(url)),
      JSON.stringify({ opened, toastText }),
    );
    await assert(
      "opening official links still uses the honest non-verification message",
      toastText.includes("not proof of a follow or subscribe") || toastText.includes("official verification"),
      toastText || "(toast may have expired; official URL open was still checked)",
    );

    // 8. No invented URLs, no fake users
    const leaks = await page.evaluate((allowedList) => {
      const html = document.documentElement.innerHTML;
      const hrefs = [...document.querySelectorAll("a[href]")].map((a) => a.getAttribute("href"));
      const officialAttrs = [...document.querySelectorAll("[data-official-url]")].map((el) => el.getAttribute("data-official-url"));
      const allowedSet = new Set(allowedList);
      const found = [];
      const re = /https?:\/\/[^\s"'<>]+/gi;
      let match;
      while ((match = re.exec(html))) {
        found.push(match[0].replace(/[),.;]+$/, ""));
      }
      const isOfficial = (url) => {
        const clean = (url || "").split("?")[0];
        return allowedSet.has(url) || allowedSet.has(clean);
      };
      const urlHits = found.filter((url) => {
        const social = /youtube\.com|youtu\.be|x\.com|twitter\.com|tiktok\.com|t\.me/i.test(url);
        return social && !isOfficial(url);
      });
      const hrefHits = hrefs.filter((h) => {
        if (!/youtube\.com|youtu\.be|x\.com\/|twitter\.com|tiktok\.com|t\.me\//i.test(h || "")) return false;
        return !isOfficial(h);
      });
      const attrHits = officialAttrs.filter((url) => !isOfficial(url));
      const friendsEmpty = document.querySelector("[data-testid='friends-empty']")?.textContent.trim();
      const boardEmpty = document.querySelector("[data-testid='leaderboard-empty']")?.textContent.trim();
      const invited = document.querySelector("[data-testid='invited-count']")?.textContent.trim();
      const qualified = document.querySelector("[data-testid='qualified-count']")?.textContent.trim();
      const rank = document.querySelector("[data-testid='user-rank']")?.textContent.trim();
      const fakeListItems = [...document.querySelectorAll("[data-testid='referral-user'], [data-testid='leaderboard-row'], [data-testid='view-leaderboard'] tbody tr, [data-testid='view-leaderboard'] .player")].map((el) => el.textContent.trim());
      return {
        urlHits,
        hrefHits,
        attrHits,
        friendsEmpty,
        boardEmpty,
        invited,
        qualified,
        rank,
        fakeListItems,
      };
    }, [...allowed]);

    await page.click("[data-testid='nav-friends']");
    await page.waitForSelector("[data-testid='view-friends']:not([hidden])");
    await page.click("[data-testid='nav-leaderboard']");
    await page.waitForSelector("[data-testid='view-leaderboard']:not([hidden])");
    const emptyCopy = await page.evaluate(() => ({
      friends: document.querySelector("[data-testid='friends-empty']")?.textContent.trim(),
      board: document.querySelector("[data-testid='leaderboard-empty']")?.textContent.trim(),
      invited: document.querySelector("[data-testid='invited-count']")?.textContent.trim(),
      qualified: document.querySelector("[data-testid='qualified-count']")?.textContent.trim(),
      rank: document.querySelector("[data-testid='user-rank']")?.textContent.trim(),
    }));

    await assert(
      "no invented social URLs appear in the document or links",
      leaks.urlHits.length === 0 && leaks.hrefHits.length === 0 && leaks.attrHits.length === 0,
      JSON.stringify({ urlHits: leaks.urlHits, hrefHits: leaks.hrefHits, attrHits: leaks.attrHits }),
    );
    await assert(
      "no fake referral or leaderboard users",
      emptyCopy.friends?.includes("No referrals yet") &&
        emptyCopy.board?.includes("No rankings yet") &&
        emptyCopy.invited === "0" &&
        emptyCopy.qualified === "0" &&
        emptyCopy.rank === "Rank: --" &&
        leaks.fakeListItems.length === 0,
      JSON.stringify({ emptyCopy, fakeListItems: leaks.fakeListItems }),
    );

    const disclaimer = await page.evaluate(async () => {
      document.querySelector("[data-testid='profile-btn']").click();
      return document.querySelector("[data-testid='token-disclaimer']")?.textContent.replace(/\s+/g, " ").trim();
    });
    await assert(
      "off-chain token disclaimer is present",
      disclaimer.includes("1,000,000,000 KRYVEX") &&
        disclaimer.includes("off-chain") &&
        disclaimer.includes("no guaranteed monetary value"),
      disclaimer,
    );

    const drawerStillOpen = await page.evaluate(() => {
      const backdrop = document.getElementById("drawer-backdrop");
      return Boolean(backdrop && !backdrop.hidden);
    });
    if (drawerStillOpen) {
      await page.click("[data-testid='drawer-close']");
      await page.waitForFunction(() => document.getElementById("drawer-backdrop").hidden);
    }
    await page.click("[data-testid='nav-home']");
    await page.waitForSelector("[data-testid='view-home']:not([hidden])");
    await page.setViewport({ width: 360, height: 740, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
    await settle(page, 200);
    await noOverflow(page, "home 360x740");
    await assertMobileScrollLayout(page, "360x740 home");

    // ---------------- Energy-based tap-to-earn (Local Preview Mode) ----------------
    await page.setViewport(VIEWPORT);
    await page.evaluate((key) => {
      localStorage.removeItem(key);
    }, "kryvex.phase1.preview.v1");
    await page.reload({ waitUntil: "load", timeout: 30000 });
    await page.waitForSelector("[data-testid='energy-card']");
    const energyStart = await page.evaluate(() => ({
      value: document.querySelector("[data-testid='energy-value']").textContent.trim(),
      regen: document.querySelector("[data-testid='energy-regen']").textContent.trim(),
      depletedHidden: document.querySelector("[data-testid='energy-depleted']").hidden,
      fill: document.getElementById("energy-progress-fill").style.width,
      cooldownCopy: document.querySelector("[data-testid='tap-cooldown']").textContent.trim(),
      rule: document.querySelector("[data-testid='tap-pace-rule']").textContent.trim(),
      bodyText: document.body.innerText,
    }));
    await assert("energy card shows ENERGY 1,000 / 1,000", energyStart.value === "1,000 / 1,000", energyStart.value);
    await assert("energy progress bar starts full", energyStart.fill === "100%", energyStart.fill);
    await assert("regen indicator shows +1 energy / 3s · Full", energyStart.regen === "+1 energy / 3s · Full", energyStart.regen);
    await assert("depleted message hidden while energy is available", energyStart.depletedHidden === true, String(energyStart.depletedHidden));
    await assert(
      "no 0.2s cooldown copy when tap_cooldown_ms is 0",
      energyStart.cooldownCopy === "+1 energy / 3s · Unlimited daily" && !/0\.2\s?s|0\.2-second/.test(energyStart.bodyText),
      `${energyStart.cooldownCopy} | rule: ${energyStart.rule}`,
    );

    // Rapid taps: no client-side 200ms lock, every valid tap costs 1 energy and earns 1 point.
    await page.evaluate(() => {
      const btn = document.querySelector("[data-testid='mascot-tap']");
      for (let i = 0; i < 12; i += 1) btn.click();
    });
    await page.waitForFunction(() => document.querySelector("[data-testid='balance']").textContent.trim() === "12", { timeout: 3000 });
    const afterRapid = await page.evaluate(() => ({
      value: document.querySelector("[data-testid='energy-value']").textContent.trim(),
      regen: document.querySelector("[data-testid='energy-regen']").textContent.trim(),
      plus: document.querySelectorAll(".plus-float").length,
    }));
    await assert("12 rapid taps -> 12 points, 988 / 1,000 energy", afterRapid.value === "988 / 1,000", afterRapid.value);
    await assert("regen countdown shown below max", /^\+1 energy \/ 3s · Next \+1 in [1-3]s · Full in /.test(afterRapid.regen), afterRapid.regen);
    await assert("+1 animation spawned for valid taps", afterRapid.plus >= 1, String(afterRapid.plus));

    // Depleted state: 0 energy disables the mascot and shows a recharge countdown.
    await page.evaluate((key) => {
      const raw = JSON.parse(localStorage.getItem(key));
      raw.energy = { current: 0, lastUpdate: Date.now() };
      localStorage.setItem(key, JSON.stringify(raw));
    }, "kryvex.phase1.preview.v1");
    await page.reload({ waitUntil: "load", timeout: 30000 });
    await page.waitForSelector("[data-testid='energy-card']");
    await settle(page, 400);
    const depleted = await page.evaluate(() => {
      const btn = document.querySelector("[data-testid='mascot-tap']");
      const balanceBefore = document.querySelector("[data-testid='balance']").textContent.trim();
      btn.click();
      return {
        value: document.querySelector("[data-testid='energy-value']").textContent.trim(),
        msg: document.querySelector("[data-testid='energy-depleted']").textContent.trim(),
        hidden: document.querySelector("[data-testid='energy-depleted']").hidden,
        disabled: btn.disabled,
        caption: document.querySelector("[data-testid='tap-caption']").textContent.trim(),
        balanceBefore,
        balanceAfter: document.querySelector("[data-testid='balance']").textContent.trim(),
      };
    });
    await assert("energy depleted shows 0 / 1,000", depleted.value === "0 / 1,000", depleted.value);
    await assert(
      "Energy Depleted message with recharge countdown",
      !depleted.hidden && /^Energy depleted — next energy in [1-3]s$/.test(depleted.msg),
      depleted.msg,
    );
    await assert("mascot tapping disabled at 0 energy", depleted.disabled === true && depleted.caption === "RECHARGING…", `${depleted.disabled} ${depleted.caption}`);
    await assert("tap at 0 energy awards nothing", depleted.balanceBefore === depleted.balanceAfter, `${depleted.balanceBefore} -> ${depleted.balanceAfter}`);
    await page.screenshot({ path: path.join(SHOTS, "08-energy-depleted.png"), fullPage: false });
    await page.waitForFunction(() => {
      const btn = document.querySelector("[data-testid='mascot-tap']");
      return !btn.disabled && document.querySelector("[data-testid='energy-value']").textContent.trim() === "1 / 1,000";
    }, { timeout: 6000 });
    await pass("tapping re-enables automatically after +1 energy regenerates (3s)");
    await noOverflow(page, "home energy");
    await assertMobileScrollLayout(page, "390x844 home energy");

    // ---------------- Boss Battle screen (Local Preview Mode: honest, no fake data) ----------------
    {
      await page.evaluate(() => document.querySelector("[data-testid='nav-home']").click());
      await page.waitForSelector("[data-testid='view-home']:not([hidden])");
      const homeBanner = await page.$eval("[data-testid='home-boss-banner']", (el) => ({
        text: el.textContent.replace(/\s+/g, " ").trim(),
        img: el.querySelector("img").complete && el.querySelector("img").naturalWidth > 0,
      }));
      await assert("Home shows Boss Battle banner with bundled artwork", /Boss Battle/i.test(homeBanner.text) && homeBanner.img, JSON.stringify(homeBanner));
      await visibleClick(page, "[data-testid='home-boss-banner']");
      await page.waitForSelector("[data-testid='view-boss']:not([hidden])");
      await page.waitForFunction(() => {
        const img = document.querySelector("[data-testid='boss-image']");
        return img && img.complete && img.naturalWidth > 0;
      }, { timeout: 5000 });
      await settle(page);
      const bossPreview = await page.evaluate(() => ({
        attackDisabled: document.querySelector("[data-testid='boss-attack']").disabled,
        hint: document.querySelector("[data-testid='boss-attack-hint']").textContent.trim(),
        lbRows: document.querySelectorAll("[data-testid='boss-leaderboard'] li").length,
        lbEmpty: document.querySelector("[data-testid='boss-lb-empty']").textContent.trim(),
        disclaimer: document.querySelector("[data-testid='boss-disclaimer']").textContent.trim(),
        navActive: [...document.querySelectorAll(".nav-btn.is-active")].length,
      }));
      await assert("Boss screen reachable in 1 tap from Home", true);
      await assert("preview Boss screen: attack disabled, no fake leaderboard", bossPreview.attackDisabled && bossPreview.lbRows === 0 && /Telegram/.test(bossPreview.hint), JSON.stringify(bossPreview));
      await assert("Boss reward disclaimer states off-chain points", /off-chain/.test(bossPreview.disclaimer) && /not cryptocurrency/.test(bossPreview.disclaimer), bossPreview.disclaimer);
      await noOverflow(page, "boss 390x844");
      await assertMobileScrollLayout(page, "390x844 boss");
      await page.setViewport({ ...VIEWPORT, width: 360, height: 740 });
      await settle(page);
      await noOverflow(page, "boss 360x740");
      await assertMobileScrollLayout(page, "360x740 boss");
      await page.setViewport(VIEWPORT);
      await visibleClick(page, "[data-testid='boss-back']");
      await page.waitForSelector("[data-testid='view-home']:not([hidden])");
      await page.click("[data-testid='nav-earn']");
      await page.waitForSelector("[data-testid='view-earn']:not([hidden])");
      await visibleClick(page, "[data-testid='earn-boss-banner']");
      await page.waitForSelector("[data-testid='view-boss']:not([hidden])");
      await pass("Boss screen reachable in 1 tap from Earn");
      await page.click("[data-testid='nav-home']");
      await page.waitForSelector("[data-testid='view-home']:not([hidden])");
      await assert("preview Boss screen: zero console/page errors", consoleErrors.length === 0 && pageErrors.length === 0, [...consoleErrors, ...pageErrors].join(" || ") || "none");
    }

    // ---------------- Live mode (mocked backend): server-only points & energy ----------------
    {
      const livePage = await browser.newPage();
      await livePage.setViewport(VIEWPORT);
      const liveErrors = [];
      livePage.on("pageerror", (err) => liveErrors.push(String(err)));
      livePage.on("console", (msg) => { if (msg.type() === "error") liveErrors.push(msg.text()); });
      await livePage.evaluateOnNewDocument(() => {
        window.Telegram = {
          WebApp: {
            initData: "query_id=mock&user=%7B%22id%22%3A1%7D&auth_date=1&hash=mock",
            initDataUnsafe: { user: { id: 1, first_name: "Mock" } },
            ready() {}, expand() {}, onEvent() {}, setHeaderColor() {}, setBackgroundColor() {},
            HapticFeedback: { impactOccurred() {}, notificationOccurred() {} },
          },
        };
      });
      const server = { points: 2534, energy: 3, max: 1000, tapRequests: 0, tapsAccepted: 0 };
      const energyFields = () => ({
        current_energy: server.energy, max_energy: server.max, energy_per_tap: 1, energy_regen_seconds: 3,
        seconds_to_next_energy: server.energy >= server.max ? 0 : 2.5, seconds_to_full_energy: 0,
        tapping_enabled: true, points_per_tap: 1, tap_cooldown_ms: 0, total_valid_taps: 0, total_tap_points: 0,
        server_time: new Date().toISOString(),
      });
      const now = new Date().toISOString();
      const user = { id: 1, telegram_id: 1, username: "mock", first_name: "Mock", last_name: null, referral_code: "KVMOCK", status: "active", created_at: now, last_active_at: now };
      const boss = { hp: 999_000, energy: 2, myDamage: 0, attacks: 0, attackBodies: [] };
      const bossView = () => ({
        boss: { id: 5, name: "Void Titan", description: "Shared raid boss", image_url: "/assets/bosses/void-titan.svg", status: "active",
          total_hp: 1_000_000, current_hp: boss.hp, hp_percent: boss.hp / 10_000, start_time: now, end_time: now,
          seconds_remaining: 3600 * 5 + 125, seconds_until_start: 0, total_participants: 3, total_damage: 1_000_000 - boss.hp,
          total_attacks: boss.attacks, attack_damage_min: 10, attack_damage_max: 25, max_attack_energy: 100, energy_per_attack: 1,
          energy_regen_seconds: 60, attack_cooldown_seconds: 0, rewards_distributed_at: null },
        player: { current_energy: boss.energy, max_attack_energy: 100, energy_per_attack: 1, energy_regen_seconds: 60,
          seconds_to_next_energy: 30, seconds_to_full_energy: 5000, total_damage: boss.myDamage, attack_count: boss.attacks,
          rank: boss.attacks ? 3 : null, cooldown_remaining_ms: 0, attack_cooldown_seconds: 0, can_attack: boss.energy > 0 },
        leaderboard: [
          { rank: 1, user_id: 7, username: null, display_name: "Player #7", total_damage: 600_000, attack_count: 40 },
          { rank: 2, user_id: 8, username: null, display_name: "Ayesha", total_damage: 400_000 - boss.myDamage, attack_count: 30 },
          ...(boss.attacks ? [{ rank: 3, user_id: 1, username: "mock", display_name: "@mock", total_damage: boss.myDamage, attack_count: boss.attacks }] : []),
        ],
        reward_rules: { participation_reward: 500, min_damage_for_participation: 1, rank_1_reward: 10000, rank_2_reward: 5000, rank_3_reward: 2500, rank_4_to_10_reward: 1000, paid_only_if_defeated: true, disclaimer: "off-chain" },
        my_rewards: [],
        server_time: now,
      });
      const json = (req, status, body) => req.respond({ status, contentType: "application/json", headers: { "Access-Control-Allow-Origin": "*" }, body: JSON.stringify(body) });
      await livePage.setRequestInterception(true);
      livePage.on("request", (req) => {
        const u = new URL(req.url());
        if (u.href.includes("telegram.org/js/telegram-web-app.js")) {
          return req.respond({ status: 200, contentType: "application/javascript", body: "/* stub */" });
        }
        if (!u.pathname.startsWith("/api/v1/")) return req.continue();
        const route = u.pathname.slice("/api/v1".length);
        const balance = { current_points: server.points, total_earned: server.points, total_taps: server.tapsAccepted };
        if (route === "/auth/telegram") return json(req, 200, { access_token: "mock", token_type: "bearer", expires_in: 3600, user, balance, energy: { ...energyFields(), daily_tap_limit: null } });
        if (route === "/auth/me") return json(req, 200, { user, balance, energy: { ...energyFields(), daily_tap_limit: null } });
        if (route === "/config/public") return json(req, 200, { tap_reward: 1, points_per_tap: 1, daily_tap_limit: null, tap_cooldown_ms: 0, max_taps_per_minute: 1000, max_energy: 1000, energy_per_tap: 1, energy_regen_seconds: 3, tapping_enabled: true, hourly_earn_rate: 100, max_earn_hours: 8, daily_checkin_reward: 500, referral_reward: 2000 });
        if (route === "/taps/status") return json(req, 200, { ...balance, taps_today: 0, daily_tap_limit: null, tap_reward: 1, max_taps_per_minute: 1000, next_allowed_at: now, remaining_cooldown_ms: 0, ...energyFields() });
        if (route === "/taps" && req.method() === "POST") {
          server.tapRequests += 1;
          const body = JSON.parse(req.postData() || "{}");
          if (server.energy < 1) {
            return json(req, 429, { detail: { code: "energy_depleted", message: "Energy depleted. Wait for it to recharge.", ...energyFields() } });
          }
          const accepted = Math.min(body.tap_count || 1, server.energy);
          server.energy -= accepted;
          server.tapsAccepted += accepted;
          // Server-chosen points (+100 per tap) prove the UI never computes rewards locally.
          server.points += accepted * 100;
          return json(req, 200, { accepted: true, idempotent: false, points_awarded: accepted * 100, tap_count: accepted, current_points: server.points, total_taps: server.tapsAccepted, taps_today: server.tapsAccepted, daily_tap_limit: null, next_allowed_at: now, remaining_cooldown_ms: 0, transaction_id: server.tapRequests, ...energyFields() });
        }
        if (route === "/earning/status") return json(req, 200, { status: "idle", started_at: null, hourly_rate: 100, max_hours: 8 });
        if (route === "/checkin/status") return json(req, 200, { claimed_today: false, current_streak: 0, history: [] });
        if (route === "/tasks" || route === "/social-tasks" || route === "/transactions") return json(req, 200, { items: [] });
        if (route === "/referrals") return json(req, 200, { referral_link: "https://t.me/mock", invited_count: 0, qualified_count: 0, invites: [] });
        if (route.startsWith("/leaderboard")) return json(req, 200, { entries: [], current_user_rank: null });
        if (route === "/profile") return json(req, 200, { task_history: [] });
        if (route === "/achievements") return json(req, 200, { items: [], unlocked_count: 0, claimed_count: 0, total_count: 0, claimable_points: 0 });
        if (route === "/ton/config") return json(req, 200, { enabled: false, network: "mainnet", manifest_path: "/tonconnect-manifest.json", twa_return_url: null, products: [{ code: "energy_refill", title: "Instant Energy Refill", description: "Refills your tap energy.", price_ton: "0.1", price_nano: 100000000 }] });
        if (route === "/boss/current") return json(req, 200, bossView());
        if (route.startsWith("/boss/") && route.endsWith("/attack") && req.method() === "POST") {
          const body = JSON.parse(req.postData() || "{}");
          boss.attackBodies.push(body);
          if (boss.energy < 1) return json(req, 429, { detail: { code: "attack_energy_depleted", message: "Attack energy depleted.", current_energy: 0, seconds_to_next_energy: 42 } });
          // Server-chosen damage (77) proves the UI never computes damage locally.
          boss.hp -= 77; boss.energy -= 1; boss.myDamage += 77; boss.attacks += 1;
          return json(req, 200, { ...bossView(), attack: { id: boss.attacks, idempotent: false, damage_dealt: 77, boss_hp_before: boss.hp + 77, boss_hp_after: boss.hp, energy_spent: 1, is_killing_blow: false, created_at: now } });
        }
        return json(req, 404, { detail: "not mocked" });
      });
      await livePage.goto(url, { waitUntil: "load", timeout: 30000 });
      await livePage.waitForFunction(() => document.querySelector(".phase-chip")?.textContent.trim() === "Live Mode", { timeout: 10000 });
      await livePage.waitForFunction(() => document.querySelector("[data-testid='energy-value']").textContent.trim() === "3 / 1,000", { timeout: 5000 });
      await pass("live mode shows backend energy 3 / 1,000");
      await livePage.evaluate(() => {
        const btn = document.querySelector("[data-testid='mascot-tap']");
        for (let i = 0; i < 6; i += 1) btn.click();
      });
      await livePage.waitForFunction(() => document.querySelector("[data-testid='energy-value']").textContent.trim() === "0 / 1,000", { timeout: 5000 });
      await settle(livePage, 300);
      const live = await livePage.evaluate(() => ({
        balance: document.querySelector("[data-testid='balance']").textContent.trim(),
        disabled: document.querySelector("[data-testid='mascot-tap']").disabled,
        msg: document.querySelector("[data-testid='energy-depleted']").textContent.trim(),
        hidden: document.querySelector("[data-testid='energy-depleted']").hidden,
      }));
      await assert("live balance comes only from backend responses (2,534 + 3x100)", live.balance === "2,834", live.balance);
      await assert("live: only taps with energy were sent/accepted (3)", server.tapsAccepted === 3, `accepted=${server.tapsAccepted} requests=${server.tapRequests}`);
      await assert("live depleted state disables mascot with countdown", live.disabled === true && !live.hidden && /next energy in/.test(live.msg), `${live.disabled} ${live.msg}`);
      await assert("live mode: zero console/page errors", liveErrors.length === 0, liveErrors.join(" || ") || "none");

      // Live Boss Battle (mocked server): banner, screen, server-side damage only.
      await livePage.waitForFunction(() => /Void Titan/.test(document.querySelector("[data-testid='home-boss-banner']").textContent), { timeout: 5000 });
      const liveBanner = await livePage.$eval("[data-testid='home-boss-banner']", (el) => el.textContent.replace(/\s+/g, " ").trim());
      await assert("live Home banner shows Boss name, Active status and HP", /Active/.test(liveBanner) && /999,000 HP left/.test(liveBanner), liveBanner);
      await livePage.$eval("[data-testid='home-boss-banner']", (el) => el.click());
      await livePage.waitForSelector("[data-testid='view-boss']:not([hidden])");
      await livePage.waitForFunction(() => document.querySelector("[data-testid='boss-hp-text']").textContent.trim() === "999,000 / 1,000,000", { timeout: 5000 });
      const bossLive = await livePage.evaluate(() => ({
        name: document.querySelector("[data-testid='boss-name']").textContent.trim(),
        status: document.querySelector("[data-testid='boss-status']").textContent.trim(),
        timer: document.querySelector("[data-testid='boss-timer']").textContent.trim(),
        energy: document.querySelector("[data-testid='boss-energy-value']").textContent.trim(),
        lb: [...document.querySelectorAll("[data-testid='boss-leaderboard'] .boss-lb-name")].map((el) => el.textContent.trim()),
        rules: document.querySelector("[data-testid='boss-reward-rules']").textContent.replace(/\s+/g, " "),
        img: document.querySelector("[data-testid='boss-image']").getAttribute("src"),
        disabled: document.querySelector("[data-testid='boss-attack']").disabled,
      }));
      await assert("live Boss screen shows name, Active badge, countdown and energy", bossLive.name === "Void Titan" && bossLive.status === "Active" && /^0?5:0[12]:\d\d$/.test(bossLive.timer) && bossLive.energy === "2 / 100" && !bossLive.disabled, JSON.stringify(bossLive));
      await assert("live Boss leaderboard renders DB names safely (no username -> fallback)", bossLive.lb[0] === "Player #7" && bossLive.lb[1] === "Ayesha" && !bossLive.lb.some((n) => /null|undefined|None/.test(n)), bossLive.lb.join(" | "));
      await assert("live reward rules show participation + rank bonuses", /500 pts/.test(bossLive.rules) && /10,000 pts/.test(bossLive.rules) && /Ranks #4–10/.test(bossLive.rules), bossLive.rules);
      await assert("live Boss artwork uses the server-selected preset", bossLive.img === "assets/bosses/void-titan.svg", bossLive.img);
      await livePage.$eval("[data-testid='boss-attack']", (el) => el.click());
      await livePage.waitForFunction(() => document.querySelector("[data-testid='boss-hp-text']").textContent.trim() === "998,923 / 1,000,000", { timeout: 5000 });
      const afterAttack = await livePage.evaluate(() => ({
        popups: [...document.querySelectorAll(".boss-dmg")].map((el) => el.textContent),
        energy: document.querySelector("[data-testid='boss-energy-value']").textContent.trim(),
        myDamage: document.querySelector("[data-testid='boss-my-damage']").textContent.trim(),
        rank: document.querySelector("[data-testid='boss-my-rank']").textContent.trim(),
        me: document.querySelector(".boss-lb-row.is-me .boss-lb-name")?.textContent.trim(),
      }));
      await assert("live attack: HP/energy/damage come only from the server response (-77)", afterAttack.popups.includes("-77") && afterAttack.energy === "1 / 100" && afterAttack.myDamage === "77" && afterAttack.rank === "#3" && /@mock/.test(afterAttack.me || ""), JSON.stringify(afterAttack));
      const sent = boss.attackBodies[0] || {};
      await assert("live attack request sends only an idempotency key (no damage/energy/user id)", Object.keys(sent).join(",") === "idempotency_key" && /^atk_/.test(sent.idempotency_key), JSON.stringify(sent));
      await livePage.$eval("[data-testid='boss-attack']", (el) => el.click());
      await livePage.waitForFunction(() => document.querySelector("[data-testid='boss-energy-value']").textContent.trim() === "0 / 100", { timeout: 5000 });
      await settle(livePage, 300);
      const depletedBoss = await livePage.evaluate(() => ({
        disabled: document.querySelector("[data-testid='boss-attack']").disabled,
        hint: document.querySelector("[data-testid='boss-attack-hint']").textContent.trim(),
      }));
      await assert("live Boss energy depleted state disables ATTACK with recharge countdown", depletedBoss.disabled && /depleted — recharging, next attack in \d+s/.test(depletedBoss.hint), JSON.stringify(depletedBoss));
      await assert("live: distinct idempotency key per attack", new Set(boss.attackBodies.map((b) => b.idempotency_key)).size === boss.attackBodies.length && boss.attackBodies.length === 2, String(boss.attackBodies.length));
      await noOverflow(livePage, "live boss 390x844");
      await assertMobileScrollLayout(livePage, "390x844 live boss");
      await livePage.screenshot({ path: path.join(SHOTS, "09-boss-battle.png"), fullPage: false });
      await livePage.setViewport({ ...VIEWPORT, width: 360, height: 740 });
      await settle(livePage);
      await noOverflow(livePage, "live boss 360x740");
      await assertMobileScrollLayout(livePage, "360x740 live boss");
      await livePage.screenshot({ path: path.join(SHOTS, "10-boss-battle-360.png"), fullPage: false });
      await assert("live Boss Battle: zero console/page errors", liveErrors.length === 0, liveErrors.join(" || ") || "none");
      await livePage.close();
    }

    const shots = fs.readdirSync(SHOTS).sort();
    await assert(
      "all 6 mobile screenshots were written",
      [
        "01-home.png",
        "02-earn.png",
        "03-tasks-social.png",
        "04-friends.png",
        "05-leaderboard.png",
        "06-profile-history.png",
      ].every((name) => shots.includes(name)),
      shots.join(", "),
    );
  } catch (err) {
    fail("test runner", err.stack || String(err));
  } finally {
    await browser.close();
    server.close();
  }

  console.log("");
  console.log(`Results: ${results.length - failed} passed, ${failed} failed, ${results.length} total`);
  if (failed > 0) {
    process.exitCode = 1;
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
