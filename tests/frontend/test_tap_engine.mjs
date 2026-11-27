/**
 * Unit tests for frontend/js/tapEngine.js with a simulated server.
 * Run: node tests/frontend/test_tap_engine.mjs
 */
import { createTapEngine } from "../../frontend/js/tapEngine.js";

let failed = 0;
let passed = 0;
function check(name, cond, detail = "") {
  if (cond) { passed += 1; console.log(`PASS  ${name}${detail ? ` — ${detail}` : ""}`); }
  else { failed += 1; console.error(`FAIL  ${name} — ${detail}`); }
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** Minimal in-memory server with the same rules as the backend. */
function makeServer({ points = 100, energy = 1000, cooldownMs = 0, latency = () => 5, fail = () => null } = {}) {
  const srv = { points, energy, totalTaps: 0, seen: new Map(), lastTapAt: 0, cooldownMs, requests: 0, credited: 0 };
  srv.snapshot = () => ({
    current_points: srv.points, total_taps: srv.totalTaps, current_energy: srv.energy, max_energy: 1000,
    energy_per_tap: 1, energy_regen_seconds: 3, seconds_to_next_energy: 3, points_per_tap: 1,
    tap_cooldown_ms: srv.cooldownMs, tapping_enabled: true, remaining_cooldown_ms: srv.cooldownMs,
    server_time: new Date(Date.now() + srv.requests).toISOString(),
  });
  srv.send = async ({ tap_count, client_batch_id }) => {
    srv.requests += 1;
    const n = srv.requests;
    const injected = fail(n, client_batch_id);
    // Uplink half of the latency, process, then downlink.
    await sleep(latency(n) / 2);
    if (injected && injected.before) throw injected.before;
    let result;
    if (srv.seen.has(client_batch_id)) {
      result = { ...srv.snapshot(), tap_count: 1, idempotent: true };
    } else {
      const now = Date.now();
      if (srv.cooldownMs > 0 && srv.lastTapAt && now - srv.lastTapAt < srv.cooldownMs) {
        const e = new Error("Tap cooldown is still active. Please wait before tapping again.");
        e.status = 429; e.code = null; e.retryAfterPreciseMs = srv.cooldownMs - (now - srv.lastTapAt);
        await sleep(latency(n) / 2); throw e;
      }
      if (srv.energy < 1) {
        const e = new Error("Energy depleted. Wait for it to recharge.");
        e.status = 429; e.code = "energy_depleted"; e.detail = { code: "energy_depleted", current_energy: 0, seconds_to_next_energy: 3 };
        await sleep(latency(n) / 2); throw e;
      }
      srv.seen.set(client_batch_id, true);
      srv.points += tap_count; srv.energy -= tap_count; srv.totalTaps += tap_count; srv.lastTapAt = now; srv.credited += 1;
      result = { ...srv.snapshot(), tap_count, idempotent: false };
    }
    await sleep(latency(n) / 2);
    if (injected && injected.after) throw injected.after; // processed, but the response is lost
    return result;
  };
  return srv;
}

async function settle(engine, ms = 3000) {
  const end = Date.now() + ms;
  while (Date.now() < end && !engine.isIdle()) await sleep(5);
  await sleep(20);
}

function makeEngine(srv, extra = {}) {
  const rejects = [];
  let resyncs = 0;
  const engine = createTapEngine({
    send: srv.send,
    networkRetryDelaysMs: [20, 40],
    onReject: (err) => rejects.push(err),
    onResyncNeeded: () => { resyncs += 1; engine.applyServer(srv.snapshot()); },
    ...extra,
  });
  engine.applyServer(srv.snapshot());
  return { engine, rejects, resyncs: () => resyncs };
}

// 1-4: N taps -> exactly N points, shown immediately after each tap.
for (const n of [1, 2, 5, 10]) {
  const srv = makeServer({ latency: () => 80 });
  const { engine } = makeEngine(srv);
  let immediateOk = true;
  for (let i = 1; i <= n; i += 1) {
    engine.tap();
    if (engine.view().points !== 100 + i) immediateOk = false;
    await sleep(15);
  }
  check(`${n} tap(s): display shows +${n} immediately (before any response)`, immediateOk, `shown=${engine.view().points}`);
  await settle(engine);
  check(`${n} tap(s): server credited exactly ${n}, display = server`, srv.points === 100 + n && engine.view().points === srv.points && engine.view().pending === 0, `server=${srv.points} shown=${engine.view().points}`);
  check(`${n} tap(s): one request per tap with unique ids`, srv.requests === n && srv.seen.size === n, `requests=${srv.requests}`);
}

// 5 + 12: rapid taps with random latency (out-of-order responses) never lose/duplicate and never go backwards.
{
  let seed = 7;
  const rnd = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647; };
  const srv = makeServer({ latency: () => 20 + Math.floor(rnd() * 400) });
  const { engine } = makeEngine(srv);
  let prev = engine.view().points;
  let monotonic = true;
  const timer = setInterval(() => { const p = engine.view().points; if (p < prev) monotonic = false; prev = p; }, 3);
  for (let i = 0; i < 40; i += 1) { engine.tap(); await sleep(4); }
  await settle(engine, 10000);
  clearInterval(timer);
  check("40 rapid taps (out-of-order responses) -> exactly 40 points on server", srv.points === 140 && srv.credited === 40, `server=${srv.points}`);
  check("rapid taps: final display equals server balance", engine.view().points === srv.points && engine.view().pending === 0, `shown=${engine.view().points}`);
  check("rapid taps: displayed balance never moved backwards", monotonic);
}

// Stale snapshot must not clobber a newer one.
{
  const srv = makeServer();
  const { engine } = makeEngine(srv);
  engine.applyServer({ ...srv.snapshot(), current_points: 150, total_taps: 50 });
  engine.applyServer({ ...srv.snapshot(), current_points: 120, total_taps: 20 });
  check("out-of-order stale response is ignored", engine.view().points === 150, `shown=${engine.view().points}`);
}

// 6: duplicate id — response lost after processing, retried with SAME id, credited once.
{
  const srv = makeServer({ fail: (n) => (n === 1 ? { after: Object.assign(new Error("net"), { status: null, code: "network_error" }) } : null) });
  const { engine } = makeEngine(srv);
  engine.tap();
  await settle(engine);
  check("lost response is retried with the same idempotency id and credited once", srv.points === 101 && srv.requests === 2 && srv.seen.size === 1 && engine.view().points === 101, `server=${srv.points} requests=${srv.requests}`);
}

// 7 + 8: energy rejection rolls back, no points.
{
  const srv = makeServer({ energy: 2 });
  const { engine, rejects } = makeEngine(srv);
  srv.energy = 0; // another device used the energy; client still thinks it has 2
  engine.tap();
  check("optimistic +1 shown before the server answers", engine.view().points === 101);
  await settle(engine);
  check("rejected (energy depleted) tap is rolled back: no points", srv.points === 100 && engine.view().points === 100 && rejects.length === 1 && rejects[0].code === "energy_depleted", `shown=${engine.view().points}`);
  check("client blocks taps locally when energy shown is 0", engine.tap().reason === "energy" && srv.requests === 1);
}

// 9: cooldown 200ms — taps faster than cooldown are not counted; paced sends never violate it.
{
  const srv = makeServer({ cooldownMs: 200, latency: () => 30 });
  const { engine } = makeEngine(srv);
  let accepted = 0;
  const start = Date.now();
  while (Date.now() - start < 1050) { if (engine.tap().ok) accepted += 1; await sleep(50); }
  await settle(engine, 5000);
  check("cooldown 200ms: taps every 50ms for ~1s -> only ~1 per 200ms accepted", accepted >= 4 && accepted <= 6, `accepted=${accepted}`);
  check("cooldown 200ms: server credited exactly the accepted taps, display matches", srv.points === 100 + accepted && engine.view().points === srv.points, `server=${srv.points}`);
}

// 13: hard failure (server down) -> rollback, error, resync; no fake points.
{
  const down = () => ({ before: Object.assign(new Error("Network error"), { status: null, code: "network_error" }) });
  const srv = makeServer({ fail: down });
  const { engine, rejects, resyncs } = makeEngine(srv);
  engine.tap();
  await settle(engine);
  check("failed request (after retries) does not create points", srv.points === 100 && engine.view().points === 100 && rejects.length === 1 && resyncs() === 1, `shown=${engine.view().points} rejects=${rejects.length}`);
}
{
  const srv = makeServer({ fail: () => ({ before: Object.assign(new Error("Internal"), { status: 500 }) }) });
  const { engine, rejects } = makeEngine(srv);
  engine.tap(); engine.tap();
  await settle(engine);
  check("HTTP 500 taps are rolled back with an error", engine.view().points === 100 && rejects.length === 2);
}

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
