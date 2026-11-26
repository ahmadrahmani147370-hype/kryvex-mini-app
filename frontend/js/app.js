/**
 * KRYVEX Phase 1 — interactive controller for every screen, animation,
 * modal, and honest state transition. Preview ledger only; no fake server data.
 */
import {
  CONFIG,
  DAILY_TASKS,
  MISSING_SOCIAL_LINK_MESSAGE,
  SOCIAL_CLAIM_BLOCKED_MESSAGE,
  SOCIAL_STATUS,
  SOCIAL_STATUS_LABELS,
} from "./config.js";
import { haptic, initTelegram } from "./telegram.js";
import { isBackendConnected } from "./api.js";
import { getEarningSnapshot, store } from "./state.js";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const telegramSession = initTelegram();
let lastTapAt = 0;
let earningTimer = null;

function formatInt(n) {
  return Number(n).toLocaleString("en-US");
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
}

function setPill(el, status, label) {
  if (!el) return;
  el.className = `status-pill status-${status}`;
  el.textContent = label;
}

function spawnPlusOne(event) {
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
  particle.textContent = "+1";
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
  const earning = getEarningSnapshot(store.getState());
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

function render(snapshot) {
  const remainingLabel = `${formatInt(snapshot.remainingTaps)} / ${formatInt(CONFIG.DAILY_TAP_LIMIT)}`;
  $$("[data-testid='balance']").forEach((el) => {
    el.textContent = formatInt(snapshot.balance);
  });
  const remaining = $("[data-testid='remaining-taps']");
  const earnRemaining = $("[data-testid='earn-remaining-taps']");
  if (remaining) remaining.textContent = remainingLabel;
  if (earnRemaining) earnRemaining.textContent = remainingLabel;

  const fill = $("#taps-progress-fill");
  const bar = $("#taps-progress");
  const pct = (snapshot.remainingTaps / CONFIG.DAILY_TAP_LIMIT) * 100;
  if (fill) fill.style.width = `${pct}%`;
  if (bar) bar.setAttribute("aria-valuenow", String(snapshot.remainingTaps));

  const mascot = $("#mascot-tap");
  if (mascot) {
    mascot.classList.toggle("is-locked", snapshot.remainingTaps <= 0);
    mascot.disabled = snapshot.remainingTaps <= 0;
  }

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

  renderEarning(snapshot);
  renderDailyTasks(snapshot);
  renderProfile(snapshot);
}

function handleTap(event) {
  const now = Date.now();
  if (now - lastTapAt < CONFIG.TAP_MIN_INTERVAL_MS) return;
  lastTapAt = now;

  const result = store.recordTap();
  if (!result.ok) {
    haptic("warning");
    toast("Daily tap limit reached (1,000). Come back tomorrow.", "warning");
    return;
  }
  haptic("impact");
  pulseMascot();
  spawnPlusOne(event);
}

function handleCheckin() {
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

function handleSocialAction() {
  haptic("warning");
  toast(MISSING_SOCIAL_LINK_MESSAGE, "warning");
}

function handleSocialClaim() {
  haptic("warning");
  toast(SOCIAL_CLAIM_BLOCKED_MESSAGE, "warning");
  store.assertSocialUnverified();
}

function handleStartSession() {
  const result = store.startEarningSession();
  if (!result.ok) {
    toast("An earning session is already active.", "warning");
    return;
  }
  haptic("success");
  toast("8-hour earning session started (preview clock).", "success");
  renderEarning(store.getSnapshot());
}

function handleCollectSession() {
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
      handleSocialAction();
    });
  });
  $$("[data-social-claim]").forEach((btn) => {
    btn.addEventListener("click", (event) => {
      event.preventDefault();
      handleSocialClaim();
    });
  });

  const referralMessage = "Referral link activates once the Telegram bot username is configured in Phase 12.";
  $("#copy-referral")?.addEventListener("click", () => {
    haptic("warning");
    toast(referralMessage, "info");
  });
  $("#invite-referral")?.addEventListener("click", () => {
    haptic("warning");
    toast(referralMessage, "info");
  });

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
    renderEarning(store.getSnapshot());
  }, 1000);
}

function boot() {
  if (isBackendConnected()) {
    console.info("KRYVEX API base is configured.");
  } else {
    console.info(CONFIG.PREVIEW_LABEL);
  }

  store.subscribe(render);
  bindEvents();
  render(store.getSnapshot());
  startEarningClock();

  window.KRYVEX = {
    version: "phase-1-preview",
    isBackendConnected,
    store,
  };
}

boot();
