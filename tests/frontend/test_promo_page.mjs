/**
 * Headless Chrome checks for the public KRYVEX promo landing page.
 * Screenshots are written outside the repo (default: /workspace/promo-shots).
 */
import http from "node:http";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import puppeteer from "puppeteer-core";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "../..");
const FRONTEND = path.join(ROOT, "frontend");
const PROMO = path.join(FRONTEND, "promo");

function defaultShotDir() {
  if (process.env.PROMO_SHOTS_DIR) return process.env.PROMO_SHOTS_DIR;
  if (fs.existsSync("/workspace")) return "/workspace/promo-shots";
  return path.join(os.tmpdir(), "kryvex-promo-shots");
}

const SHOTS = defaultShotDir();
const MIME = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".svg": "image/svg+xml",
  ".woff2": "font/woff2",
  ".woff": "font/woff",
};

function resolvePublicPath(urlPath) {
  let rel = decodeURIComponent(urlPath);
  if (rel === "/promo" || rel === "/promo/") {
    return path.join(PROMO, "index.html");
  }
  if (rel.startsWith("/promo/")) {
    return path.normalize(path.join(PROMO, rel.slice("/promo/".length)));
  }
  if (rel.startsWith("/assets/")) {
    return path.normalize(path.join(FRONTEND, rel.slice(1)));
  }
  return null;
}

function startServer() {
  return new Promise((resolve, reject) => {
    const server = http.createServer((req, res) => {
      const url = new URL(req.url, "http://127.0.0.1");
      const filePath = resolvePublicPath(url.pathname);
      if (!filePath) {
        res.writeHead(404);
        res.end("Not found");
        return;
      }
      const allowedRoots = [PROMO, path.join(FRONTEND, "assets")];
      if (!allowedRoots.some((root) => filePath.startsWith(root + path.sep) || filePath === path.join(PROMO, "index.html"))) {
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
      resolve({ server, url: `http://127.0.0.1:${port}/promo` });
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
  console.log(`  PASS  ${name}${detail ? " — " + detail : ""}`);
}

function fail(name, detail = "") {
  failed += 1;
  results.push({ name, ok: false, detail });
  console.log(`  FAIL  ${name}${detail ? " — " + detail : ""}`);
}

function assert(name, condition, detail = "") {
  if (condition) pass(name, detail);
  else fail(name, detail || "assertion failed");
}

async function inspectPage(page, label) {
  const errors = [];
  const onError = (msg) => errors.push(msg);
  const onConsole = (msg) => {
    if (msg.type() === "error") errors.push(msg.text());
  };
  const onPageError = (err) => errors.push(String(err));
  page.on("console", onConsole);
  page.on("pageerror", onPageError);

  const failedLocal = [];
  page.on("requestfailed", (req) => {
    const reqUrl = req.url();
    if (reqUrl.startsWith("http://127.0.0.1") || reqUrl.startsWith("http://localhost")) {
      failedLocal.push(`${req.method()} ${reqUrl} ${req.failure()?.errorText || ""}`);
    }
  });

  return {
    errors,
    failedLocal,
    cleanup() {
      page.off("console", onConsole);
      page.off("pageerror", onPageError);
    },
  };
}

async function runViewport(browser, baseUrl, viewport, shotName) {
  const page = await browser.newPage();
  await page.setViewport(viewport);
  const probe = await inspectPage(page, shotName);
  const response = await page.goto(baseUrl, { waitUntil: "networkidle0", timeout: 30000 });
  assert(`${shotName}: HTTP 200`, response && response.status() === 200, `status=${response && response.status()}`);

  const title = await page.title();
  assert(`${shotName}: title mentions KRYVEX`, /KRYVEX/i.test(title), title);

  const content = await page.evaluate(() => ({
    h1: document.querySelector("h1")?.textContent?.trim() || "",
    ctaCount: document.querySelectorAll('a[data-cta="play"]').length,
    ctaHrefs: [...document.querySelectorAll('a[data-cta="play"]')].map((a) => a.getAttribute("href")),
    hasDisclaimer: /in-app points, not cryptocurrency/i.test(document.body.innerText),
    hasFeatures: Boolean(document.querySelector("#features")),
    hasHow: Boolean(document.querySelector("#how")),
    hasFaq: Boolean(document.querySelector("#faq")),
    hasCommunity: Boolean(document.querySelector("#community")),
    hasBoss: Boolean(document.querySelector("#boss")),
    overflow: {
      doc: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      body: document.body.scrollWidth - document.body.clientWidth,
    },
  }));

  assert(`${shotName}: hero headline present`, /Tap\. Earn\. Battle/i.test(content.h1), content.h1);
  assert(`${shotName}: Play on Telegram CTAs present`, content.ctaCount >= 2, `count=${content.ctaCount}`);
  assert(
    `${shotName}: CTA targets official channel`,
    content.ctaHrefs.every((href) => href === "https://t.me/KRYVEX147"),
    content.ctaHrefs.join(", ")
  );
  assert(`${shotName}: honest points disclaimer visible`, content.hasDisclaimer);
  assert(`${shotName}: features section`, content.hasFeatures);
  assert(`${shotName}: how-it-works section`, content.hasHow);
  assert(`${shotName}: community section`, content.hasCommunity);
  assert(`${shotName}: FAQ section`, content.hasFaq);
  assert(`${shotName}: boss section`, content.hasBoss);

  // Expand FAQs and re-check overflow on the full page height.
  await page.evaluate(() => {
    document.querySelectorAll("#faq details").forEach((el) => { el.open = true; });
  });
  const overflowAfter = await page.evaluate(() => ({
    doc: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    body: document.body.scrollWidth - document.body.clientWidth,
  }));
  assert(
    `${shotName}: no horizontal overflow`,
    overflowAfter.doc <= 0 && overflowAfter.body <= 0,
    `doc=${overflowAfter.doc} body=${overflowAfter.body}`
  );

  fs.mkdirSync(SHOTS, { recursive: true });
  const shotPath = path.join(SHOTS, shotName);
  await page.screenshot({ path: shotPath, fullPage: true, type: "png" });
  assert(`${shotName}: screenshot written`, fs.existsSync(shotPath), shotPath);

  probe.cleanup();
  assert(`${shotName}: zero console errors`, probe.errors.length === 0, probe.errors.join(" || ") || "none");
  assert(`${shotName}: zero failed local requests`, probe.failedLocal.length === 0, probe.failedLocal.join(" || ") || "none");
  await page.close();
}

async function main() {
  fs.mkdirSync(SHOTS, { recursive: true });
  const { server, url } = await startServer();
  const browser = await puppeteer.launch({
    executablePath: findChrome(),
    args: ["--no-sandbox", "--disable-dev-shm-usage", "--font-render-hinting=none"],
    headless: "new",
  });
  try {
    console.log(`Promo page tests against ${url}`);
    console.log(`Screenshots → ${SHOTS}`);
    await runViewport(
      browser,
      url,
      { width: 390, height: 844, deviceScaleFactor: 2, isMobile: true, hasTouch: true },
      "promo-mobile-390x844.png"
    );
    await runViewport(
      browser,
      url,
      { width: 360, height: 740, deviceScaleFactor: 2, isMobile: true, hasTouch: true },
      "promo-mobile-360x740.png"
    );
    await runViewport(
      browser,
      url,
      { width: 1280, height: 800, deviceScaleFactor: 1, isMobile: false, hasTouch: false },
      "promo-desktop-1280.png"
    );
  } finally {
    await browser.close();
    server.close();
  }

  console.log(`Results: ${results.length - failed} passed, ${failed} failed, ${results.length} total`);
  if (failed > 0) process.exitCode = 1;
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
