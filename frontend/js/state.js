/**
 * KRYVEX Phase 1 — client UI state and a local preview ledger.
 *
 * This ledger is PREVIEW-ONLY. It is not server verification, not a wallet,
 * and not official user data. Transactions are append-only and immutable.
 * The points balance is derived from the ledger — it cannot be edited directly.
 */
import {
  CONFIG,
  DAILY_TASKS,
  SOCIAL_ACCOUNTS,
  SOCIAL_STATUS,
  TX_TYPE,
} from "./config.js";
import { regenerateStored } from "./energy.js";

function todayLocal(date = new Date()) {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function yesterdayLocal(date = new Date()) {
  return todayLocal(new Date(date.getFullYear(), date.getMonth(), date.getDate() - 1));
}

function makeId(prefix) {
  return `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
}

function defaultSocialStatuses() {
  const statuses = {};
  for (const key of Object.keys(SOCIAL_ACCOUNTS)) {
    statuses[key] = SOCIAL_STATUS.NOT_STARTED;
  }
  return statuses;
}

function emptyState() {
  return {
    version: 1,
    mode: "local-preview",
    createdAt: new Date().toISOString(),
    earning: {
      status: "idle",
      startedAt: null,
    },
    socialStatuses: defaultSocialStatuses(),
    transactions: [],
    energy: { current: CONFIG.MAX_ENERGY, lastUpdate: Date.now() },
  };
}

function previewEnergy(stored, nowMs = Date.now()) {
  const base = stored && Number.isFinite(stored.current)
    ? stored
    : { current: CONFIG.MAX_ENERGY, lastUpdate: nowMs };
  return regenerateStored(base, nowMs, CONFIG.MAX_ENERGY, CONFIG.ENERGY_REGEN_SECONDS);
}

function freezeTx(tx) {
  return Object.freeze({ ...tx });
}

function loadRaw() {
  try {
    const raw = localStorage.getItem(CONFIG.STORAGE_KEY);
    if (!raw) return emptyState();
    const parsed = JSON.parse(raw);
    if (!parsed || parsed.version !== 1 || !Array.isArray(parsed.transactions)) {
      return emptyState();
    }
    return {
      ...emptyState(),
      ...parsed,
      mode: "local-preview",
      earning: parsed.earning && typeof parsed.earning === "object"
        ? {
            status: parsed.earning.status === "active" && parsed.earning.startedAt ? "active" : "idle",
            startedAt: parsed.earning.startedAt || null,
          }
        : { status: "idle", startedAt: null },
      socialStatuses: { ...defaultSocialStatuses(), ...(parsed.socialStatuses || {}) },
      transactions: parsed.transactions.map((tx) => freezeTx(tx)),
    };
  } catch {
    return emptyState();
  }
}

function persist(state) {
  try {
    localStorage.setItem(
      CONFIG.STORAGE_KEY,
      JSON.stringify({
        version: state.version,
        mode: "local-preview",
        createdAt: state.createdAt,
        earning: state.earning,
        socialStatuses: state.socialStatuses,
        transactions: state.transactions,
      }),
    );
  } catch {
    /* private mode or quota — keep memory-only */
  }
}

function computeStreak(checkinDates) {
  if (!checkinDates.length) return 0;
  const unique = [...new Set(checkinDates)].sort();
  const today = todayLocal();
  const yday = yesterdayLocal();
  let tip = unique[unique.length - 1];
  if (tip !== today && tip !== yday) return 0;
  let streak = 1;
  let cursor = new Date(`${tip}T00:00:00`);
  const set = new Set(unique);
  while (true) {
    cursor = new Date(cursor.getFullYear(), cursor.getMonth(), cursor.getDate() - 1);
    const key = todayLocal(cursor);
    if (set.has(key)) streak += 1;
    else break;
  }
  return streak;
}

export function derive(state) {
  const today = todayLocal();
  let totalEarned = 0;
  let totalTaps = 0;
  let tapsToday = 0;
  const checkinDates = [];
  const checkinHistory = [];
  const taskHistory = [];
  const claimedTasksToday = {};

  for (const tx of state.transactions) {
    if (typeof tx.amount === "number" && tx.amount > 0) {
      totalEarned += tx.amount;
    }
    if (tx.type === TX_TYPE.TAP) {
      totalTaps += 1;
      if (tx.localDate === today) tapsToday += 1;
    }
    if (tx.type === TX_TYPE.CHECKIN) {
      checkinDates.push(tx.localDate);
      checkinHistory.push({
        date: tx.localDate,
        amount: tx.amount,
        at: tx.createdAt,
      });
    }
    if (tx.type === TX_TYPE.DAILY_TASK) {
      taskHistory.push({
        taskId: tx.taskId,
        date: tx.localDate,
        amount: tx.amount,
        at: tx.createdAt,
        title: tx.description,
      });
      if (tx.localDate === today) claimedTasksToday[tx.taskId] = true;
    }
  }

  const dailyLimit = CONFIG.DAILY_TAP_LIMIT;
  const remainingTaps = dailyLimit == null ? null : Math.max(0, dailyLimit - tapsToday);
  const checkinClaimedToday = checkinDates.includes(today);
  const nowMs = Date.now();
  const energyNow = previewEnergy(state.energy, nowMs);
  const regenMs = CONFIG.ENERGY_REGEN_SECONDS * 1000;
  const energyFull = energyNow.current >= CONFIG.MAX_ENERGY;

  return {
    mode: "local-preview",
    balance: totalEarned,
    totalEarned,
    totalTaps,
    tapsToday,
    remainingTaps,
    energy: {
      current: energyNow.current,
      max: CONFIG.MAX_ENERGY,
      perTap: CONFIG.ENERGY_PER_TAP,
      regenSeconds: CONFIG.ENERGY_REGEN_SECONDS,
      secondsToNext: energyFull ? 0 : Math.max(0, (regenMs - (nowMs - energyNow.lastUpdate)) / 1000),
      tappingEnabled: CONFIG.TAPPING_ENABLED,
      observedAt: nowMs,
    },
    checkinClaimedToday,
    checkinStreak: computeStreak(checkinDates),
    checkinHistory,
    taskHistory,
    claimedTasksToday,
    earning: state.earning,
    socialStatuses: { ...state.socialStatuses },
    transactions: state.transactions.slice(),
  };
}

export function getEarningSnapshot(state, now = new Date()) {
  const maxMs = CONFIG.MAX_EARN_HOURS * 60 * 60 * 1000;
  if (state.earning.status !== "active" || !state.earning.startedAt) {
    return {
      status: "idle",
      startedAt: null,
      elapsedMs: 0,
      capped: false,
      collectable: 0,
      maxPoints: CONFIG.HOURLY_EARN_RATE * CONFIG.MAX_EARN_HOURS,
    };
  }
  const started = new Date(state.earning.startedAt).getTime();
  const elapsedMs = Math.max(0, now.getTime() - started);
  const cappedMs = Math.min(elapsedMs, maxMs);
  const collectable = Math.floor((cappedMs / 3600000) * CONFIG.HOURLY_EARN_RATE);
  return {
    status: "active",
    startedAt: state.earning.startedAt,
    elapsedMs: cappedMs,
    rawElapsedMs: elapsedMs,
    capped: elapsedMs >= maxMs,
    collectable,
    maxPoints: CONFIG.HOURLY_EARN_RATE * CONFIG.MAX_EARN_HOURS,
  };
}

function notify(listeners) {
  const snapshot = derive(state);
  for (const fn of listeners) {
    try {
      fn(snapshot);
    } catch (err) {
      console.error("State listener failed", err);
    }
  }
}

const listeners = new Set();
let state = loadRaw();

export const store = {
  getState() {
    return state;
  },
  getSnapshot() {
    return derive(state);
  },
  subscribe(fn) {
    listeners.add(fn);
    return () => listeners.delete(fn);
  },
  resetPreview() {
    state = emptyState();
    persist(state);
    notify(listeners);
  },

  /**
   * Append an immutable preview transaction and return it.
   * Amount must be a positive integer. Direct balance edits are rejected.
   */
  appendTransaction({ type, amount, description, extra = {} }) {
    if (!type || typeof description !== "string") {
      throw new Error("Invalid preview transaction");
    }
    if (!Number.isInteger(amount) || amount <= 0) {
      throw new Error("Preview transactions must use a positive integer amount");
    }
    const now = new Date();
    const tx = freezeTx({
      id: makeId("tx"),
      type,
      amount,
      description,
      status: "preview",
      source: "local-preview",
      createdAt: now.toISOString(),
      localDate: todayLocal(now),
      ...extra,
    });
    state = {
      ...state,
      transactions: [...state.transactions, tx],
    };
    persist(state);
    notify(listeners);
    return tx;
  },

  recordTap() {
    const snapshot = derive(state);
    if (snapshot.remainingTaps !== null && snapshot.remainingTaps <= 0) {
      return { ok: false, reason: "limit", snapshot };
    }
    const nowMs = Date.now();
    const energyNow = previewEnergy(state.energy, nowMs);
    if (energyNow.current < CONFIG.ENERGY_PER_TAP) {
      state = { ...state, energy: energyNow };
      persist(state);
      return { ok: false, reason: "energy", snapshot: derive(state) };
    }
    // Was full: regeneration starts now (no banked time beyond the cap).
    state = {
      ...state,
      energy: {
        current: energyNow.current - CONFIG.ENERGY_PER_TAP,
        lastUpdate: energyNow.lastUpdate,
      },
    };
    this.appendTransaction({
      type: TX_TYPE.TAP,
      amount: CONFIG.TAP_REWARD,
      description: "Valid preview tap — 1 game point",
    });
    return { ok: true, reason: null, snapshot: derive(state) };
  },

  recordCheckin() {
    const snapshot = derive(state);
    if (snapshot.checkinClaimedToday) {
      return { ok: false, reason: "duplicate", snapshot };
    }
    this.appendTransaction({
      type: TX_TYPE.CHECKIN,
      amount: CONFIG.DAILY_CHECKIN_REWARD,
      description: "Daily check-in reward (preview)",
    });
    return { ok: true, reason: null, snapshot: derive(state) };
  },

  recordDailyTask(taskId) {
    const task = DAILY_TASKS.find((item) => item.id === taskId);
    if (!task) return { ok: false, reason: "unknown", snapshot: derive(state) };
    const snapshot = derive(state);
    if (snapshot.claimedTasksToday[taskId]) {
      return { ok: false, reason: "duplicate", snapshot };
    }
    if (taskId === "play_the_game" && snapshot.tapsToday < 1) {
      return { ok: false, reason: "need_tap", snapshot };
    }
    if (taskId === "complete_missions") {
      if (!snapshot.claimedTasksToday.daily_login || !snapshot.claimedTasksToday.play_the_game) {
        return { ok: false, reason: "need_missions", snapshot };
      }
    }
    this.appendTransaction({
      type: TX_TYPE.DAILY_TASK,
      amount: task.reward,
      description: `${task.title} (preview)`,
      extra: { taskId: task.id },
    });
    return { ok: true, reason: null, snapshot: derive(state) };
  },

  startEarningSession() {
    if (state.earning.status === "active" && state.earning.startedAt) {
      return { ok: false, reason: "already_active", snapshot: derive(state) };
    }
    state = {
      ...state,
      earning: {
        status: "active",
        startedAt: new Date().toISOString(),
      },
    };
    persist(state);
    notify(listeners);
    return { ok: true, reason: null, snapshot: derive(state) };
  },

  collectEarningSession() {
    const earning = getEarningSnapshot(state);
    if (earning.status !== "active") {
      return { ok: false, reason: "idle", snapshot: derive(state), earning };
    }
    const amount = earning.collectable;
    state = {
      ...state,
      earning: { status: "idle", startedAt: null },
    };
    persist(state);
    if (amount > 0) {
      this.appendTransaction({
        type: TX_TYPE.EARNING_COLLECT,
        amount,
        description: `Automatic hourly earning collected (preview, max ${CONFIG.MAX_EARN_HOURS}h)`,
      });
    } else {
      notify(listeners);
    }
    return { ok: true, reason: null, snapshot: derive(state), amount };
  },

  /**
   * Social statuses are display-only in Phase 1.
   * This helper will not mark a task Verified or award points.
   */
  assertSocialUnverified() {
    const statuses = state.socialStatuses;
    for (const [platform, status] of Object.entries(statuses)) {
      if (status === SOCIAL_STATUS.VERIFIED) {
        throw new Error(`Social task ${platform} must not be verified in Phase 1`);
      }
    }
    const socialTx = state.transactions.filter((tx) => tx.type === "social_task");
    if (socialTx.length) {
      throw new Error("Social task point awards are forbidden in Phase 1");
    }
  },
};

export { todayLocal };
