/**
 * KRYVEX Phase 1 — interactive controller for every screen, animation,
 * modal, and honest state transition. Preview ledger only; no fake server data.
 */
import {
  CONFIG,
  DAILY_TASKS,
  MISSING_SOCIAL_LINK_MESSAGE,
  SOCIAL_ACCOUNTS,
  SOCIAL_CLAIM_BLOCKED_MESSAGE,
  SOCIAL_OPEN_MESSAGE,
  SOCIAL_STATUS,
  SOCIAL_STATUS_LABELS,
} from "./config.js";
import { getInitDataForAuthHeader, haptic, initTelegram } from "./telegram.js";
import { api, connectLiveBackend, isBackendConnected } from "./api.js";
import { getEarningSnapshot, store } from "./state.js";
import { formatCountdown, projectEnergy } from "./energy.js";
import { initBoss } from "./boss.js";
import { initShop } from "./shop.js";
import { createTapEngine } from "./tapEngine.js";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const telegramSession = initTelegram();
let lastTapAt = 0;
let earningTimer = null;
let energyTimer = null;
let liveSession = null;
/**
 * Live tap engine: one request per tap, sent immediately (parallel, never
 * batched), reconciled with the server's authoritative balance and energy.
 */
let tapEngine = null;
let energyResyncAt = 0;
let lastTapToastAt = 0;

function formatInt(n) {
  return Number(n).toLocaleString("en-US");
}

function formatSecondsLabel(ms) {
  const seconds = Math.max(0, Number(ms) || 0) / 1000;
  if (seconds === 0) return "0s";
  if (Number.isInteger(seconds)) return `${seconds}s`;
  return `${seconds.toFixed(1).replace(/0+$/, "").replace(/\.$/, "")}s`;
}

function earningViewModel(snapshot, now = new Date()) {
  const earning = snapshot && snapshot.earning ? snapshot.earning : { status: "idle" };
  const startedAt = earning.startedAt || earning.started_at || null;
  if (!startedAt || earning.status === "idle") {
    return getEarningSnapshot({ earning: { status: "idle", startedAt: null } }, now);
  }
  // Local preview ledger uses camelCase and is computed from CONFIG.
  if (earning.startedAt && earning.elapsed_seconds == null && earning.accumulated_points == null) {
    return getEarningSnapshot({ earning: { status: "active", startedAt: earning.startedAt } }, now);
  }
  const rate = earning.hourly_rate ?? CONFIG.HOURLY_EARN_RATE;
  const maxHours = earning.max_hours ?? CONFIG.MAX_EARN_HOURS;
  const started = new Date(startedAt).getTime();
  if (Number.isNaN(started)) {
    return getEarningSnapshot({ earning: { status: "idle", startedAt: null } }, now);
  }
  const maxMs = maxHours * 3600000;
  const elapsedMs = Math.max(0, now.getTime() - started);
  const cappedMs = Math.min(elapsedMs, maxMs);
  return {
    status: "active",
    startedAt,
    elapsedMs: cappedMs,
    rawElapsedMs: elapsedMs,
    capped: elapsedMs >= maxMs,
    collectable: Math.floor((cappedMs / 3600000) * rate),
    maxPoints: rate * maxHours,
  };
}

function energyRuleCopy() {
  const points = CONFIG.TAP_REWARD;
  const perTap = CONFIG.ENERGY_PER_TAP;
  return `each valid tap earns ${formatInt(points)} ${points === 1 ? "point" : "points"} and uses ${formatInt(perTap)} energy (max ${formatInt(CONFIG.MAX_ENERGY)}, +1 energy every ${CONFIG.ENERGY_REGEN_SECONDS}s)`;
}

function renderTapPaceCopy() {
  const rule = $("[data-testid='tap-pace-rule']");
  if (!rule) return;
  const daily = CONFIG.DAILY_TAP_LIMIT == null
    ? "Unlimited daily taps"
    : `Up to ${formatInt(CONFIG.DAILY_TAP_LIMIT)} taps per day`;
  const cooldown = CONFIG.TAP_COOLDOWN_MS > 0
    ? ` A ${formatSecondsLabel(CONFIG.TAP_COOLDOWN_MS)} cooldown applies between taps.`
    : "";
  rule.textContent = `${daily} — ${energyRuleCopy()}.${cooldown}`;
}

function formatDateTime(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatDuration(ms) {
  const capped = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(capped / 3600);
  const m = Math.floor((capped % 3600) / 60);
  const s = capped % 60;
  return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function toast(message, kind = "info") {
  const host = $("#toasts");
  if (!host) return;
  const el = document.createElement("div");
  el.className = `toast toast-${kind}`;
  el.setAttribute("role", "status");
  el.textContent = message;
  host.appendChild(el);
  window.setTimeout(() => {
    el.remove();
  }, 3400);
}

function showView(name) {
  $$(".view").forEach((view) => {
    const on = view.dataset.view === name;
    view.hidden = !on;
    view.classList.toggle("is-active", on);
  });
  $$(".nav-btn").forEach((btn) => {
    const on = btn.dataset.nav === name;
    btn.classList.toggle("is-active", on);
    btn.setAttribute("aria-selected", on ? "true" : "false");
  });
  document.body.dataset.view = name;
  const main = $("#app-main");
  if (main) main.scrollTop = 0;
  document.dispatchEvent(new CustomEvent("kryvex:view", { detail: name }));
}

function setPill(el, status, label) {
  if (!el) return;
  el.className = `status-pill status-${status}`;
  el.textContent = label;
}

function spawnPlusOne(event, amount = 1) {
  const layer = $("#plus-layer");
  const stage = layer && layer.parentElement;
  if (!layer || !stage) return;
  const rect = stage.getBoundingClientRect();
  const x = event && typeof event.clientX === "number"
    ? event.clientX - rect.left
    : rect.width / 2;
  const y = event && typeof event.clientY === "number"
    ? event.clientY - rect.top
    : rect.height * 0.3;
  const particle = document.createElement("span");
  particle.className = "plus-float";
  particle.textContent = `+${Number.isInteger(amount) && amount > 0 ? amount : 1}`;
  const jitter = (Math.random() - 0.5) * 36;
  particle.style.left = `${Math.min(rect.width - 12, Math.max(12, x + jitter))}px`;
  particle.style.top = `${Math.max(8, y - 8)}px`;
  layer.appendChild(particle);
  window.setTimeout(() => particle.remove(), 820);
}

function pulseMascot() {
  const btn = $("#mascot-tap");
  if (!btn) return;
  btn.classList.remove("is-tapped");
  void btn.offsetWidth;
  btn.classList.add("is-tapped");
  window.setTimeout(() => btn.classList.remove("is-tapped"), 340);
}

function renderEarning(snapshot) {
  const earning = earningViewModel(snapshot);
  const homeStatus = $("[data-testid='home-earning-status']");
  const homeCopy = $("[data-testid='home-earning-copy']");
  const earnStatus = $("[data-testid='earning-status']");
  const elapsed = $("[data-testid='earning-elapsed']");
  const points = $("[data-testid='earning-points']");
  const fill = $("#earning-progress-fill");
  const bar = $("[data-testid='earning-progress']");
  const startBtn = $("#start-session-btn");
  const collectBtn = $("#collect-session-btn");
  const maxMs = CONFIG.MAX_EARN_HOURS * 3600000;
  const pct = earning.status === "active" ? Math.min(100, (earning.elapsedMs / maxMs) * 100) : 0;

  if (earning.status === "active") {
    const label = earning.capped ? "Session complete" : "Active";
    const klass = earning.capped ? "complete" : "active";
    setPill(homeStatus, klass, label);
    setPill(earnStatus, klass, label);
    if (homeCopy) {
      homeCopy.textContent = earning.capped
        ? `Session complete — ${formatInt(earning.collectable)} pts ready to collect on the Earn tab.`
        : `Session active — ${formatInt(earning.collectable)} pts accumulated so far.`;
    }
    if (startBtn) startBtn.disabled = true;
    if (collectBtn) collectBtn.disabled = false;
  } else {
    setPill(homeStatus, "idle", "Idle");
    setPill(earnStatus, "idle", "Idle");
    if (homeCopy) {
      homeCopy.textContent = `${formatInt(CONFIG.HOURLY_EARN_RATE)} points per hour, up to ${CONFIG.MAX_EARN_HOURS} hours. Start a session on the Earn tab.`;
    }
    if (startBtn) startBtn.disabled = false;
    if (collectBtn) collectBtn.disabled = true;
  }

  if (elapsed) elapsed.textContent = formatDuration(earning.elapsedMs);
  if (points) points.textContent = `${formatInt(earning.collectable)} pts`;
  if (fill) fill.style.width = `${pct}%`;
  if (bar) bar.setAttribute("aria-valuenow", String(Math.round(pct)));

  void snapshot;
}

function renderDailyTasks(snapshot) {
  for (const task of DAILY_TASKS) {
    const btn = document.querySelector(`[data-task-claim="${task.id}"]`);
    if (!btn) continue;
    if (snapshot.claimedTasksToday[task.id]) {
      btn.disabled = true;
      btn.textContent = "Claimed today";
    } else {
      btn.disabled = false;
      btn.textContent = "Claim";
    }
  }
}

function renderProfile(snapshot) {
  const inTelegram = telegramSession.inTelegram && telegramSession.displayUser;
  // In live mode prefer the server-verified profile (from signed initData);
  // initDataUnsafe can be empty on some Android Telegram clients.
  const verified = liveSession?.profile || null;
  const username = $("[data-testid='profile-username']");
  const idEl = $("[data-testid='profile-id']");
  if (username) {
    if (verified) {
      username.textContent = verified.username
        ? `@${verified.username}`
        : verified.first_name || "Telegram user";
    } else {
      username.textContent = inTelegram
        ? (telegramSession.displayUser.username
          ? `@${telegramSession.displayUser.username}`
          : telegramSession.displayUser.firstName || "Telegram user")
        : "Local Preview";
    }
  }
  const proRow = $("[data-pro-row]");
  const proEl = $("[data-testid='profile-pro']");
  if (proRow && proEl) {
    const isPro = Boolean(verified && verified.is_pro);
    proRow.hidden = !isPro;
    if (isPro) {
      const until = verified.pro_until ? new Date(verified.pro_until) : null;
      proEl.textContent = until && !Number.isNaN(until.getTime())
        ? `PRO · until ${until.toLocaleDateString()}`
        : "PRO";
    }
  }
  if (idEl) {
    if (verified && verified.telegram_id) {
      idEl.textContent = String(verified.telegram_id);
    } else {
      idEl.textContent = inTelegram && telegramSession.displayUser.id
        ? String(telegramSession.displayUser.id)
        : "Local Preview";
    }
  }

  const setText = (testId, value) => {
    const el = document.querySelector(`[data-testid='${testId}']`);
    if (el) el.textContent = value;
  };
  setText("profile-balance", formatInt(snapshot.balance));
  setText("profile-earned", formatInt(snapshot.totalEarned));
  setText("profile-taps", formatInt(snapshot.totalTaps));

  const checkinList = $("[data-testid='checkin-history']");
  const checkinEmpty = $("[data-testid='checkin-history-empty']");
  if (checkinList && checkinEmpty) {
    checkinList.innerHTML = "";
    if (!snapshot.checkinHistory.length) {
      checkinEmpty.hidden = false;
    } else {
      checkinEmpty.hidden = true;
      for (const item of [...snapshot.checkinHistory].reverse()) {
        const li = document.createElement("li");
        li.textContent = `${item.date} — +${formatInt(item.amount)} pts`;
        checkinList.appendChild(li);
      }
    }
  }

  const taskList = $("[data-testid='task-history']");
  const taskEmpty = $("[data-testid='task-history-empty']");
  if (taskList && taskEmpty) {
    taskList.innerHTML = "";
    if (!snapshot.taskHistory.length) {
      taskEmpty.hidden = false;
    } else {
      taskEmpty.hidden = true;
      for (const item of [...snapshot.taskHistory].reverse()) {
        const li = document.createElement("li");
        li.textContent = `${item.date} — ${item.title || item.taskId} (+${formatInt(item.amount)} pts)`;
        taskList.appendChild(li);
      }
    }
  }

  const txList = $("[data-testid='tx-list']");
  const txEmpty = $("[data-testid='tx-empty']");
  if (txList && txEmpty) {
    txList.innerHTML = "";
    if (!snapshot.transactions.length) {
      txEmpty.hidden = false;
    } else {
      txEmpty.hidden = true;
      for (const tx of [...snapshot.transactions].reverse()) {
        const li = document.createElement("li");
        li.className = "tx-item";
        li.dataset.txid = tx.id;
        li.innerHTML = `
          <div class="tx-top">
            <span>${escapeHtml(tx.type.replaceAll("_", " "))}</span>
            <span class="tx-amount">${tx.amount < 0 ? "−" : "+"}${formatInt(Math.abs(tx.amount))}</span>
          </div>
          <div class="tx-meta">${escapeHtml(tx.description)}</div>
          <div class="tx-meta">${escapeHtml(formatDateTime(tx.createdAt))}</div>
          <span class="status-pill status-not-started tx-status">${escapeHtml(tx.status)}</span>
        `;
        txList.appendChild(li);
      }
    }
  }
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function tapPaceLabel(snapshot) {
  if (snapshot.remainingTaps === null || snapshot.remainingTaps === undefined) {
    return CONFIG.TAP_COOLDOWN_MS > 0
      ? `Unlimited · ${formatSecondsLabel(CONFIG.TAP_COOLDOWN_MS)} cooldown`
      : "Unlimited · Energy-based";
  }
  return `${formatInt(snapshot.remainingTaps)} / ${formatInt(CONFIG.DAILY_TAP_LIMIT)}`;
}

function renderCooldown() {
  const el = $("[data-testid='tap-cooldown']");
  if (!el) return;
  const regenCopy = `+1 energy / ${CONFIG.ENERGY_REGEN_SECONDS}s`;
  const dailyCopy = CONFIG.DAILY_TAP_LIMIT == null ? "Unlimited daily" : `${formatInt(CONFIG.DAILY_TAP_LIMIT)} taps / day`;
  if (CONFIG.TAP_COOLDOWN_MS <= 0) {
    el.textContent = `${regenCopy} · ${dailyCopy}`;
    return;
  }
  const remaining = Math.max(0, (lastTapAt + CONFIG.TAP_COOLDOWN_MS) - Date.now());
  if (remaining > 0) {
    el.textContent = `Wait ${(remaining / 1000).toFixed(1)}s · ${regenCopy}`;
  } else {
    el.textContent = `Ready · ${formatSecondsLabel(CONFIG.TAP_COOLDOWN_MS)} cooldown · ${regenCopy}`;
  }
}

/** Current energy for display: server/preview state projected to now. */
function currentEnergyView(snapshot) {
  const base = snapshot && snapshot.energy ? snapshot.energy : null;
  if (!base) return null;
  const projected = projectEnergy(base, Date.now() - (base.observedAt || Date.now()));
  return {
    ...projected,
    perTap: base.perTap || 1,
    tappingEnabled: base.tappingEnabled !== false,
  };
}

function renderEnergy(snapshot) {
  const view = currentEnergyView(snapshot);
  if (!view) return null;
  // Energy shown is always the backend (or preview ledger) value, never an optimistic guess.
  const shown = Math.max(0, view.current);
  const value = $("[data-testid='energy-value']");
  if (value) value.textContent = `${formatInt(shown)} / ${formatInt(view.max)}`;
  const bar = $("#energy-progress");
  const fill = $("#energy-progress-fill");
  const pct = view.max > 0 ? Math.min(100, Math.max(0, (shown / view.max) * 100)) : 0;
  if (fill) fill.style.width = `${pct}%`;
  if (bar) {
    bar.setAttribute("aria-valuemax", String(view.max));
    bar.setAttribute("aria-valuenow", String(shown));
  }
  const depleted = shown < view.perTap;
  const card = $("[data-testid='energy-card']");
  if (card) {
    card.classList.toggle("is-low", depleted || pct <= 10);
    card.classList.toggle("is-depleted", depleted);
  }
  const regen = $("[data-testid='energy-regen']");
  if (regen) {
    const rate = `+1 energy / ${view.regenSeconds}s`;
    if (!view.tappingEnabled) {
      regen.textContent = `${rate} · Tapping is paused by the admin`;
    } else if (view.current >= view.max) {
      regen.textContent = `${rate} · Full`;
    } else {
      regen.textContent = `${rate} · Next +1 in ${formatCountdown(view.secondsToNext)} · Full in ${formatCountdown(view.secondsToFull)}`;
    }
  }
  const depletedEl = $("[data-testid='energy-depleted']");
  if (depletedEl) {
    if (!view.tappingEnabled) {
      depletedEl.hidden = false;
      depletedEl.textContent = "Tapping is temporarily disabled by the admin.";
    } else if (depleted) {
      depletedEl.hidden = false;
      const needed = Math.max(0, view.perTap - view.current);
      const wait = needed <= 1
        ? view.secondsToNext
        : view.secondsToNext + (needed - 1) * view.regenSeconds;
      depletedEl.textContent = `Energy depleted — next energy in ${formatCountdown(wait)}`;
    } else {
      depletedEl.hidden = true;
    }
  }
  const caption = $("[data-testid='tap-caption']");
  if (caption) {
    caption.textContent = !view.tappingEnabled ? "TAPPING PAUSED" : depleted ? "RECHARGING…" : "TAP TO EARN";
  }
  return { ...view, shown, depleted };
}

function render(snapshot) {
  const remainingLabel = tapPaceLabel(snapshot);
  $$("[data-testid='balance']").forEach((el) => {
    el.textContent = formatInt(snapshot.balance);
    el.dataset.pending = String(snapshot.pendingTaps || 0);
  });
  const remaining = $("[data-testid='remaining-taps']");
  const earnRemaining = $("[data-testid='earn-remaining-taps']");
  if (remaining) remaining.textContent = remainingLabel;
  if (earnRemaining) earnRemaining.textContent = remainingLabel;

  const fill = $("#taps-progress-fill");
  const bar = $("#taps-progress");
  const limited = snapshot.remainingTaps !== null && snapshot.remainingTaps !== undefined && CONFIG.DAILY_TAP_LIMIT;
  const pct = limited ? (snapshot.remainingTaps / CONFIG.DAILY_TAP_LIMIT) * 100 : 100;
  if (fill) fill.style.width = `${pct}%`;
  if (bar) bar.setAttribute("aria-valuenow", String(limited ? snapshot.remainingTaps : 100));
  renderCooldown();
  applyMascotLock(snapshot);

  const streak = $("[data-testid='checkin-streak']");
  if (streak) {
    const n = snapshot.checkinStreak;
    streak.textContent = `${n} ${n === 1 ? "day" : "days"}`;
  }
  const checkinBtn = $("#checkin-btn");
  if (checkinBtn) {
    if (snapshot.checkinClaimedToday) {
      checkinBtn.disabled = true;
      checkinBtn.textContent = "Come back tomorrow";
    } else {
      checkinBtn.disabled = false;
      const reward = liveSession?.checkin?.next_reward || liveSession?.checkin?.daily_reward || CONFIG.DAILY_CHECKIN_REWARD;
      checkinBtn.textContent = `Claim ${formatInt(reward)} pts`;
    }
  }

  const rankPoints = $("[data-testid='user-rank-points']");
  if (rankPoints && snapshot.mode !== "live") rankPoints.textContent = `${formatInt(snapshot.balance)} pts`;

  renderTapPaceCopy();
  renderEarning(snapshot);
  renderDailyTasks(snapshot);
  renderProfile(snapshot);
}

function applyMascotLock(snapshot) {
  const energy = renderEnergy(snapshot);
  const mascot = $("#mascot-tap");
  if (!mascot) return energy;
  const limited = snapshot.remainingTaps !== null && snapshot.remainingTaps !== undefined && CONFIG.DAILY_TAP_LIMIT;
  const dailyLocked = Boolean(limited && snapshot.remainingTaps <= 0);
  const depleted = Boolean(energy && energy.depleted);
  const disabled = Boolean(energy && !energy.tappingEnabled);
  const locked = dailyLocked || depleted || disabled;
  mascot.classList.toggle("is-locked", locked);
  mascot.classList.toggle("is-depleted", depleted);
  mascot.disabled = locked;
  mascot.setAttribute("aria-disabled", locked ? "true" : "false");
  return energy;
}

function currentSnapshot() {
  return liveSession ? liveSnapshot() : store.getSnapshot();
}

/** Re-render energy + mascot lock; re-sync with the backend when a depleted user can tap again. */
function tickEnergy() {
  const snapshot = currentSnapshot();
  const mascot = $("#mascot-tap");
  const wasLocked = Boolean(mascot && mascot.disabled);
  const energy = applyMascotLock(snapshot);
  if (liveSession && wasLocked && energy && !energy.depleted && energy.tappingEnabled && tapEngine && tapEngine.isIdle()) {
    resyncTapStatus();
  }
}

function startEnergyClock() {
  if (energyTimer) window.clearInterval(energyTimer);
  energyTimer = window.setInterval(tickEnergy, 250);
}

function handleTap(event) {
  const now = Date.now();
  if (CONFIG.TAP_MIN_INTERVAL_MS > 0 && now - lastTapAt < CONFIG.TAP_MIN_INTERVAL_MS) return;

  if (liveSession) {
    handleLiveTap(event);
    return;
  }
  if (CONFIG.TAP_COOLDOWN_MS > 0 && now - lastTapAt < CONFIG.TAP_COOLDOWN_MS) return;
  const result = store.recordTap();
  if (!result.ok) {
    haptic("warning");
    if (result.reason === "energy") {
      toast("Energy depleted. Wait for it to recharge.", "warning");
      applyMascotLock(store.getSnapshot());
    } else {
      toast("Daily tap limit reached. Come back tomorrow.", "warning");
    }
    return;
  }
  lastTapAt = now;
  haptic("impact");
  pulseMascot();
  spawnPlusOne(event);
}

function handleCheckin() {
  if (liveSession) {
    let claimed = null;
    api.checkin().then((result) => { claimed = result; return refreshLive(); }).then(() => {
      haptic("success");
      const pts = claimed?.points_awarded ? ` +${formatInt(claimed.points_awarded)} pts` : "";
      const day = claimed?.current_streak ? ` (day ${claimed.current_streak} streak)` : "";
      const shield = claimed?.streak_protected ? " Your Streak Shield saved your streak!" : "";
      toast(`Daily check-in claimed.${pts}${day}${shield}`, "success");
    }).catch((err) => {
      haptic("warning");
      toast(err.message || "Check-in is not available.", "warning");
    });
    return;
  }
  const result = store.recordCheckin();
  if (!result.ok) {
    haptic("warning");
    toast("Daily check-in already claimed today.", "warning");
    return;
  }
  haptic("success");
  toast("Daily check-in claimed — +500 preview points.", "success");
}

function handleDailyTask(taskId) {
  if (liveSession) {
    const task = (liveSession.tasks || []).find((item) => item.slug === taskId || item.slug === taskId.replaceAll("_", "-"));
    if (!task) {
      toast("This task is not available yet.", "warning");
      return;
    }
    api.claimTask(task.id).then(() => refreshLive()).then(() => {
      haptic("success");
      toast(`${task.title} claimed.`, "success");
    }).catch((err) => {
      haptic("warning");
      toast(err.message || "This task cannot be claimed right now.", "warning");
    });
    return;
  }
  const result = store.recordDailyTask(taskId);
  if (!result.ok) {
    haptic("warning");
    if (result.reason === "duplicate") {
      toast("This daily task was already claimed today.", "warning");
    } else if (result.reason === "need_tap") {
      toast("Play the Game requires at least one valid tap today.", "warning");
    } else if (result.reason === "need_missions") {
      toast("Claim Daily Login and Play the Game first.", "warning");
    } else {
      toast("This task cannot be claimed right now.", "warning");
    }
    return;
  }
  haptic("success");
  const task = DAILY_TASKS.find((item) => item.id === taskId);
  toast(`${task.title} claimed — +${formatInt(task.reward)} preview points.`, "success");
}

function handleSocialAction(platform) {
  const account = SOCIAL_ACCOUNTS[platform];
  const url = account && account.url;
  if (!url) {
    haptic("warning");
    toast(MISSING_SOCIAL_LINK_MESSAGE, "warning");
    return;
  }
  try {
    window.open(url, "_blank", "noopener,noreferrer");
  } catch {
    /* preview / blocked popups */
  }
  haptic("impact");
  toast(SOCIAL_OPEN_MESSAGE, "info");
}

const SOCIAL_PILL = {
  not_started: ["not-started", SOCIAL_STATUS_LABELS.not_started],
  pending_verification: ["pending", SOCIAL_STATUS_LABELS.pending],
  pending: ["pending", SOCIAL_STATUS_LABELS.pending],
  verified: ["verified", SOCIAL_STATUS_LABELS.verified],
  rejected: ["rejected", SOCIAL_STATUS_LABELS.rejected],
  unavailable_for_auto_verification: ["not-started", SOCIAL_STATUS_LABELS.unavailable],
};

/** Live social cards: status pills and claim buttons come from the server. */
function renderSocialTasks() {
  for (const item of liveSession?.social || []) {
    const pill = $(`[data-testid='social-${item.platform}-status']`);
    const claim = $(`[data-social-claim='${item.platform}']`);
    if (item.claimed) {
      setPill(pill, "claimed", "Claimed");
    } else {
      const [klass, label] = SOCIAL_PILL[item.status] || ["rejected", String(item.status).replaceAll("_", " ")];
      setPill(pill, klass, label);
    }
    if (claim) {
      claim.disabled = Boolean(item.claimed);
      claim.textContent = item.claimed ? "Claimed" : "Claim";
    }
  }
}

async function handleSocialClaim(platform) {
  if (!liveSession) {
    haptic("warning");
    toast(SOCIAL_CLAIM_BLOCKED_MESSAGE, "warning");
    store.assertSocialUnverified();
    return;
  }
  const item = (liveSession.social || []).find((entry) => entry.platform === platform);
  if (!item) {
    toast("This social task is not available yet.", "warning");
    return;
  }
  if (item.claimed) {
    toast("This social task reward was already claimed.", "info");
    return;
  }
  try {
    let status = item.status;
    let reason = item.rejection_reason;
    if (status !== "verified") {
      // Telegram: the server checks channel membership via the bot.
      // YouTube / X / TikTok: recorded for official review, never self-verified.
      const submitted = await api.submitSocialTask(platform, {});
      status = submitted.status;
      reason = submitted.rejection_reason;
    }
    if (status === "verified") {
      const claimed = await api.claimSocialTask(platform);
      await refreshLive();
      haptic("success");
      toast(`Social task verified — +${formatInt(claimed.points_awarded ?? item.reward_points)} points.`, "success");
      return;
    }
    await refreshLive();
    haptic("warning");
    if (platform === "telegram") {
      toast(reason || "Join the official KRYVEX channel first, then tap Claim again.", "warning");
    } else {
      toast("Submitted. Rewards are added only after official verification — no points were added yet.", "info");
    }
  } catch (err) {
    haptic("warning");
    toast(err.message || "This social task cannot be claimed right now.", "warning");
  }
}

async function handleStartSession() {
  if (liveSession) {
    const startBtn = $("#start-session-btn");
    if (startBtn) startBtn.disabled = true;
    try {
      const started = await api.startEarning();
      liveSession.earning = started;
      render(liveSnapshot());
      await refreshLive();
      haptic("success");
      toast("8-hour earning session started.", "success");
    } catch (err) {
      if (err.status === 409) {
        try {
          await refreshLive();
        } catch {
          /* still show a clear status if refresh fails */
        }
        haptic("success");
        toast("Your earning session is already active.", "success");
        return;
      }
      if (startBtn) startBtn.disabled = false;
      haptic("warning");
      toast(err.message || "Could not start the session.", "warning");
    }
    return;
  }
  const result = store.startEarningSession();
  if (!result.ok) {
    toast("An earning session is already active.", "warning");
    return;
  }
  haptic("success");
  toast("8-hour earning session started (preview clock).", "success");
  renderEarning(store.getSnapshot());
}

async function handleCollectSession() {
  if (liveSession) {
    const collectBtn = $("#collect-session-btn");
    if (collectBtn) collectBtn.disabled = true;
    try {
      const result = await api.collectEarning();
      await refreshLive();
      haptic("success");
      toast(`Collected ${formatInt(result.points_collected)} points from hourly earning.`, "success");
    } catch (err) {
      if (collectBtn) collectBtn.disabled = false;
      haptic("warning");
      toast(err.message || "Nothing to collect yet.", "warning");
    }
    return;
  }
  const result = store.collectEarningSession();
  if (!result.ok) {
    toast("No active earning session to collect.", "warning");
    return;
  }
  if (result.amount > 0) {
    haptic("success");
    toast(`Collected ${formatInt(result.amount)} preview points from hourly earning.`, "success");
  } else {
    haptic("warning");
    toast("Session ended. No points had accumulated yet.", "info");
  }
}

function openDrawer(tab = "profile") {
  const backdrop = $("#drawer-backdrop");
  if (!backdrop) return;
  backdrop.hidden = false;
  document.body.classList.add("drawer-open");
  selectDrawerTab(tab);
  $("#drawer-close")?.focus();
}

function closeDrawer() {
  const backdrop = $("#drawer-backdrop");
  if (!backdrop) return;
  backdrop.hidden = true;
  document.body.classList.remove("drawer-open");
}

function selectDrawerTab(tab) {
  $$("[data-drawer-tab]").forEach((btn) => {
    btn.classList.toggle("is-active", btn.dataset.drawerTab === tab);
  });
  const profile = $("#drawer-panel-profile");
  const history = $("#drawer-panel-history");
  if (profile) profile.hidden = tab !== "profile";
  if (history) history.hidden = tab !== "history";
}

function selectLeaderboardPeriod(period) {
  $$("[data-period]").forEach((btn) => {
    const on = btn.dataset.period === period;
    btn.classList.toggle("is-active", on);
    btn.setAttribute("aria-selected", on ? "true" : "false");
  });
  const label = $("[data-testid='lb-period-label']");
  const names = { daily: "Daily", weekly: "Weekly", "all-time": "All-Time" };
  if (label) label.textContent = names[period] || "Daily";
  if (liveSession) {
    const requested = period;
    api.getLeaderboard(apiPeriod(period)).then((board) => {
      if (!liveSession) return;
      const active = document.querySelector("[data-period].is-active")?.dataset.period;
      if (active !== requested) return; // a newer tab was selected meanwhile
      liveSession.leaderboard = board;
      renderLiveExtras();
    }).catch((err) => {
      toast(err.message || "Could not load the leaderboard.", "warning");
    });
  }
}

/** UI tab ids use "all-time"; the API expects "all_time". */
function apiPeriod(period) {
  return period === "all-time" ? "all_time" : (period || "daily");
}

function playerLabel(entry) {
  if (entry.username) return `@${entry.username}`;
  if (entry.first_name) return entry.first_name;
  if (entry.display_name) return entry.display_name;
  return `Player #${entry.user_id ?? entry.id ?? "?"}`;
}

function bindEvents() {
  $$("[data-nav]").forEach((el) => {
    el.addEventListener("click", () => showView(el.dataset.nav));
  });

  const mascot = $("#mascot-tap");
  if (mascot) {
    mascot.addEventListener("click", (event) => handleTap(event));
  }

  $("#checkin-btn")?.addEventListener("click", handleCheckin);
  $("[data-testid='achievement-list']")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-achievement-claim]");
    if (button) handleAchievementClaim(button.dataset.achievementClaim, button);
  });
  $("#start-session-btn")?.addEventListener("click", handleStartSession);
  $("#collect-session-btn")?.addEventListener("click", handleCollectSession);

  $$("[data-task-claim]").forEach((btn) => {
    btn.addEventListener("click", () => handleDailyTask(btn.dataset.taskClaim));
  });
  $$("[data-social-action]").forEach((btn) => {
    btn.addEventListener("click", (event) => {
      event.preventDefault();
      handleSocialAction(btn.dataset.socialAction);
    });
  });
  $$("[data-social-claim]").forEach((btn) => {
    btn.addEventListener("click", (event) => {
      event.preventDefault();
      handleSocialClaim(btn.dataset.socialClaim);
    });
  });

  const referralFallback = "Referral link activates once the official Telegram bot username is configured.";
  const shareReferral = async () => {
    const link = liveSession?.referrals?.referral_link;
    const message = liveSession?.referrals?.referral_link_message || referralFallback;
    if (link && navigator.clipboard) {
      try {
        await navigator.clipboard.writeText(link);
        toast("Referral link copied.", "success");
        return;
      } catch {
        /* fall through */
      }
    }
    haptic("warning");
    toast(link || message, "info");
  };
  $("#copy-referral")?.addEventListener("click", shareReferral);
  $("#invite-referral")?.addEventListener("click", shareReferral);

  $$("[data-period]").forEach((btn) => {
    btn.addEventListener("click", () => selectLeaderboardPeriod(btn.dataset.period));
  });

  $("#profile-btn")?.addEventListener("click", () => openDrawer("profile"));
  $("#drawer-close")?.addEventListener("click", closeDrawer);
  $("#drawer-backdrop")?.addEventListener("click", (event) => {
    if (event.target.id === "drawer-backdrop") closeDrawer();
  });
  $$("[data-drawer-tab]").forEach((btn) => {
    btn.addEventListener("click", () => selectDrawerTab(btn.dataset.drawerTab));
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeDrawer();
  });
  // Reopening / resuming the Mini App: re-read server energy & balance so the
  // display never relies on a paused timer or a changed device clock.
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && tapEngine && tapEngine.isIdle()) resyncTapStatus(true);
  });
}

function startEarningClock() {
  if (earningTimer) window.clearInterval(earningTimer);
  earningTimer = window.setInterval(() => {
    if (liveSession) renderEarning(liveSnapshot());
    else renderEarning(store.getSnapshot());
  }, 1000);
}

function applyPublicConfig(config) {
  if (!config) return;
  if ("tap_reward" in config) CONFIG.TAP_REWARD = config.tap_reward;
  if ("daily_tap_limit" in config) CONFIG.DAILY_TAP_LIMIT = config.daily_tap_limit;
  if ("tap_cooldown_ms" in config) CONFIG.TAP_COOLDOWN_MS = config.tap_cooldown_ms;
  if ("max_taps_per_minute" in config) CONFIG.MAX_TAPS_PER_MINUTE = config.max_taps_per_minute;
  if ("hourly_earn_rate" in config) CONFIG.HOURLY_EARN_RATE = config.hourly_earn_rate;
  if ("max_earn_hours" in config) CONFIG.MAX_EARN_HOURS = config.max_earn_hours;
  if ("daily_checkin_reward" in config) CONFIG.DAILY_CHECKIN_REWARD = config.daily_checkin_reward;
  if ("referral_reward" in config) CONFIG.REFERRAL_REWARD = config.referral_reward;
  if ("max_energy" in config) CONFIG.MAX_ENERGY = config.max_energy;
  if ("energy_per_tap" in config) CONFIG.ENERGY_PER_TAP = config.energy_per_tap;
  if ("energy_regen_seconds" in config) CONFIG.ENERGY_REGEN_SECONDS = config.energy_regen_seconds;
  if ("tapping_enabled" in config) CONFIG.TAPPING_ENABLED = config.tapping_enabled;
  renderTapPaceCopy();
  renderCooldown();
}

function liveSnapshot() {
  const me = liveSession.me;
  const tap = liveSession.tapStatus || {};
  const checkin = liveSession.checkin || {};
  const limit = tap.daily_tap_limit ?? CONFIG.DAILY_TAP_LIMIT;
  const taps = tapEngine ? tapEngine.view() : null;
  const tapsToday = (tap.taps_today || 0) + (taps ? taps.pending : 0);
  return {
    mode: "live",
    balance: taps && taps.ready ? taps.points : me.balance.current_points,
    confirmedBalance: taps && taps.ready ? taps.confirmedPoints : me.balance.current_points,
    pendingTaps: taps ? taps.pending : 0,
    totalEarned: me.balance.total_earned,
    totalTaps: taps && taps.ready ? taps.totalTaps : me.balance.total_taps,
    tapsToday,
    remainingTaps: limit == null ? null : Math.max(0, limit - tapsToday),
    energy: taps ? taps.energy : null,
    checkinClaimedToday: Boolean(checkin.claimed_today),
    checkinStreak: checkin.current_streak || 0,
    // API lists are newest-first; renderers expect chronological order.
    checkinHistory: [...(checkin.history || [])].reverse().map((item) => ({
      date: item.checkin_date,
      amount: item.points_awarded,
      at: item.claimed_at,
    })),
    taskHistory: [...(liveSession.profile?.task_history || [])].reverse().map((item) => ({
      date: item.at,
      amount: item.points_awarded,
      title: item.title,
      taskId: item.title,
    })),
    claimedTasksToday: Object.fromEntries(
      (liveSession.tasks || []).filter((task) => task.claimed_today).map((task) => [task.slug.replaceAll("-", "_"), true]),
    ),
    earning: liveSession.earning || { status: "idle", startedAt: null },
    socialStatuses: Object.fromEntries(
      (liveSession.social || []).map((item) => [item.platform, item.status]),
    ),
    transactions: [...(liveSession.transactions || [])].reverse().map((tx) => ({
      id: String(tx.id),
      type: tx.tx_type,
      amount: tx.amount,
      description: tx.description,
      status: tx.status,
      createdAt: tx.created_at,
    })),
  };
}

async function refreshLive() {
  const [me, tapStatus, earning, checkin, tasks, social, referrals, leaderboard, profile, transactions, achievements] = await Promise.all([
    api.me(),
    api.tapStatus(),
    api.earningStatus(),
    api.checkinStatus(),
    api.getTasks(),
    api.getSocialTasks(),
    api.getReferrals(),
    api.getLeaderboard(apiPeriod(document.querySelector("[data-period].is-active")?.dataset.period || "daily")),
    api.getProfile(),
    api.getTransactions(),
    // Optional: an older backend without /achievements must not break the app.
    api.getAchievements().catch(() => null),
  ]);
  setLiveEnergy(tapStatus && typeof tapStatus.current_energy === "number" ? tapStatus : me && me.energy);
  liveSession = {
    ...liveSession,
    me,
    tapStatus,
    earning,
    checkin,
    tasks: tasks.items || [],
    social: social.items || [],
    referrals,
    leaderboard,
    profile,
    transactions: transactions.items || [],
    achievements,
  };
  render(liveSnapshot());
  renderLiveExtras();
}

function renderCheckinTiers() {
  const checkin = liveSession?.checkin;
  const list = $("[data-testid='checkin-tiers']");
  if (!checkin || !list || !Array.isArray(checkin.streak_tiers) || !checkin.streak_tiers.length) return;
  const nextDay = Number(checkin.next_streak_day || 1);
  // Highlight the position of the next claim inside the repeating 7-day cycle.
  const cyclePos = ((nextDay - 1) % 7) + 1;
  list.innerHTML = checkin.streak_tiers.map((tier) => {
    const classes = [];
    if (tier.streak_day === 7) classes.push("is-bonus");
    if (tier.streak_day === cyclePos) classes.push("is-next");
    if (tier.streak_day < cyclePos) classes.push("is-done");
    return `<li data-day="${tier.streak_day}"${classes.length ? ` class="${classes.join(" ")}"` : ""}><span>D${tier.streak_day}</span><b>${formatInt(tier.reward)}</b></li>`;
  }).join("");
  const chip = $("[data-testid='checkin-reward-chip']");
  if (chip) chip.textContent = `${formatInt(checkin.next_reward || checkin.daily_reward || 0)} pts`;
}

function renderAchievements() {
  const data = liveSession?.achievements;
  const list = $("[data-testid='achievement-list']");
  const empty = $("[data-testid='achievements-empty']");
  const count = $("[data-testid='achievements-count']");
  if (!list) return;
  if (!data || !Array.isArray(data.items)) {
    if (empty) empty.hidden = false;
    return;
  }
  if (empty) empty.hidden = true;
  if (count) count.textContent = `${data.claimed_count} / ${data.total_count}`;
  // Claimable first, then in progress, then already claimed.
  const order = (item) => (item.claimable ? 0 : item.claimed ? 2 : 1);
  const items = [...data.items].sort((a, b) => order(a) - order(b));
  list.innerHTML = items.map((item) => {
    const pct = item.target ? Math.min(100, Math.round((item.progress / item.target) * 100)) : 0;
    const action = item.claimed
      ? `<span class="status-pill status-verified">Claimed</span>`
      : item.claimable
        ? `<button type="button" class="btn btn-primary btn-sm" data-achievement-claim="${escapeHtml(item.code)}" data-testid="achievement-claim-${escapeHtml(item.code)}">Claim +${formatInt(item.reward)}</button>`
        : `<span class="achievement-reward">+${formatInt(item.reward)} pts</span>`;
    return `<li class="achievement${item.claimable ? " is-claimable" : ""}${item.claimed ? " is-claimed" : ""}" data-testid="achievement-${escapeHtml(item.code)}">
      <span class="achievement-icon" aria-hidden="true">${escapeHtml(item.icon || "★")}</span>
      <div class="achievement-body">
        <strong>${escapeHtml(item.title)}</strong>
        <small>${escapeHtml(item.description)}</small>
        <div class="achievement-bar" role="progressbar" aria-valuemin="0" aria-valuemax="${item.target}" aria-valuenow="${item.progress}"><i style="width:${pct}%"></i></div>
        <small class="achievement-progress">${formatInt(item.progress)} / ${formatInt(item.target)}</small>
      </div>
      <div class="achievement-action">${action}</div>
    </li>`;
  }).join("");
}

function renderProfileStats() {
  const profile = liveSession?.profile;
  if (!profile) return;
  const set = (id, text) => {
    const el = $(`[data-testid='${id}']`);
    if (el) el.textContent = text;
  };
  const ref = profile.referral_stats;
  if (ref) {
    set("profile-invited", formatInt(ref.invited));
    set("profile-qualified", formatInt(ref.qualified));
    set("profile-referral-points", `${formatInt(ref.total_rewards)} pts`);
  }
  const stats = profile.stats;
  if (stats) {
    set("profile-rank", `#${formatInt(stats.all_time_rank)}`);
    set("profile-best-streak", `${formatInt(stats.best_streak)} ${stats.best_streak === 1 ? "day" : "days"}`);
    set("profile-achievements", `${stats.achievements_claimed} / ${stats.achievements_total}`);
    set("profile-boss-battles", formatInt(stats.boss_battles));
    set("profile-sessions", formatInt(stats.earning_sessions_collected));
    set("profile-days", formatInt(stats.days_since_joined));
  }
}

let achievementClaimInFlight = false;
function handleAchievementClaim(code, button) {
  if (!liveSession || !code || achievementClaimInFlight) return;
  achievementClaimInFlight = true;
  if (button) button.disabled = true;
  let result = null;
  api.claimAchievement(code).then((res) => { result = res; return refreshLive(); }).then(() => {
    haptic("success");
    toast(`Achievement reward claimed: +${formatInt(result?.points_awarded || 0)} pts`, "success");
  }).catch((err) => {
    haptic("warning");
    toast(err.message || "Achievement reward is not available.", "warning");
    if (button) button.disabled = false;
  }).finally(() => {
    achievementClaimInFlight = false;
  });
}

function renderLiveExtras() {
  if (!liveSession) return;
  const banner = $("[data-testid='phase-banner']");
  if (banner) banner.textContent = "Live · KRYVEX Mini App";
  const chip = $(".phase-chip");
  if (chip) chip.textContent = "Live Mode";
  const referrals = liveSession.referrals;
  if (referrals) {
    const box = $("[data-testid='referral-link']");
    if (box) box.textContent = referrals.referral_link || referrals.referral_link_message;
    const invited = $("[data-testid='invited-count']");
    const qualified = $("[data-testid='qualified-count']");
    if (invited) invited.textContent = String(referrals.invited_count);
    if (qualified) qualified.textContent = String(referrals.qualified_count);
    const criteria = referrals.criteria;
    if (criteria) {
      const reward = $("[data-testid='referral-reward']");
      if (reward) reward.textContent = formatInt(criteria.reward_points);
      const days = $("[data-testid='req-active-days']");
      if (days) days.textContent = `${criteria.min_active_days} distinct active days`;
      const taps = $("[data-testid='req-taps']");
      if (taps) taps.textContent = `${formatInt(criteria.min_taps)}+ valid taps or 1 verified mission`;
    }
    const list = $("[data-testid='friends-list']");
    if (list) {
      list.innerHTML = (referrals.invites || []).map((invite) => `
        <li class="boss-lb-row">
          <span class="boss-lb-name">${escapeHtml(invite.display_name || "Telegram user")}</span>
          <span class="boss-lb-dmg">${escapeHtml(String(invite.status).replaceAll("_", " "))}<small>${formatInt(invite.active_days)} active ${invite.active_days === 1 ? "day" : "days"}</small></span>
        </li>`).join("");
    }
    const empty = $("[data-testid='friends-empty']");
    if (empty) {
      if (referrals.invites && referrals.invites.length) {
        empty.hidden = true;
        empty.textContent = "";
      } else {
        empty.hidden = false;
        empty.textContent = "No referrals yet";
      }
    }
  }
  renderSocialTasks();
  renderCheckinTiers();
  renderAchievements();
  renderProfileStats();
  const board = liveSession.leaderboard;
  const boardList = $("[data-testid='leaderboard-list']");
  if (board && boardList) {
    const myId = liveSession.me?.user?.id;
    boardList.innerHTML = (board.entries || []).map((entry) => {
      const me = myId != null && entry.user_id === myId;
      return `<li class="boss-lb-row${me ? " is-me" : ""}${entry.rank <= 3 ? ` top-${entry.rank}` : ""}">
        <span class="boss-lb-rank">${entry.rank}</span>
        <span class="boss-lb-name">${escapeHtml(playerLabel(entry))}${entry.is_pro ? ' <span class="pro-badge" title="KRYVEX Pro">PRO</span>' : ""}${me ? " <em>(you)</em>" : ""}</span>
        <span class="boss-lb-dmg">${formatInt(entry.points)}<small>pts</small></span>
      </li>`;
    }).join("");
  }
  const emptyBoard = $("[data-testid='leaderboard-empty']");
  if (board && emptyBoard) {
    if (board.entries && board.entries.length) {
      emptyBoard.hidden = true;
    } else {
      emptyBoard.hidden = false;
      emptyBoard.textContent = "No rankings yet";
    }
  }
  if (board && board.current_user_rank) {
    const rank = $("[data-testid='user-rank']");
    if (rank) rank.textContent = board.current_user_rank.rank ? `Rank: ${board.current_user_rank.rank}` : "Rank: --";
    const rankPoints = $("[data-testid='user-rank-points']");
    if (rankPoints) rankPoints.textContent = `${formatInt(board.current_user_rank.points || 0)} pts`;
  }
}

/**
 * Feed an authoritative backend snapshot (tap response, /taps/status, or the
 * energy block of /auth/*) into the tap engine. Points and energy are never
 * computed or awarded locally.
 */
function setLiveEnergy(source) {
  if (!source || typeof source.current_energy !== "number") return;
  if (typeof source.tap_cooldown_ms === "number") CONFIG.TAP_COOLDOWN_MS = source.tap_cooldown_ms;
  if (typeof source.max_energy === "number") CONFIG.MAX_ENERGY = source.max_energy;
  if (typeof source.energy_per_tap === "number") CONFIG.ENERGY_PER_TAP = source.energy_per_tap;
  if (typeof source.energy_regen_seconds === "number") CONFIG.ENERGY_REGEN_SECONDS = source.energy_regen_seconds;
  if (typeof source.tapping_enabled === "boolean") CONFIG.TAPPING_ENABLED = source.tapping_enabled;
  if (typeof source.points_per_tap === "number") CONFIG.TAP_REWARD = source.points_per_tap;
  if (!tapEngine) return;
  if (typeof source.current_points === "number" && typeof source.total_taps === "number") {
    tapEngine.applyServer(source);
  } else if (liveSession?.me?.balance) {
    // /auth/* energy block: pair it with the balance from the same response.
    tapEngine.applyServer({
      ...source,
      current_points: liveSession.me.balance.current_points,
      total_taps: liveSession.me.balance.total_taps,
    });
  }
}

function tapToast(message, kind = "warning") {
  const now = Date.now();
  if (now - lastTapToastAt < 1500) return;
  lastTapToastAt = now;
  toast(message, kind);
}

function renderTapState() {
  if (!liveSession) return;
  render(liveSnapshot());
}

/**
 * Per-tap render: only what a tap changes (balance, energy, taps). Avoids
 * rebuilding history lists on every tap so rapid tapping stays smooth.
 */
function renderTapOnly(snapshot) {
  $$("[data-testid='balance']").forEach((el) => {
    el.textContent = formatInt(snapshot.balance);
    el.dataset.pending = String(snapshot.pendingTaps || 0);
    el.dataset.confirmed = String(snapshot.confirmedBalance ?? "");
  });
  const profileBalance = $("[data-testid='profile-balance']");
  if (profileBalance) profileBalance.textContent = formatInt(snapshot.balance);
  const profileTaps = $("[data-testid='profile-taps']");
  if (profileTaps) profileTaps.textContent = formatInt(snapshot.totalTaps);
  const label = tapPaceLabel(snapshot);
  const remaining = $("[data-testid='remaining-taps']");
  const earnRemaining = $("[data-testid='earn-remaining-taps']");
  if (remaining) remaining.textContent = label;
  if (earnRemaining) earnRemaining.textContent = label;
  renderCooldown();
  applyMascotLock(snapshot);
}

/** Build the live tap engine once the session exists. */
function createLiveTapEngine() {
  tapEngine = createTapEngine({
    send: (payload) => api.tap(payload),
    onChange: () => renderTapOnly(liveSnapshot()),
    onReject: (err, info) => {
      haptic("warning");
      const code = err && err.code;
      if (code === "energy_depleted") {
        tapToast("Energy depleted — that tap was not counted.");
      } else if (code === "tapping_disabled") {
        CONFIG.TAPPING_ENABLED = false;
        tapToast(err.message || "Tapping is temporarily disabled by the admin.");
      } else if (code === "network_error" || !err || !err.status) {
        tapToast("Connection problem — the tap was not counted. Please try again.");
      } else if (err.status === 401) {
        tapToast("Your session expired — close and reopen KRYVEX to keep tapping. The tap was not counted.");
      } else if (err.status >= 500) {
        tapToast("Server error — the tap was not counted. Please try again.");
      } else {
        tapToast(`Tap not counted: ${err.message || "rejected by the server."}`);
      }
      if (info && info.dropped) console.info(`KRYVEX: ${info.dropped} queued tap(s) were not sent.`);
    },
    onResyncNeeded: () => resyncTapStatus(true),
  });
}

/** Pull the authoritative balance/energy (after an unknown outcome or app resume). */
function resyncTapStatus(force = false) {
  if (!liveSession || !tapEngine) return Promise.resolve();
  if (!force && Date.now() < energyResyncAt) return Promise.resolve();
  energyResyncAt = Date.now() + 5000;
  return api.tapStatus().then((status) => {
    if (!liveSession) return;
    liveSession.tapStatus = status;
    setLiveEnergy(status);
    renderTapState();
  }).catch(() => {});
}

function handleLiveTap(event) {
  const result = tapEngine ? tapEngine.tap() : { ok: false, reason: "not_ready" };
  if (!result.ok) {
    if (result.reason === "tapping_disabled") {
      haptic("warning");
      toast("Tapping is temporarily disabled by the admin.", "warning");
    } else if (result.reason === "energy") {
      haptic("warning");
      applyMascotLock(liveSnapshot());
    } else if (result.reason === "backlog") {
      haptic("warning");
      tapToast("Syncing your taps… please wait a moment.", "info");
    }
    return;
  }
  lastTapAt = Date.now();
  haptic("impact");
  pulseMascot();
  spawnPlusOne(event, result.amount);
}

async function boot() {
  store.subscribe((snapshot) => {
    if (!liveSession) render(snapshot);
  });
  bindEvents();

  try {
    const auth = await connectLiveBackend();
    if (auth) {
      const config = await api.publicConfig();
      applyPublicConfig(config);
      liveSession = { me: auth, tapStatus: {}, earning: null, checkin: {}, tasks: [], social: [], referrals: null, leaderboard: null, profile: null, transactions: [] };
      createLiveTapEngine();
      tapEngine.setRules(config || {});
      await refreshLive();
      console.info("KRYVEX live backend connected.");
    } else {
      console.info(CONFIG.PREVIEW_LABEL);
      render(store.getSnapshot());
    }
  } catch (err) {
    console.warn("Live backend unavailable, staying in Local Preview Mode.", err);
    liveSession = null;
    render(store.getSnapshot());
    if (getInitDataForAuthHeader()) {
      toast(err.message || "Live login failed. You can still preview locally.", "warning");
    }
  }

  startEarningClock();
  startEnergyClock();
  initBoss({ toast, haptic, isLive: () => Boolean(liveSession) });
  // The TON shop asks for a refresh after a purchase (energy / earning rate changed).
  document.addEventListener("kryvex:refresh", () => {
    if (liveSession) refreshLive().catch((err) => console.warn("Refresh failed", err));
  });
  initShop({ toast, haptic, isLive: () => Boolean(liveSession) });
  window.KRYVEX = {
    version: liveSession ? "live" : "phase-1-preview",
    isBackendConnected,
    store,
  };
}

boot();
