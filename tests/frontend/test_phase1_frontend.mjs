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
      "Phase 1 preview banner visible",
      banner.includes("Phase 1 Preview") && banner.includes("Backend connects in Phase 4"),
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
    await assert("starting tap pace is Unlimited · 0.2s Pace", before.remaining === "Unlimited · 0.2s Pace", before.remaining);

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
    await assert("unlimited 0.2s-pace label stays after a valid tap", afterTap.remaining === "Unlimited · 0.2s Pace", afterTap.remaining);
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
        emptyCopy.board?.includes("Live rankings load from the server in Phase 10") &&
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
