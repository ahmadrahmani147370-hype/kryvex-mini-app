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

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const telegramSession = initTelegram();
let lastTapAt = 0;
let earningTimer = null;
let energyTimer = null;
let liveSession = null;
/** Last server-reported energy state (live mode). Display interpolation only. */
let liveEnergy = null;
/** Live tap queue: taps are sent to the backend in small batches, one request at a time. */
const tapQueue = { pending: 0, inFlight: false, lastResponseAt: 0, timer: null, points: [] };
const MAX_TAP_BATCH = 10;
const MAX_PENDING_TAPS = 30;
let energyResyncAt = 0;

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
      homeCopy.textContent = "100 points per hour, up to 8 hours. Start a session on the Earn tab.";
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
  const username = $("[data-testid='profile-username']");
  const idEl = $("[data-testid='profile-id']");
  if (username) {
    username.textContent = inTelegram
      ? (telegramSession.displayUser.username
        ? `@${telegramSession.displayUser.username}`
        : telegramSession.displayUser.firstName || "Telegram user")
      : "Local Preview";
  }
  if (idEl) {
    idEl.textContent = inTelegram && telegramSession.displayUser.id
      ? String(telegramSession.displayUser.id)
      : "Local Preview";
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
            <span class="tx-amount">+${formatInt(tx.amount)}</span>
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
      checkinBtn.textContent = "Claim 500 pts";
    }
  }

  const rankPoints = $("[data-testid='user-rank-points']");
  if (rankPoints) rankPoints.textContent = `${formatInt(snapshot.balance)} pts`;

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
  if (liveSession && wasLocked && energy && !energy.depleted && energy.tappingEnabled && Date.now() > energyResyncAt) {
    energyResyncAt = Date.now() + 5000;
    api.tapStatus().then((status) => {
      if (!liveSession) return;
      liveSession.tapStatus = status;
      setLiveEnergy(status);
      applyMascotLock(liveSnapshot());
    }).catch(() => {});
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
    api.checkin().then(() => refreshLive()).then(() => {
      haptic("success");
      toast("Daily check-in claimed.", "success");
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

function handleSocialClaim() {
  haptic("warning");
  toast(SOCIAL_CLAIM_BLOCKED_MESSAGE, "warning");
  store.assertSocialUnverified();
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
      handleSocialClaim();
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
  return {
    mode: "live",
    balance: me.balance.current_points,
    totalEarned: me.balance.total_earned,
    totalTaps: me.balance.total_taps,
    tapsToday: tap.taps_today || 0,
    remainingTaps: limit == null ? null : Math.max(0, limit - (tap.taps_today || 0)),
    energy: liveEnergy,
    checkinClaimedToday: Boolean(checkin.claimed_today),
    checkinStreak: checkin.current_streak || 0,
    checkinHistory: (checkin.history || []).map((item) => ({
      date: item.checkin_date,
      amount: item.points_awarded,
      at: item.claimed_at,
    })),
    taskHistory: (liveSession.profile?.task_history || []).map((item) => ({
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
    transactions: (liveSession.transactions || []).map((tx) => ({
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
  const [me, tapStatus, earning, checkin, tasks, social, referrals, leaderboard, profile, transactions] = await Promise.all([
    api.me(),
    api.tapStatus(),
    api.earningStatus(),
    api.checkinStatus(),
    api.getTasks(),
    api.getSocialTasks(),
    api.getReferrals(),
    api.getLeaderboard(document.querySelector("[data-period].is-active")?.dataset.period || "daily"),
    api.getProfile(),
    api.getTransactions(),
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
  };
  render(liveSnapshot());
  renderLiveExtras();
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
  const board = liveSession.leaderboard;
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
  }
}

/** Store the backend's energy state (never computed or awarded locally). */
function setLiveEnergy(source) {
  if (!source || typeof source.current_energy !== "number") return;
  liveEnergy = {
    current: source.current_energy,
    max: source.max_energy ?? CONFIG.MAX_ENERGY,
    perTap: source.energy_per_tap ?? CONFIG.ENERGY_PER_TAP,
    regenSeconds: source.energy_regen_seconds ?? CONFIG.ENERGY_REGEN_SECONDS,
    secondsToNext: source.seconds_to_next_energy ?? 0,
    tappingEnabled: source.tapping_enabled ?? liveEnergy?.tappingEnabled ?? CONFIG.TAPPING_ENABLED,
    observedAt: Date.now(),
  };
  if (typeof source.tap_cooldown_ms === "number") CONFIG.TAP_COOLDOWN_MS = source.tap_cooldown_ms;
  if (typeof source.max_energy === "number") CONFIG.MAX_ENERGY = source.max_energy;
  if (typeof source.energy_per_tap === "number") CONFIG.ENERGY_PER_TAP = source.energy_per_tap;
  if (typeof source.energy_regen_seconds === "number") CONFIG.ENERGY_REGEN_SECONDS = source.energy_regen_seconds;
  if (typeof source.tapping_enabled === "boolean") CONFIG.TAPPING_ENABLED = source.tapping_enabled;
  if (typeof source.points_per_tap === "number") CONFIG.TAP_REWARD = source.points_per_tap;
}

function newBatchId() {
  const rand = (window.crypto && window.crypto.randomUUID)
    ? window.crypto.randomUUID()
    : `${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
  return `tap_${rand}`;
}

function handleLiveTap(event) {
  const view = currentEnergyView(liveSnapshot());
  if (view && !view.tappingEnabled) {
    haptic("warning");
    toast("Tapping is temporarily disabled by the admin.", "warning");
    return;
  }
  const queued = tapQueue.pending + (tapQueue.inFlight ? tapQueue.inFlightCount || 0 : 0);
  if (view && view.current - queued * view.perTap < view.perTap) {
    haptic("warning");
    applyMascotLock(liveSnapshot());
    return;
  }
  if (tapQueue.pending >= MAX_PENDING_TAPS) return;
  lastTapAt = Date.now();
  tapQueue.pending += 1;
  tapQueue.points.push(
    event && typeof event.clientX === "number" ? { clientX: event.clientX, clientY: event.clientY } : null,
  );
  haptic("impact");
  pulseMascot();
  renderEnergy(liveSnapshot());
  flushTapQueue();
}

function scheduleFlush(delayMs) {
  if (tapQueue.timer) return;
  tapQueue.timer = window.setTimeout(() => {
    tapQueue.timer = null;
    flushTapQueue();
  }, Math.max(0, delayMs));
}

/**
 * Send queued taps one request at a time. Points and energy shown on screen
 * come only from the backend response. When an admin configures a cooldown
 * the batch size is limited so the server never sees taps faster than it.
 */
async function flushTapQueue() {
  if (!liveSession || tapQueue.inFlight || tapQueue.pending <= 0) return;
  let count = Math.min(tapQueue.pending, MAX_TAP_BATCH);
  const cooldown = Math.max(0, Number(CONFIG.TAP_COOLDOWN_MS) || 0);
  if (cooldown > 0 && tapQueue.lastResponseAt) {
    const sinceLast = Date.now() - tapQueue.lastResponseAt;
    const allowed = Math.floor((sinceLast - 15) / cooldown);
    if (allowed < 1) {
      scheduleFlush(cooldown + 15 - sinceLast);
      return;
    }
    count = Math.min(count, allowed);
  }
  tapQueue.pending -= count;
  const points = tapQueue.points.splice(0, count);
  tapQueue.inFlight = true;
  tapQueue.inFlightCount = count;
  try {
    const result = await api.tap({ tap_count: count, client_batch_id: newBatchId() });
    liveSession.tapStatus = { ...(liveSession.tapStatus || {}), ...result };
    liveSession.me.balance.current_points = result.current_points;
    liveSession.me.balance.total_taps = result.total_taps;
    setLiveEnergy(result);
    const accepted = Math.max(0, Number(result.tap_count) || 0);
    const perTapPoints = accepted > 0 ? Math.max(1, Math.round((result.points_awarded || 0) / accepted)) : 0;
    for (let i = 0; i < Math.min(accepted, 12); i += 1) {
      const point = points[i] || points[points.length - 1] || null;
      window.setTimeout(() => spawnPlusOne(point, perTapPoints), i * 45);
    }
    if (accepted < count) {
      tapQueue.pending = 0;
      tapQueue.points = [];
    }
  } catch (err) {
    if (err && err.detail && typeof err.detail === "object") setLiveEnergy(err.detail);
    if (err && err.code === "energy_depleted") {
      tapQueue.pending = 0;
      tapQueue.points = [];
      haptic("warning");
    } else if (err && err.code === "tapping_disabled") {
      tapQueue.pending = 0;
      tapQueue.points = [];
      haptic("warning");
      toast(err.message || "Tapping is temporarily disabled.", "warning");
    } else if (err && err.status === 429 && /cooldown/i.test(err.message || "")) {
      // Admin cooldown: keep the taps queued and retry after the server's wait.
      tapQueue.pending = Math.min(MAX_PENDING_TAPS, tapQueue.pending + count);
      tapQueue.points = points.concat(tapQueue.points).slice(0, MAX_PENDING_TAPS);
      tapQueue.lastResponseAt = Date.now();
      tapQueue.inFlight = false;
      tapQueue.inFlightCount = 0;
      scheduleFlush(Math.max(cooldown || 200, 200));
      return;
    } else {
      tapQueue.pending = 0;
      tapQueue.points = [];
      haptic("warning");
      toast(err.message || "Tap was not accepted.", "warning");
    }
  } finally {
    if (tapQueue.inFlight) {
      tapQueue.inFlight = false;
      tapQueue.inFlightCount = 0;
      tapQueue.lastResponseAt = Date.now();
    }
  }
  render(liveSnapshot());
  if (tapQueue.pending > 0) flushTapQueue();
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
  window.KRYVEX = {
    version: liveSession ? "live" : "phase-1-preview",
    isBackendConnected,
    store,
  };
}

boot();
