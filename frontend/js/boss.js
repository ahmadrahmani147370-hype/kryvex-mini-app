/**
 * KRYVEX Global Boss Battle — UI controller.
 *
 * Every number shown here comes from the backend (/api/v1/boss/*). The client
 * never computes damage, energy or rewards; it only interpolates countdowns
 * between server responses for display. In Local Preview Mode (no backend)
 * the screen shows an honest "join in Telegram" state with no fake data.
 */
import { api, isBackendConnected } from "./api.js";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const STATUS_LABELS = {
  active: "Active",
  upcoming: "Upcoming",
  defeated: "Defeated",
  expired: "Expired",
  stopped: "Stopped",
};
const STATUS_PILL = {
  active: "active",
  upcoming: "pending",
  defeated: "complete",
  expired: "rejected",
  stopped: "idle",
};

let deps = { toast: () => {}, haptic: () => {}, isLive: () => false };
let battle = null;
let observedAt = 0;
let viewVisible = false;
let pollTimer = null;
let tickTimer = null;
let bannerTimer = null;
let attackInFlight = false;
let pendingAttackKey = null;
let cooldownUntil = 0;
let loading = null;

const fmt = (n) => Number(n || 0).toLocaleString("en-US");

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatClock(totalSeconds) {
  const s = Math.max(0, Math.floor(totalSeconds));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  const hms = [h, m, sec].map((v) => String(v).padStart(2, "0")).join(":");
  return d > 0 ? `${d}d ${hms}` : hms;
}

function safeImage(url) {
  if (typeof url !== "string") return "assets/kryvex-boss.svg";
  if (/^\/assets\/[a-z0-9\-/]+\.(svg|png|jpe?g|webp)$/i.test(url)) return url.slice(1);
  if (/^\/api\/v1\/boss\/images\/\d+$/.test(url)) {
    return isBackendConnected() ? `${api.baseUrl()}${url}` : "assets/kryvex-boss.svg";
  }
  return "assets/kryvex-boss.svg";
}

function newAttackKey() {
  const rand = window.crypto && window.crypto.randomUUID
    ? window.crypto.randomUUID()
    : `${Date.now()}_${Math.random().toString(36).slice(2, 12)}`;
  return `atk_${rand}`;
}

function elapsedSinceObserved() {
  return observedAt ? (Date.now() - observedAt) / 1000 : 0;
}

/** Display-only projection of the server's energy state between responses. */
function projectedEnergy() {
  const p = battle?.player;
  if (!p) return null;
  const max = p.max_attack_energy;
  let current = p.current_energy;
  let toNext = p.seconds_to_next_energy;
  if (current < max && p.energy_regen_seconds > 0) {
    let elapsed = elapsedSinceObserved();
    if (elapsed >= toNext) {
      elapsed -= toNext;
      current += 1;
      const extra = Math.floor(elapsed / p.energy_regen_seconds);
      current = Math.min(max, current + extra);
      toNext = current >= max ? 0 : p.energy_regen_seconds - (elapsed % p.energy_regen_seconds);
    } else {
      toNext -= elapsed;
    }
  } else {
    toNext = 0;
  }
  return { current, max, toNext, regen: p.energy_regen_seconds, perAttack: p.energy_per_attack };
}

function bossSeconds(field) {
  const b = battle?.boss;
  if (!b) return 0;
  return Math.max(0, (b[field] || 0) - elapsedSinceObserved());
}

function setBattle(data) {
  battle = data;
  observedAt = Date.now();
  if (data?.player?.cooldown_remaining_ms > 0) {
    cooldownUntil = Date.now() + data.player.cooldown_remaining_ms;
  }
}

/* ----------------------------- Rendering ----------------------------- */

function renderBanners() {
  const b = battle?.boss;
  $$("[data-boss-banner]").forEach((el) => {
    const status = $("[data-boss-banner-status]", el);
    const name = $("[data-boss-banner-name]", el);
    const fill = $("[data-boss-banner-fill]", el);
    const meta = $("[data-boss-banner-meta]", el);
    const img = $("[data-boss-banner-img]", el);
    el.dataset.status = b ? b.status : "none";
    if (!deps.isLive()) {
      status.textContent = "Raid";
      name.textContent = "Global multiplayer raid";
      fill.style.width = "100%";
      meta.textContent = "Open KRYVEX in Telegram to join the raid";
      return;
    }
    if (!b) {
      status.textContent = "Soon";
      name.textContent = "No Boss scheduled";
      fill.style.width = "0%";
      meta.textContent = battle?.message || "Check back soon for the next raid";
      return;
    }
    status.textContent = STATUS_LABELS[b.status] || b.status;
    name.textContent = b.name;
    if (img) img.src = safeImage(b.image_url);
    fill.style.width = `${Math.max(0, Math.min(100, b.hp_percent))}%`;
    if (b.status === "active") {
      meta.textContent = `${fmt(b.current_hp)} HP left · ${formatClock(bossSeconds("seconds_remaining"))}`;
    } else if (b.status === "upcoming") {
      meta.textContent = `Starts in ${formatClock(bossSeconds("seconds_until_start"))}`;
    } else if (b.status === "defeated") {
      meta.textContent = `Defeated by ${fmt(b.total_participants)} players`;
    } else {
      meta.textContent = `${STATUS_LABELS[b.status] || b.status} · next raid soon`;
    }
  });
}

function renderTimer() {
  const b = battle?.boss;
  const label = $("[data-testid='boss-timer-label']");
  const value = $("[data-testid='boss-timer']");
  if (!label || !value) return;
  if (!b) {
    label.textContent = "Status";
    value.textContent = deps.isLive() ? "No Boss scheduled" : "Live in Telegram";
    return;
  }
  if (b.status === "active") {
    const left = bossSeconds("seconds_remaining");
    label.textContent = "Time left";
    value.textContent = formatClock(left);
    if (left <= 0 && viewVisible) scheduleRefresh(800);
  } else if (b.status === "upcoming") {
    const left = bossSeconds("seconds_until_start");
    label.textContent = "Starts in";
    value.textContent = formatClock(left);
    if (left <= 0 && viewVisible) scheduleRefresh(800);
  } else {
    label.textContent = "Battle";
    value.textContent = b.status === "defeated" ? "Boss defeated" : b.status === "expired" ? "Timer expired" : "Battle stopped";
  }
}

function renderEnergyAndButton() {
  const valueEl = $("[data-testid='boss-energy-value']");
  const fill = $("#boss-energy-fill");
  const bar = $("[data-testid='boss-energy-progress']");
  const regen = $("[data-testid='boss-energy-regen']");
  const btn = $("#boss-attack-btn");
  const hint = $("[data-testid='boss-attack-hint']");
  const card = $("[data-testid='boss-attack-card']");
  if (!btn) return;
  const b = battle?.boss;
  const e = projectedEnergy();
  if (!deps.isLive()) {
    btn.disabled = true;
    hint.textContent = "Open KRYVEX inside Telegram to join the live raid.";
    return;
  }
  if (!b || !e) {
    btn.disabled = true;
    valueEl.textContent = "— / —";
    fill.style.width = "0%";
    regen.textContent = "No active battle";
    hint.textContent = battle?.message || "No Boss battle is active right now.";
    return;
  }
  valueEl.textContent = `${fmt(e.current)} / ${fmt(e.max)}`;
  const pct = e.max > 0 ? (e.current / e.max) * 100 : 0;
  fill.style.width = `${pct}%`;
  bar.setAttribute("aria-valuemax", String(e.max));
  bar.setAttribute("aria-valuenow", String(e.current));
  card.classList.toggle("is-low", e.current < e.perAttack);
  regen.textContent = e.current >= e.max
    ? `+1 energy / ${e.regen}s · Full`
    : `+1 energy / ${e.regen}s · Next +1 in ${Math.ceil(e.toNext)}s`;

  const cooldownLeft = Math.max(0, cooldownUntil - Date.now());
  let disabled = false;
  let text = `Each attack uses ${e.perAttack} energy · ${fmt(b.attack_damage_min)}–${fmt(b.attack_damage_max)} damage · ${b.attack_cooldown_seconds}s cooldown`;
  if (b.status !== "active") {
    disabled = true;
    text = b.status === "upcoming"
      ? "The battle has not started yet. Review the reward rules below."
      : b.status === "defeated"
        ? "This Boss has been defeated. Rewards were paid to eligible players."
        : "This battle has ended. No defeat rewards are paid for an undefeated Boss.";
  } else if (e.current < e.perAttack) {
    disabled = true;
    const wait = e.toNext + Math.max(0, e.perAttack - e.current - 1) * e.regen;
    text = `Attack energy depleted — recharging, next attack in ${Math.ceil(wait)}s`;
  } else if (cooldownLeft > 0) {
    disabled = true;
    text = `Cooldown… ready in ${(cooldownLeft / 1000).toFixed(1)}s`;
  }
  if (attackInFlight) disabled = true;
  btn.disabled = disabled;
  btn.classList.toggle("is-cooling", cooldownLeft > 0);
  hint.textContent = text;
}

function renderLeaderboard() {
  const list = $("[data-testid='boss-leaderboard']");
  const empty = $("[data-testid='boss-lb-empty']");
  if (!list || !empty) return;
  const entries = battle?.leaderboard || [];
  if (!entries.length) {
    list.innerHTML = "";
    empty.hidden = false;
    empty.textContent = !deps.isLive()
      ? "Live rankings load from the server."
      : battle?.boss
        ? "No attacks yet — be the first to strike!"
        : "No Boss battle yet.";
    return;
  }
  empty.hidden = true;
  const myRank = battle?.player?.rank;
  list.innerHTML = entries
    .map((entry) => {
      const label = entry.display_name || `Player #${entry.user_id}`;
      const me = myRank && entry.rank === myRank;
      return `<li class="boss-lb-row${me ? " is-me" : ""}${entry.rank <= 3 ? ` top-${entry.rank}` : ""}">
        <span class="boss-lb-rank">${entry.rank}</span>
        <span class="boss-lb-name">${escapeHtml(label)}${me ? " <em>(you)</em>" : ""}</span>
        <span class="boss-lb-dmg">${fmt(entry.total_damage)}<small>${fmt(entry.attack_count)} hits</small></span>
      </li>`;
    })
    .join("");
}

function renderRewards() {
  const list = $("[data-testid='boss-reward-rules']");
  const mine = $("[data-testid='boss-my-rewards']");
  const rules = battle?.reward_rules;
  if (!list || !mine) return;
  if (!rules) {
    list.innerHTML = `<li class="muted">${deps.isLive() ? "Reward rules appear when a Boss is scheduled." : "Reward rules load from the server for the current Boss."}</li>`;
    mine.hidden = true;
    return;
  }
  const row = (label, amount) => `<li><span>${label}</span><strong>${fmt(amount)} pts</strong></li>`;
  list.innerHTML = [
    row(`Participation (≥ ${fmt(rules.min_damage_for_participation)} damage)`, rules.participation_reward),
    row("Rank #1 bonus", rules.rank_1_reward),
    row("Rank #2 bonus", rules.rank_2_reward),
    row("Rank #3 bonus", rules.rank_3_reward),
    row("Ranks #4–10 bonus", rules.rank_4_to_10_reward),
  ].join("");
  const rewards = battle?.my_rewards || [];
  if (!rewards.length) {
    mine.hidden = battle?.boss?.status !== "defeated";
    mine.innerHTML = battle?.boss?.status === "defeated"
      ? `<p class="muted">You did not qualify for rewards in this battle.</p>`
      : "";
    return;
  }
  mine.hidden = false;
  const total = rewards.filter((r) => r.status === "credited").reduce((sum, r) => sum + r.amount, 0);
  const pending = rewards.some((r) => r.status !== "credited");
  mine.innerHTML = `<h3>Your payout</h3><ul>${rewards
    .map((r) => {
      const label = r.reward_type === "participation" ? "Participation" : `Rank #${r.rank_position}`;
      return `<li><span>${label}</span><strong>${fmt(r.amount)} pts</strong><span class="status-pill status-${r.status === "credited" ? "claimed" : "pending"}">${escapeHtml(r.status)}</span></li>`;
    })
    .join("")}</ul><p class="muted">Credited: <strong>${fmt(total)} pts</strong>${pending ? " · remaining payouts are retried automatically" : ""}</p>`;
}

function render() {
  renderBanners();
  const b = battle?.boss;
  const badge = $("[data-testid='boss-status']");
  if (badge) {
    const status = b ? b.status : null;
    badge.className = `boss-status-badge status-pill status-${status ? STATUS_PILL[status] || "idle" : "idle"}`;
    badge.textContent = status ? STATUS_LABELS[status] || status : deps.isLive() ? "None" : "Preview";
  }
  const img = $("#boss-art");
  if (img) {
    const src = safeImage(b?.image_url);
    if (img.getAttribute("src") !== src) img.setAttribute("src", src);
    img.classList.toggle("is-defeated", b?.status === "defeated");
  }
  const name = $("[data-testid='boss-name']");
  if (name) name.textContent = b ? b.name : "Boss Battle";
  const desc = $("[data-testid='boss-desc']");
  if (desc) {
    desc.textContent = b?.description || (b
      ? "All KRYVEX players attack this Boss together."
      : deps.isLive()
        ? battle?.message || "No Boss battle is scheduled right now."
        : "All KRYVEX players attack one shared Boss. Join from Telegram.");
  }
  const hpText = $("[data-testid='boss-hp-text']");
  const hpPct = $("[data-testid='boss-hp-pct']");
  const hpFill = $("#boss-hp-fill");
  const hpBar = $("#boss-hp-bar");
  if (b) {
    hpText.textContent = `${fmt(b.current_hp)} / ${fmt(b.total_hp)}`;
    hpPct.textContent = `${b.hp_percent.toFixed(b.hp_percent < 10 ? 2 : 1)}%`;
    hpFill.style.width = `${Math.max(0, Math.min(100, b.hp_percent))}%`;
    hpBar.setAttribute("aria-valuenow", String(Math.round(b.hp_percent)));
  } else {
    hpText.textContent = "— / —";
    hpPct.textContent = "—";
    hpFill.style.width = deps.isLive() ? "0%" : "100%";
  }
  const p = battle?.player;
  $("[data-testid='boss-my-damage']").textContent = fmt(p?.total_damage || 0);
  $("[data-testid='boss-my-rank']").textContent = p?.rank ? `#${fmt(p.rank)}` : "—";
  $("[data-testid='boss-participants']").textContent = fmt(b?.total_participants || 0);
  $("[data-testid='boss-total-damage']").textContent = fmt(b?.total_damage || 0);
  renderTimer();
  renderEnergyAndButton();
  renderLeaderboard();
  renderRewards();
}

/* ----------------------------- Data ----------------------------- */

async function refresh() {
  if (!deps.isLive()) {
    render();
    return;
  }
  if (loading) return loading;
  loading = (async () => {
    try {
      setBattle(await api.bossCurrent());
    } catch (err) {
      if (viewVisible) deps.toast(err.message || "Could not load the Boss battle.", "warning");
    } finally {
      loading = null;
      render();
    }
  })();
  return loading;
}

let refreshTimeout = null;
function scheduleRefresh(ms) {
  if (refreshTimeout) return;
  refreshTimeout = window.setTimeout(() => {
    refreshTimeout = null;
    refresh();
  }, ms);
}

function spawnDamage(amount, killing) {
  const layer = $("#boss-dmg-layer");
  if (!layer) return;
  const el = document.createElement("span");
  el.className = `boss-dmg${killing ? " is-crit" : ""}`;
  el.textContent = `-${fmt(amount)}`;
  el.style.left = `${30 + Math.random() * 40}%`;
  layer.appendChild(el);
  window.setTimeout(() => el.remove(), 900);
  while (layer.childElementCount > 8) layer.firstElementChild.remove();
}

function hitFlash() {
  const art = $("#boss-art");
  const bar = $("#boss-hp-bar");
  [art, bar].forEach((el) => {
    if (!el) return;
    el.classList.remove("is-hit");
    void el.offsetWidth; // restart the CSS animation
    el.classList.add("is-hit");
  });
}

async function handleAttack() {
  if (attackInFlight || !deps.isLive() || !battle?.boss) return;
  attackInFlight = true;
  renderEnergyAndButton();
  // Reuse the key after a network failure so a retry can never double-apply.
  const key = pendingAttackKey || newAttackKey();
  pendingAttackKey = key;
  try {
    const bossId = battle.boss.id;
    const result = await api.bossAttack(bossId, key);
    pendingAttackKey = null;
    setBattle(result);
    const atk = result.attack;
    if (atk && !atk.idempotent) {
      spawnDamage(atk.damage_dealt, atk.is_killing_blow);
      hitFlash();
      deps.haptic(atk.is_killing_blow ? "success" : "medium");
    }
    if (atk?.is_killing_blow) {
      deps.toast("Killing blow! The Boss is defeated — rewards are being credited.", "success");
    } else if (result.boss?.status === "defeated") {
      deps.toast("The Boss has been defeated!", "success");
    }
    if (result.boss?.attack_cooldown_seconds > 0) {
      cooldownUntil = Date.now() + result.boss.attack_cooldown_seconds * 1000;
    }
  } catch (err) {
    if (err.status) pendingAttackKey = null; // server answered: the key was not used
    const code = err.code;
    if (code === "attack_cooldown") {
      cooldownUntil = Date.now() + (err.detail?.retry_after_ms || 1000);
      deps.haptic("warning");
    } else if (code === "attack_energy_depleted") {
      if (battle?.player) {
        battle.player.current_energy = err.detail.current_energy ?? 0;
        battle.player.seconds_to_next_energy = err.detail.seconds_to_next_energy ?? battle.player.energy_regen_seconds;
        observedAt = Date.now();
      }
      deps.haptic("warning");
      deps.toast("Attack energy depleted. It recharges over time.", "warning");
    } else if (code && code.startsWith("boss_")) {
      deps.toast(err.message, "warning");
      await refresh();
    } else {
      deps.toast(err.message || "Attack failed. Please try again.", "warning");
    }
  } finally {
    attackInFlight = false;
    render();
  }
}

function onViewChange(name) {
  viewVisible = name === "boss";
  if (pollTimer) {
    window.clearInterval(pollTimer);
    pollTimer = null;
  }
  if (viewVisible) {
    refresh();
    if (deps.isLive()) pollTimer = window.setInterval(() => {
      if (!document.hidden && !attackInFlight) refresh();
    }, 5000);
  }
}

export function initBoss(options = {}) {
  deps = { ...deps, ...options };
  $("#boss-attack-btn")?.addEventListener("click", handleAttack);
  document.addEventListener("kryvex:view", (event) => onViewChange(event.detail));
  if (tickTimer) window.clearInterval(tickTimer);
  tickTimer = window.setInterval(() => {
    if (viewVisible) {
      renderTimer();
      renderEnergyAndButton();
    }
    renderBanners();
  }, 250);
  if (bannerTimer) window.clearInterval(bannerTimer);
  if (deps.isLive()) {
    bannerTimer = window.setInterval(() => {
      if (!viewVisible && !document.hidden) refresh();
    }, 30000);
  }
  render();
  refresh();
  if (document.body.dataset.view === "boss") onViewChange("boss");
}

export const __test = { formatClock, safeImage };
