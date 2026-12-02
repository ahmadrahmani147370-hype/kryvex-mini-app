/**
 * KRYVEX tap-energy helpers (display only).
 *
 * In live mode the backend is the single source of truth: these helpers only
 * interpolate the countdown/regeneration between server syncs so the bar
 * moves smoothly. Points and energy are always replaced by server values.
 * In Local Preview Mode the same maths drives the offline preview ledger.
 */

/**
 * Regenerate energy from a known state.
 * @param {{current:number,max:number,regenSeconds:number,secondsToNext:number}} base
 *   state at the moment it was observed
 * @param {number} elapsedMs time since that observation
 */
export function projectEnergy(base, elapsedMs) {
  const max = Math.max(1, Number(base.max) || 1);
  const regen = Math.max(0.1, Number(base.regenSeconds) || 1);
  const current = Math.min(max, Math.max(0, Math.floor(Number(base.current) || 0)));
  if (current >= max) {
    return { current: max, max, regenSeconds: regen, secondsToNext: 0, secondsToFull: 0 };
  }
  const elapsed = Math.max(0, Number(elapsedMs) || 0) / 1000;
  const firstWait = Math.min(regen, Math.max(0, Number(base.secondsToNext ?? regen)));
  let gained = 0;
  let toNext = firstWait - elapsed;
  if (elapsed >= firstWait) {
    const after = elapsed - firstWait;
    gained = 1 + Math.floor(after / regen);
    toNext = regen - (after % regen);
  }
  const next = Math.min(max, current + gained);
  if (next >= max) {
    return { current: max, max, regenSeconds: regen, secondsToNext: 0, secondsToFull: 0 };
  }
  const secondsToNext = Math.max(0, toNext);
  return {
    current: next,
    max,
    regenSeconds: regen,
    secondsToNext,
    secondsToFull: secondsToNext + (max - next - 1) * regen,
  };
}

/**
 * Timestamp-based regeneration for the preview ledger (mirrors the backend):
 * whole units only, the fractional remainder is kept, and no time is banked
 * beyond the maximum.
 */
export function regenerateStored(stored, nowMs, max, regenSeconds) {
  const cap = Math.max(1, max);
  const regenMs = Math.max(1, regenSeconds) * 1000;
  let current = Math.min(cap, Math.max(0, Math.floor(stored.current)));
  let last = Number(stored.lastUpdate) || nowMs;
  if (current >= cap || last > nowMs) {
    return { current, lastUpdate: nowMs };
  }
  const gained = Math.floor((nowMs - last) / regenMs);
  if (gained > 0) {
    current = Math.min(cap, current + gained);
    last = current >= cap ? nowMs : last + gained * regenMs;
  }
  return { current, lastUpdate: last };
}

export function formatCountdown(seconds) {
  const s = Math.max(0, Math.ceil(Number(seconds) || 0));
  if (s < 60) return `${s}s`;
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  if (h > 0) return `${h}h ${String(m).padStart(2, "0")}m`;
  return `${m}m ${String(r).padStart(2, "0")}s`;
}
