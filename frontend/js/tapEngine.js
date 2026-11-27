/**
 * KRYVEX live tap engine.
 *
 * Every tap is its own POST /taps request (tap_count = 1) with its own
 * idempotency id (client_batch_id) and is sent the moment it happens — up to
 * `maxInFlight` requests run in parallel, so one slow request never holds
 * the next tap back and no tap waits for "more taps" to be batched.
 *
 * Display model (optimistic UI, always reconciled with the server):
 *   shown balance = last authoritative server balance
 *                 + taps that are queued / in flight and not yet included in it
 * Server snapshots are ordered by `total_taps` (incremented under the user's
 * row lock), so a stale or out-of-order response can never move the balance
 * backwards. A rejected or failed tap is rolled back (and reported), and an
 * unknown network outcome triggers a server resync instead of guessing.
 */
import { projectEnergy } from "./energy.js";

const DEFAULTS = {
  maxInFlight: 4,
  maxBacklog: 50,
  networkRetryDelaysMs: [400, 1200],
  maxCooldownRetries: 3,
  cooldownMarginMs: 25,
};

function defaultId() {
  const c = typeof globalThis !== "undefined" ? globalThis.crypto : null;
  const rand = c && typeof c.randomUUID === "function"
    ? c.randomUUID()
    : `${Date.now()}_${Math.random().toString(36).slice(2, 12)}`;
  return `tap_${rand}`;
}

/** Errors we know the server answered (the tap was definitely NOT credited). */
function isDefiniteRejection(err) {
  return Boolean(err && typeof err.status === "number" && err.status >= 400 && err.status < 500);
}

function isCooldownRejection(err) {
  return Boolean(err && err.status === 429 && !err.code && /cooldown/i.test(err.message || ""));
}

export function createTapEngine(options = {}) {
  const opts = { ...DEFAULTS, ...options };
  const send = opts.send; // async ({ tap_count, client_batch_id }) => TapResponse
  const now = opts.now || (() => Date.now());
  const schedule = opts.schedule || ((fn, ms) => setTimeout(fn, ms));
  const newId = opts.newId || defaultId;
  const onChange = opts.onChange || (() => {});
  const onReject = opts.onReject || (() => {});
  const onResyncNeeded = opts.onResyncNeeded || (() => {});

  const state = {
    confirmed: null, // { points, totalTaps, energy: {...}, observedAt }
    rules: { tapReward: 1, energyPerTap: 1, cooldownMs: 0, tappingEnabled: true },
    anchorTotal: 0,
    liveCount: 0, // taps since anchor that are queued, in flight or succeeded
    queue: [],
    inFlight: new Set(),
    lastLocalTapAt: 0,
    nextSendAt: 0,
    pumpTimer: null,
    stats: { sent: 0, succeeded: 0, rejected: 0, failed: 0, retried: 0 },
  };

  function idle() {
    return state.queue.length === 0 && state.inFlight.size === 0;
  }

  function reanchorIfIdle() {
    if (idle() && state.confirmed) {
      state.anchorTotal = state.confirmed.totalTaps;
      state.liveCount = 0;
    }
  }

  function pendingCount() {
    if (!state.confirmed) return 0;
    const included = Math.max(0, state.confirmed.totalTaps - state.anchorTotal);
    return Math.max(0, state.liveCount - included);
  }

  function setRules(source = {}) {
    const r = state.rules;
    if (typeof source.points_per_tap === "number") r.tapReward = source.points_per_tap;
    else if (typeof source.tap_reward === "number") r.tapReward = source.tap_reward;
    if (typeof source.energy_per_tap === "number") r.energyPerTap = Math.max(1, source.energy_per_tap);
    if (typeof source.tap_cooldown_ms === "number") r.cooldownMs = Math.max(0, source.tap_cooldown_ms);
    if (typeof source.tapping_enabled === "boolean") r.tappingEnabled = source.tapping_enabled;
  }

  /**
   * Apply an authoritative server snapshot (tap response, /taps/status, ...).
   * Older snapshots (lower total_taps) are ignored so out-of-order responses
   * never overwrite a newer balance.
   */
  function applyServer(source) {
    if (!source || typeof source.current_points !== "number" || typeof source.total_taps !== "number") {
      return false;
    }
    setRules(source);
    const current = state.confirmed;
    const serverTime = source.server_time ? Date.parse(source.server_time) : NaN;
    if (current) {
      if (source.total_taps < current.totalTaps) return false;
      // Same tap count: keep the snapshot the server produced last (e.g. a
      // late tap response must not undo a check-in credited after it).
      if (
        source.total_taps === current.totalTaps
        && Number.isFinite(serverTime)
        && Number.isFinite(current.serverTime)
        && serverTime < current.serverTime
      ) {
        return false;
      }
    }
    const energy = typeof source.current_energy === "number"
      ? {
          current: source.current_energy,
          max: source.max_energy ?? current?.energy?.max ?? 1000,
          regenSeconds: source.energy_regen_seconds ?? current?.energy?.regenSeconds ?? 3,
          secondsToNext: source.seconds_to_next_energy ?? 0,
          observedAt: now(),
        }
      : current?.energy || null;
    const first = !current;
    state.confirmed = {
      points: source.current_points,
      totalTaps: source.total_taps,
      serverTime: Number.isFinite(serverTime) ? serverTime : current?.serverTime ?? NaN,
      energy,
    };
    if (first) {
      state.anchorTotal = source.total_taps;
      state.liveCount = state.queue.length + state.inFlight.size;
    }
    reanchorIfIdle();
    onChange();
    return true;
  }

  /** Energy-only update (e.g. the detail of an energy_depleted rejection). */
  function applyEnergy(detail) {
    if (!detail || typeof detail.current_energy !== "number" || !state.confirmed) return;
    state.confirmed.energy = {
      current: detail.current_energy,
      max: detail.max_energy ?? state.confirmed.energy?.max ?? 1000,
      regenSeconds: detail.energy_regen_seconds ?? state.confirmed.energy?.regenSeconds ?? 3,
      secondsToNext: detail.seconds_to_next_energy ?? 0,
      observedAt: now(),
    };
  }

  function energyView() {
    const base = state.confirmed?.energy;
    if (!base) return null;
    const projected = projectEnergy(base, now() - (base.observedAt || now()));
    const used = pendingCount() * state.rules.energyPerTap;
    const current = Math.max(0, projected.current - used);
    const full = current >= projected.max;
    const secondsToNext = full ? 0 : (projected.current >= projected.max ? projected.regenSeconds : projected.secondsToNext);
    return {
      current,
      max: projected.max,
      regenSeconds: projected.regenSeconds,
      secondsToNext,
      secondsToFull: full ? 0 : secondsToNext + Math.max(0, projected.max - current - 1) * projected.regenSeconds,
      perTap: state.rules.energyPerTap,
      tappingEnabled: state.rules.tappingEnabled,
      observedAt: now(),
    };
  }

  function view() {
    const pending = pendingCount();
    const confirmed = state.confirmed;
    return {
      ready: Boolean(confirmed),
      confirmedPoints: confirmed ? confirmed.points : 0,
      points: confirmed ? confirmed.points + pending * state.rules.tapReward : 0,
      totalTaps: confirmed ? confirmed.totalTaps + pending : 0,
      pending,
      inFlight: state.inFlight.size,
      queued: state.queue.length,
      energy: energyView(),
    };
  }

  /** Record one user tap. Returns { ok, reason?, waitMs? }. */
  function tap() {
    if (!state.confirmed) return { ok: false, reason: "not_ready" };
    if (!state.rules.tappingEnabled) return { ok: false, reason: "tapping_disabled" };
    const t = now();
    const cooldown = state.rules.cooldownMs;
    if (cooldown > 0 && state.lastLocalTapAt && t - state.lastLocalTapAt < cooldown) {
      return { ok: false, reason: "cooldown", waitMs: cooldown - (t - state.lastLocalTapAt) };
    }
    const energy = energyView();
    if (energy && energy.current < state.rules.energyPerTap) return { ok: false, reason: "energy" };
    if (state.queue.length + state.inFlight.size >= opts.maxBacklog) return { ok: false, reason: "backlog" };
    state.lastLocalTapAt = t;
    state.queue.push({ id: newId(), networkAttempts: 0, cooldownAttempts: 0 });
    state.liveCount += 1;
    onChange();
    pump();
    return { ok: true, amount: state.rules.tapReward };
  }

  function rollback(item, err, { dropQueue = false } = {}) {
    state.liveCount = Math.max(0, state.liveCount - 1);
    let dropped = 0;
    if (dropQueue) {
      dropped = state.queue.length;
      state.queue = [];
      state.liveCount = Math.max(0, state.liveCount - dropped);
    }
    reanchorIfIdle();
    onChange();
    onReject(err, { id: item.id, dropped });
  }

  function pump() {
    if (state.pumpTimer) return;
    while (state.queue.length > 0) {
      const cooldown = state.rules.cooldownMs;
      const limit = cooldown > 0 ? 1 : opts.maxInFlight;
      if (state.inFlight.size >= limit) return;
      const wait = state.nextSendAt - now();
      if (cooldown > 0 && wait > 0) {
        state.pumpTimer = schedule(() => {
          state.pumpTimer = null;
          pump();
        }, wait);
        return;
      }
      const item = state.queue.shift();
      dispatch(item);
    }
  }

  async function dispatch(item) {
    state.inFlight.add(item.id);
    state.stats.sent += 1;
    if (state.rules.cooldownMs > 0) state.nextSendAt = now() + state.rules.cooldownMs + opts.cooldownMarginMs;
    let result;
    try {
      result = await send({ tap_count: 1, client_batch_id: item.id });
    } catch (err) {
      state.inFlight.delete(item.id);
      handleFailure(item, err);
      pump();
      return;
    }
    state.inFlight.delete(item.id);
    state.stats.succeeded += 1;
    if (state.rules.cooldownMs > 0 && typeof result?.remaining_cooldown_ms === "number") {
      state.nextSendAt = Math.max(state.nextSendAt, now() + result.remaining_cooldown_ms + opts.cooldownMarginMs);
    }
    const accepted = Number(result?.tap_count) || 0;
    if (accepted < 1) {
      // Server answered but credited nothing for this tap.
      state.liveCount = Math.max(0, state.liveCount - 1);
    }
    if (!applyServer(result)) {
      reanchorIfIdle();
      onChange();
    }
    pump();
  }

  function handleFailure(item, err) {
    if (err && err.detail && typeof err.detail === "object") applyEnergy(err.detail);
    if (isCooldownRejection(err) && item.cooldownAttempts < opts.maxCooldownRetries) {
      // Same idempotency id: a retry can never award twice.
      item.cooldownAttempts += 1;
      state.stats.retried += 1;
      const waitMs = Math.max(err.retryAfterPreciseMs ?? 0, state.rules.cooldownMs || 0, 50) + opts.cooldownMarginMs;
      state.nextSendAt = Math.max(state.nextSendAt, now() + waitMs);
      state.queue.unshift(item);
      return;
    }
    if (!isDefiniteRejection(err) && item.networkAttempts < opts.networkRetryDelaysMs.length) {
      // Network error / 5xx / timeout: the outcome is unknown, so retry with
      // the SAME idempotency id. The server credits it at most once.
      const delay = opts.networkRetryDelaysMs[item.networkAttempts];
      item.networkAttempts += 1;
      state.stats.retried += 1;
      state.inFlight.add(item.id);
      schedule(() => {
        state.inFlight.delete(item.id);
        state.queue.unshift(item);
        pump();
      }, delay);
      return;
    }
    if (isDefiniteRejection(err)) {
      state.stats.rejected += 1;
      const code = err.code || "";
      const dropQueue = code === "energy_depleted" || code === "tapping_disabled" || err.status === 400 || err.status === 401 || err.status === 403 || (err.status === 429 && !isCooldownRejection(err));
      if (code === "tapping_disabled") state.rules.tappingEnabled = false;
      rollback(item, err, { dropQueue });
      return;
    }
    // Still unknown after retries: never keep a point we cannot confirm.
    state.stats.failed += 1;
    rollback(item, err);
    onResyncNeeded();
  }

  return {
    applyServer,
    applyEnergy,
    setRules,
    tap,
    view,
    pendingCount,
    isIdle: idle,
    get stats() {
      return { ...state.stats };
    },
  };
}
