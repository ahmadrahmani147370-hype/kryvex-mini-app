/**
 * KRYVEX TON Boost Shop — UI controller.
 *
 * The user connects a TON wallet with TON Connect (@tonconnect/ui, loaded
 * lazily from a CDN so a CDN outage can never break the game). Buying works in
 * three steps, all validated by the server:
 *   1. POST /ton/orders         -> order with receiver, amount and unique comment
 *   2. wallet.sendTransaction   -> the user approves the transfer in their wallet
 *   3. POST /ton/orders/:id/verify (polled) -> server checks the chain, grants once
 * Prices, receiver and payload come from the backend; the client never decides
 * what was paid. If the owner has not set a receiver address the shop shows
 * "coming soon".
 */
import { api } from "./api.js";

// Pinned version + subresource integrity: the CDN cannot swap the script.
const TONCONNECT_SRC = "https://cdn.jsdelivr.net/npm/@tonconnect/ui@6.2.0/dist/tonconnect-ui.min.js";
const TONCONNECT_SRI = "sha384-PajGrtnHrkneh4OaKGSkEme898qKnb3sRQpHrXYeGD2tRkIeDGn8QLSX55ilbLdc";

const $ = (sel, root = document) => root.querySelector(sel);

let deps = { toast: () => {}, haptic: () => {}, isLive: () => false };
let config = null;
let tonUi = null;
let loadingUi = null;
let busy = false;
let queued = 0;
let shields = 0;
let isPro = false;
let proUntil = null;
let pendingOrders = [];

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function setStatus(label, kind) {
  const el = $("[data-shop-status]");
  if (!el) return;
  el.className = `status-pill status-${kind}`;
  el.textContent = label;
}

function loadScript() {
  if (window.TON_CONNECT_UI) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const el = document.createElement("script");
    el.src = TONCONNECT_SRC;
    el.integrity = TONCONNECT_SRI;
    el.crossOrigin = "anonymous";
    el.async = true;
    el.onload = () => resolve();
    el.onerror = () => reject(new Error("Could not load the TON Connect library."));
    document.head.appendChild(el);
  });
}

async function ensureTonUi() {
  if (tonUi) return tonUi;
  if (!loadingUi) {
    loadingUi = (async () => {
      await loadScript();
      const options = {
        manifestUrl: `${window.location.origin}${config.manifest_path || "/tonconnect-manifest.json"}`,
      };
      if (config.twa_return_url) options.actionsConfiguration = { twaReturnUrl: config.twa_return_url };
      const ui = new window.TON_CONNECT_UI.TonConnectUI(options);
      ui.onStatusChange(() => renderWallet());
      // Wait for a saved wallet session to be restored so `connected` is accurate.
      try {
        await ui.connectionRestored;
      } catch {
        // A failed restore just means the user connects again.
      }
      tonUi = ui;
      return ui;
    })().catch((err) => {
      loadingUi = null;
      throw err;
    });
  }
  return loadingUi;
}

function isConnected() {
  return Boolean(tonUi && tonUi.connected);
}

function renderWallet() {
  const connectBtn = $("[data-shop-connect]");
  const note = $("[data-shop-wallet-note]");
  if (connectBtn) {
    connectBtn.textContent = isConnected() ? "Disconnect wallet" : "Connect TON wallet";
    connectBtn.disabled = busy;
  }
  if (note) {
    const addr = tonUi && tonUi.account ? tonUi.account.address : "";
    note.hidden = !isConnected();
    note.textContent = isConnected() ? "Wallet connected." : "";
    void addr; // The raw address is never shown or sent: payment is matched by order comment.
  }
  document.querySelectorAll("[data-shop-buy]").forEach((btn) => {
    btn.disabled = busy;
    const extend = btn.dataset.shopBuy === "pro_monthly" && isPro;
    btn.textContent = isConnected()
      ? `${extend ? "Extend for" : "Buy for"} ${btn.dataset.price} TON`
      : "Connect wallet to buy";
  });
}

function renderProducts() {
  const box = $("[data-shop-products]");
  if (!box || !config) return;
  box.innerHTML = config.products
    .map(
      (p) => `
      <div class="shop-item" data-testid="shop-item-${escapeHtml(p.code)}">
        <div class="shop-item-head">
          <span class="shop-item-title">${escapeHtml(p.title)}</span>
          <span class="shop-item-price">${escapeHtml(p.price_ton)} TON</span>
        </div>
        <p class="muted">${escapeHtml(p.description)}</p>
        ${
          config.enabled
            ? `<button type="button" class="btn btn-primary" data-shop-buy="${escapeHtml(p.code)}" data-price="${escapeHtml(p.price_ton)}">Connect wallet to buy</button>`
            : `<button type="button" class="btn btn-secondary" disabled>Coming soon</button>`
        }
      </div>`,
    )
    .join("");
  box.querySelectorAll("[data-shop-buy]").forEach((btn) => {
    btn.addEventListener("click", () => buy(btn.dataset.shopBuy));
  });
}

function renderPending() {
  const note = $("[data-shop-note]");
  if (!note) return;
  const base =
    "Payments are made on-chain with TON Connect. Your wallet shows the exact amount before you confirm. Purchases are final.";
  const extra = [];
  if (isPro && proUntil) {
    const until = new Date(proUntil);
    if (!Number.isNaN(until.getTime())) extra.push(`KRYVEX Pro is active until ${until.toLocaleDateString()}.`);
  }
  if (shields > 0) extra.push(`${shields} Streak Shield${shields > 1 ? "s" : ""} ready: used automatically if you miss up to 3 days.`);
  if (queued > 0) extra.push(`${queued} 2x auto-earn boost${queued > 1 ? "s" : ""} ready: it applies when you start your next session.`);
  if (pendingOrders.length > 0) extra.push("You have an unconfirmed payment. If you already paid, tap below to check it.");
  note.textContent = [...extra, base].join(" ");
  let btn = $("[data-shop-check]");
  if (pendingOrders.length > 0 && config && config.enabled) {
    if (!btn) {
      btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-secondary";
      btn.dataset.shopCheck = "1";
      btn.textContent = "Check my payment";
      btn.addEventListener("click", checkPending);
      note.insertAdjacentElement("beforebegin", btn);
    }
    btn.disabled = busy;
  } else if (btn) {
    btn.remove();
  }
}

async function refreshOrders() {
  try {
    const data = await api.tonOrders();
    queued = Number(data.double_earn_queued || 0);
    shields = Number(data.streak_shield_queued || 0);
    isPro = Boolean(data.is_pro);
    proUntil = data.pro_until || null;
    pendingOrders = (data.items || []).filter((o) => o.status === "pending");
  } catch {
    // Optional UI: ignore.
  }
  renderWallet();
  renderPending();
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** Poll the server until the order is paid. Resolves with the verified order or null. */
async function pollOrder(orderId, { attempts = 24, delayMs = 5000 } = {}) {
  for (let i = 0; i < attempts; i += 1) {
    try {
      const res = await api.verifyTonOrder(orderId);
      if (res.status === "paid") return res;
    } catch (err) {
      if (err.status && err.status < 500 && err.status !== 429) throw err;
    }
    await sleep(delayMs);
  }
  return null;
}

function announceGranted(res) {
  deps.haptic("success");
  if (res.product_code === "energy_refill") {
    deps.toast("Payment confirmed. Energy refilled!", "success");
  } else if (res.product_code === "pro_monthly") {
    deps.toast("Payment confirmed. KRYVEX Pro is active!", "success");
  } else if (res.product_code === "streak_shield") {
    deps.toast("Payment confirmed. Your streak is protected for up to 3 missed days.", "success");
  } else if (res.boost_active) {
    deps.toast("Payment confirmed. 2x auto-earn is active on your session!", "success");
  } else {
    deps.toast("Payment confirmed. 2x auto-earn will apply to your next session.", "success");
  }
  document.dispatchEvent(new CustomEvent("kryvex:refresh"));
  refreshOrders();
}

function setBusy(value) {
  busy = value;
  renderWallet();
  renderPending();
}

async function buy(productCode) {
  if (busy || !config || !config.enabled) return;
  if (!deps.isLive()) {
    deps.toast("Open KRYVEX in Telegram to use the shop.", "warning");
    return;
  }
  setBusy(true);
  try {
    const ui = await ensureTonUi();
    if (!ui.connected) {
      setBusy(false);
      await ui.openModal();
      return;
    }
    const order = await api.createTonOrder(productCode);
    try {
      await ui.sendTransaction({
        validUntil: order.valid_until,
        network: order.network,
        messages: [
          { address: order.receiver_address, amount: String(order.amount_nano), payload: order.payload },
        ],
      });
    } catch (err) {
      // User rejected or closed the wallet: nothing was sent.
      deps.toast("Payment cancelled. Nothing was charged.", "info");
      void err;
      await refreshOrders();
      return;
    }
    deps.toast("Payment sent. Waiting for the TON network to confirm…", "info");
    const result = await pollOrder(order.order_id);
    if (result) {
      announceGranted(result);
    } else {
      deps.toast("Still confirming. Tap “Check my payment” in a minute.", "warning");
    }
  } catch (err) {
    deps.toast(err.message || "Could not start the payment.", "warning");
  } finally {
    setBusy(false);
    await refreshOrders();
  }
}

async function checkPending() {
  if (busy || pendingOrders.length === 0) return;
  setBusy(true);
  try {
    let any = false;
    for (const order of pendingOrders) {
      const result = await pollOrder(order.order_id, { attempts: 2, delayMs: 3000 });
      if (result) {
        any = true;
        announceGranted(result);
      }
    }
    if (!any) deps.toast("No payment found yet. Try again in a minute.", "info");
  } catch (err) {
    deps.toast(err.message || "Could not check the payment.", "warning");
  } finally {
    setBusy(false);
    await refreshOrders();
  }
}

async function onConnectClick() {
  try {
    const ui = await ensureTonUi();
    if (ui.connected) await ui.disconnect();
    else await ui.openModal();
  } catch (err) {
    deps.toast(err.message || "Could not open the wallet connection.", "warning");
  }
  renderWallet();
}

export async function initShop(options = {}) {
  deps = { ...deps, ...options };
  const card = $("#shop-card");
  if (!card) return;
  try {
    config = await api.tonConfig();
  } catch {
    // Preview mode or an older backend: keep the card but make it inert.
    setStatus("Soon", "idle");
    const intro = $("[data-shop-intro]");
    if (intro) intro.textContent = "The TON shop is coming soon.";
    return;
  }
  renderProducts();
  if (!config.enabled) {
    setStatus("Coming soon", "idle");
    const intro = $("[data-shop-intro]");
    if (intro) intro.textContent = "The TON shop is coming soon. Boosts will be paid in TON.";
    return;
  }
  setStatus(config.network === "testnet" ? "Testnet" : "Open", "active");
  const wallet = $("[data-shop-wallet]");
  if (wallet) wallet.hidden = false;
  $("[data-shop-connect]")?.addEventListener("click", onConnectClick);
  renderWallet();
  if (deps.isLive()) {
    await refreshOrders();
    // Restore a previously connected wallet in the background (does not open a modal).
    ensureTonUi().then(renderWallet).catch(() => {});
  }
}

export default initShop;
