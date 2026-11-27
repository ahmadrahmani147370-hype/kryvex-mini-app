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

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const telegramSession = initTelegram();
let lastTapAt = 0;
let earningTimer = null;
let liveSession = null;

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

function renderTapPaceCopy() {
  const cooldown = formatSecondsLabel(CONFIG.TAP_COOLDOWN_MS);
  const seconds = cooldown.endsWith("s") ? cooldown.slice(0, -1) : cooldown;
  const maxPerMin = formatInt(CONFIG.MAX_TAPS_PER_MINUTE);
  const rule = $("[data-testid='tap-pace-rule']");
  if (rule) {
    if (CONFIG.DAILY_TAP_LIMIT == null) {
      rule.textContent = `Unlimited taps at a ${seconds}-second pace (up to ${maxPerMin} valid taps per minute).`;
    } else {
      rule.textContent = `Up to ${formatInt(CONFIG.DAILY_TAP_LIMIT)} taps per day at a ${seconds}-second pace (max ${maxPerMin} taps per minute).`;
    }
  }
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
    return `Unlimited · ${formatSecondsLabel(CONFIG.TAP_COOLDOWN_MS)} Pace`;
  }
  return `${formatInt(snapshot.remainingTaps)} / ${formatInt(CONFIG.DAILY_TAP_LIMIT)}`;
}

function renderCooldown() {
  const el = $("[data-testid='tap-cooldown']");
  if (!el) return;
  const remaining = Math.max(0, (lastTapAt + CONFIG.TAP_COOLDOWN_MS) - Date.now());
  if (remaining > 0) {
    el.textContent = `Wait ${(remaining / 1000).toFixed(1)}s`;
  } else {
    el.textContent = `Ready · ${formatSecondsLabel(CONFIG.TAP_COOLDOWN_MS)} cooldown`;
  }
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

  const mascot = $("#mascot-tap");
  if (mascot) {
    const locked = limited && snapshot.remainingTaps <= 0;
    mascot.classList.toggle("is-locked", locked);
    mascot.disabled = locked;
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

  renderTapPaceCopy();
  renderEarning(snapshot);
  renderDailyTasks(snapshot);
  renderProfile(snapshot);
}

function handleTap(event) {
  const now = Date.now();
  if (now - lastTapAt < CONFIG.TAP_MIN_INTERVAL_MS) return;
  lastTapAt = now;

  if (liveSession) {
    handleLiveTap(event);
    return;
  }
  const result = store.recordTap();
  if (!result.ok) {
    haptic("warning");
    toast("Daily tap limit reached. Come back tomorrow.", "warning");
    return;
  }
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

async function handleLiveTap(event) {
  try {
    const result = await api.tap({
      tap_count: 1,
      client_batch_id: `tap_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`,
    });
    liveSession.tapStatus = result;
    liveSession.me.balance.current_points = result.current_points;
    liveSession.me.balance.total_taps = result.total_taps;
    haptic("impact");
    pulseMascot();
    spawnPlusOne(event);
    render(liveSnapshot());
  } catch (err) {
    haptic("warning");
    toast(err.message || "Tap was not accepted.", "warning");
  }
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
  window.KRYVEX = {
    version: liveSession ? "live" : "phase-1-preview",
    isBackendConnected,
    store,
  };
}

boot();
