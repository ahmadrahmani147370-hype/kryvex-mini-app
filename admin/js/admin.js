(() => {
  const TOKEN_KEY = "kryvex.admin.token";
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

  function apiBase() {
    if (typeof window.KRYVEX_API_BASE_URL === "string" && window.KRYVEX_API_BASE_URL.trim()) {
      return window.KRYVEX_API_BASE_URL.trim().replace(/\/$/, "");
    }
    const param = new URLSearchParams(window.location.search).get("api");
    if (param) return param.replace(/\/$/, "");
    return "";
  }

  function toast(message, kind = "info") {
    const host = $("#toasts");
    if (!host) return;
    const el = document.createElement("div");
    el.className = `toast toast-${kind}`;
    el.textContent = message;
    host.appendChild(el);
    setTimeout(() => el.remove(), 3200);
  }

  function token() {
    return sessionStorage.getItem(TOKEN_KEY) || "";
  }

  function setToken(value) {
    if (value) sessionStorage.setItem(TOKEN_KEY, value);
    else sessionStorage.removeItem(TOKEN_KEY);
  }

  async function request(path, { method = "GET", body, headers = {}, raw = false } = {}) {
    const init = { method, headers: { Accept: "application/json", ...headers } };
    const current = token();
    if (current) init.headers.Authorization = `Bearer ${current}`;
    if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    const res = await fetch(`${apiBase()}/api/v1${path}`, init);
    if (raw) return res;
    const contentType = res.headers.get("content-type") || "";
    const payload = contentType.includes("application/json") ? await res.json() : await res.text();
    if (!res.ok) {
      let detail = payload && payload.detail;
      if (Array.isArray(detail)) detail = detail.map((item) => item.msg || String(item)).join("; ");
      else if (detail && typeof detail === "object") detail = detail.message || JSON.stringify(detail);
      const err = new Error(detail || `Request failed (${res.status})`);
      err.status = res.status;
      err.payload = payload;
      throw err;
    }
    return payload;
  }

  function showDashboard(show) {
    $("#view-login").hidden = show;
    $("#dashboard").hidden = !show;
    $("#logout-btn").hidden = !show;
    if (show) $("#view-login").classList.remove("is-active");
    else $("#view-login").classList.add("is-active");
  }

  function formatInt(n) {
    return Number(n || 0).toLocaleString("en-US");
  }

  async function loadAnalytics() {
    const data = await request("/admin/analytics");
    const map = {
      total_users: data.total_users,
      dau: data.dau,
      wau: data.wau,
      total_points_distributed: data.total_points_distributed,
      total_taps: data.total_taps,
      suspicious_accounts: data.suspicious_accounts,
    };
    Object.entries(map).forEach(([key, value]) => {
      const el = document.querySelector(`[data-metric="${key}"]`);
      if (el) el.textContent = formatInt(value);
    });
    const extra = $("#analytics-extra");
    const social = Object.entries(data.social_task_completions || {})
      .map(([platform, count]) => `${platform}: ${count}`)
      .join(" · ");
    extra.innerHTML = `
      <h2>Referrals & social</h2>
      <p class="muted">Qualified ${formatInt(data.referrals?.qualified)} of ${formatInt(data.referrals?.total)} referrals. Flagged: ${formatInt(data.referrals?.flagged)}.</p>
      <p class="muted">${social || "No social completions yet."}</p>
    `;
  }

  async function loadUsers(event) {
    if (event) event.preventDefault();
    const search = $("#user-search").value.trim();
    const status = $("#user-status-filter").value;
    const query = new URLSearchParams({ limit: "50" });
    if (search) query.set("search", search);
    if (status) query.set("status", status);
    const data = await request(`/admin/users?${query}`);
    const host = $("#user-list");
    host.innerHTML = data.items.map((user) => `
      <article class="list-item" data-user-id="${user.id}">
        <h3>${user.username ? "@" + user.username : user.first_name || "User"} <span class="status">${user.status}</span></h3>
        <p class="meta">#${user.id} · ${formatInt(user.current_points)} pts · fraud ${user.fraud_score}</p>
        <div class="btn-row">
          <button type="button" class="btn btn-secondary" data-open-user="${user.id}">Open</button>
          <button type="button" class="btn btn-danger" data-user-status="${user.id}" data-status="banned">Ban</button>
          <button type="button" class="btn btn-secondary" data-user-status="${user.id}" data-status="suspended">Suspend</button>
          <button type="button" class="btn btn-primary" data-user-status="${user.id}" data-status="active">Unban</button>
        </div>
      </article>
    `).join("") || "<p class='muted'>No users found.</p>";
  }

  async function openUser(userId) {
    const data = await request(`/admin/users/${userId}`);
    const host = $("#user-detail");
    host.hidden = false;
    host.innerHTML = `
      <h3>${data.user.username ? "@" + data.user.username : data.user.first_name || "User"}</h3>
      <p class="meta">Telegram ${data.user.telegram_id} · status ${data.user.status}</p>
      <p class="muted">Points ${formatInt(data.balance?.current_points)} · earned ${formatInt(data.balance?.total_earned)} · taps ${formatInt(data.balance?.total_taps)}</p>
      <p class="muted">Fraud score ${data.fraud_score?.score ?? 0} (${data.fraud_score?.risk_level || "low"})</p>
    `;
  }

  async function changeUserStatus(userId, status) {
    const reason = window.prompt(`Reason to set status to ${status}?`, "Admin review") || "";
    if (!reason.trim()) return;
    await request(`/admin/users/${userId}/status`, { method: "POST", body: { status, reason } });
    toast(`User ${userId} is now ${status}.`, "success");
    await loadUsers();
    await openUser(userId);
  }

  const SETTING_FIELDS = [
    ["tap_reward", "Points per tap"],
    ["max_energy", "Max energy"],
    ["energy_per_tap", "Energy per tap"],
    ["energy_regen_seconds", "Energy regen interval (seconds per +1)"],
    ["daily_tap_limit", "Daily tap limit (blank = unlimited)"],
    ["tap_cooldown_ms", "Tap cooldown (ms, 0 = no cooldown)"],
    ["max_taps_per_minute", "Max taps / minute"],
    ["hourly_earn_rate", "Hourly earn rate"],
    ["max_earn_hours", "Max earn hours"],
    ["daily_checkin_reward", "Daily check-in reward (streak day 1)"],
    ["checkin_streak_bonus_step", "Check-in streak bonus per day"],
    ["checkin_streak_bonus_max_steps", "Check-in streak bonus max days"],
    ["checkin_weekly_bonus", "Check-in 7th-day bonus"],
    ["referral_reward", "Referral reward"],
    ["referral_min_active_days", "Referral min active days"],
    ["referral_min_taps", "Referral min taps"],
  ];

  async function loadSettings() {
    const data = await request("/admin/settings");
    const form = $("#settings-form");
    const enabled = data.tapping_enabled !== false;
    const toggle = `<label class="toggle-row" data-testid="tapping-enabled-row"><input type="checkbox" name="tapping_enabled" data-testid="tapping-enabled"${enabled ? " checked" : ""} /> Tapping enabled</label>`;
    form.innerHTML = toggle + SETTING_FIELDS.map(([key, label]) => {
      const value = data[key] === null || data[key] === undefined ? "" : data[key];
      return `<label>${label}<input name="${key}" data-testid="setting-${key}" inputmode="numeric" value="${value}" /></label>`;
    }).join("");
  }

  async function saveSettings(event) {
    event.preventDefault();
    const form = event.target;
    const payload = { tapping_enabled: Boolean(form.elements.tapping_enabled?.checked) };
    for (const [key] of SETTING_FIELDS) {
      const raw = form.elements[key].value.trim();
      if (key === "daily_tap_limit" && raw === "") {
        payload.clear_daily_tap_limit = true;
        continue;
      }
      if (raw === "") continue;
      const num = Number(raw);
      if (!Number.isInteger(num) || num < 0) {
        throw new Error(`${key} must be a whole number of 0 or more.`);
      }
      payload[key] = num;
    }
    await request("/admin/settings", { method: "PATCH", body: payload });
    toast("Game settings saved.", "success");
    await loadSettings();
  }

  async function loadTasks() {
    const data = await request("/admin/tasks");
    $("#task-list").innerHTML = data.items.map((task) => `
      <article class="list-item">
        <h3>${task.title} <span class="status">${task.reward_points} pts</span></h3>
        <p class="meta">${task.slug} · ${task.category} · ${task.is_active ? "active" : "disabled"}</p>
        <button type="button" class="btn btn-secondary" data-toggle-task="${task.id}" data-active="${task.is_active}">${task.is_active ? "Disable" : "Enable"}</button>
      </article>
    `).join("");
  }

  async function createTask(event) {
    event.preventDefault();
    const form = event.target;
    await request("/admin/tasks", {
      method: "POST",
      body: {
        slug: form.slug.value.trim(),
        title: form.title.value.trim(),
        description: form.description.value.trim(),
        category: form.category.value,
        reward_points: Number(form.reward_points.value),
      },
    });
    form.reset();
    toast("Task created.", "success");
    await loadTasks();
  }

  async function loadSocial() {
    const accounts = await request("/admin/social-accounts");
    $("#social-accounts").innerHTML = accounts.items.map((account) => `
      <article class="list-item">
        <h3>${account.platform} · ${account.account_name}</h3>
        <p class="meta">${account.account_url || "URL not set"} · ${account.reward_points} pts · ${account.verification_mode}</p>
        <label>URL <input data-social-url="${account.id}" value="${account.account_url || ""}" /></label>
        <label>Reward <input type="number" data-social-reward="${account.id}" value="${account.reward_points}" /></label>
        <button type="button" class="btn btn-secondary" data-save-social="${account.id}">Save</button>
      </article>
    `).join("");
    const pending = await request("/admin/social-verifications?status=pending_verification");
    $("#social-pending").innerHTML = pending.items.map((item) => `
      <article class="list-item">
        <h3>${item.platform} · ${item.username ? "@" + item.username : "User " + item.user_id}</h3>
        <p class="meta">Submitted ${item.submitted_at || "—"}</p>
        <div class="btn-row">
          <button type="button" class="btn btn-primary" data-review="${item.id}" data-decision="approve">Approve</button>
          <button type="button" class="btn btn-danger" data-review="${item.id}" data-decision="reject">Reject</button>
        </div>
      </article>
    `).join("") || "<p class='muted'>No pending verifications.</p>";
  }

  async function loadTransactions(event) {
    if (event) event.preventDefault();
    const query = new URLSearchParams({ limit: "50" });
    const search = $("#tx-search").value.trim();
    const type = $("#tx-type").value.trim();
    if (search) query.set("search", search);
    if (type) query.set("tx_type", type);
    const data = await request(`/admin/transactions?${query}`);
    $("#tx-list").innerHTML = data.items.map((tx) => `
      <article class="list-item">
        <h3>${tx.tx_type} <span class="status">${tx.amount}</span></h3>
        <p class="meta">#${tx.id} · user ${tx.username || tx.user_id} · ${tx.created_at || ""}</p>
        <p class="muted">${tx.description}</p>
      </article>
    `).join("") || "<p class='muted'>No transactions found.</p>";
  }

  async function exportCsv() {
    const query = new URLSearchParams();
    const search = $("#tx-search").value.trim();
    const type = $("#tx-type").value.trim();
    if (search) query.set("search", search);
    if (type) query.set("tx_type", type);
    const res = await request(`/admin/transactions/export?${query}`, { raw: true });
    if (!res.ok) throw new Error("Export failed");
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "kryvex-transactions.csv";
    link.click();
    URL.revokeObjectURL(url);
    toast("CSV export started.", "success");
  }

  async function loadAudit() {
    const data = await request("/admin/audit-logs?limit=50");
    $("#audit-list").innerHTML = data.items.map((row) => `
      <article class="list-item">
        <h3>${row.action}</h3>
        <p class="meta">${row.admin_username} · ${row.target_type} ${row.target_id || ""} · ${row.created_at || ""}</p>
      </article>
    `).join("") || "<p class='muted'>No audit events yet.</p>";
  }

  const loaders = {
    analytics: loadAnalytics,
    users: loadUsers,
    game: async () => { await loadSettings(); await loadTasks(); },
    social: loadSocial,
    boss: loadBosses,
    transactions: loadTransactions,
    audit: loadAudit,
  };

  function showTab(name) {
    $$(".nav-tab").forEach((btn) => btn.classList.toggle("is-active", btn.dataset.tab === name));
    $$(".panel").forEach((panel) => {
      const on = panel.dataset.panel === name;
      panel.hidden = !on;
      panel.classList.toggle("is-active", on);
    });
    const loader = loaders[name];
    if (loader) loader().catch((err) => toast(err.message, "error"));
  }

  async function handleLogin(event) {
    event.preventDefault();
    const error = $("#login-error");
    error.hidden = true;
    try {
      const body = await request("/admin/login", {
        method: "POST",
        body: {
          username: $("#login-username").value.trim(),
          password: $("#login-password").value,
        },
      });
      setToken(body.access_token);
      showDashboard(true);
      showTab("analytics");
    } catch (err) {
      error.hidden = false;
      error.textContent = err.message || "Sign in failed.";
    }
  }

  function logout() {
    setToken("");
    showDashboard(false);
  }

  document.addEventListener("click", async (event) => {
    const tab = event.target.closest("[data-tab]");
    if (tab) return showTab(tab.dataset.tab);
    const openUserBtn = event.target.closest("[data-open-user]");
    if (openUserBtn) return openUser(openUserBtn.dataset.openUser).catch((err) => toast(err.message, "error"));
    const statusBtn = event.target.closest("[data-user-status]");
    if (statusBtn) {
      return changeUserStatus(statusBtn.dataset.userStatus, statusBtn.dataset.status).catch((err) => toast(err.message, "error"));
    }
    const toggle = event.target.closest("[data-toggle-task]");
    if (toggle) {
      return request(`/admin/tasks/${toggle.dataset.toggleTask}`, {
        method: "PATCH",
        body: { is_active: toggle.dataset.active !== "true" },
      }).then(loadTasks).catch((err) => toast(err.message, "error"));
    }
    const saveSocial = event.target.closest("[data-save-social]");
    if (saveSocial) {
      const id = saveSocial.dataset.saveSocial;
      const url = document.querySelector(`[data-social-url="${id}"]`).value.trim();
      const reward = Number(document.querySelector(`[data-social-reward="${id}"]`).value);
      return request(`/admin/social-accounts/${id}`, {
        method: "PATCH",
        body: { account_url: url || null, reward_points: reward },
      }).then(() => { toast("Social account saved.", "success"); return loadSocial(); })
        .catch((err) => toast(err.message, "error"));
    }
    const review = event.target.closest("[data-review]");
    if (review) {
      const reason = review.dataset.decision === "reject" ? (window.prompt("Rejection reason?", "Not verified") || "Not verified") : undefined;
      return request(`/admin/social-verifications/${review.dataset.review}/review`, {
        method: "POST",
        body: { decision: review.dataset.decision, reason },
      }).then(() => { toast("Review saved.", "success"); return loadSocial(); })
        .catch((err) => toast(err.message, "error"));
    }
  });

  /* ------------------------------ Boss Battle ------------------------------ */

  const BOSS_RULE_FIELDS = [
    "attack_damage_min", "attack_damage_max", "max_attack_energy", "energy_per_attack",
    "energy_regen_seconds", "attack_cooldown_seconds", "participation_reward",
    "min_damage_for_participation", "rank_1_reward", "rank_2_reward", "rank_3_reward", "rank_4_to_10_reward",
  ];
  let bossPresets = [];
  let selectedBossId = null;
  let bossSubview = "participants";

  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function bossImg(url) {
    if (typeof url === "string" && (/^\/assets\/[a-z0-9\-/]+\.(svg|png|jpe?g|webp)$/i.test(url) || /^\/api\/v1\/boss\/images\/\d+$/.test(url))) {
      return url.startsWith("/api/") ? `${apiBase()}${url}` : url;
    }
    return "/assets/kryvex-boss.svg";
  }

  function toLocalInput(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function fmtDate(iso) {
    return iso ? new Date(iso).toLocaleString() : "—";
  }

  function fillPresetSelect(select, current) {
    if (!select) return;
    select.innerHTML = bossPresets.map((p) => `<option value="${esc(p.key)}" ${p.url === current ? "selected" : ""}>${esc(p.name)}</option>`).join("");
  }

  function ruleValues(form) {
    const body = {};
    BOSS_RULE_FIELDS.forEach((name) => {
      if (form[name] && form[name].value !== "") body[name] = Number(form[name].value);
    });
    return body;
  }

  async function loadBosses() {
    const data = await request("/admin/bosses");
    bossPresets = data.presets || [];
    fillPresetSelect(document.querySelector("[data-testid='boss-create-preset']"));
    fillPresetSelect($("#boss-preset-select"));
    $("#boss-list").innerHTML = data.items.map((b) => `
      <article class="list-item boss-item" data-testid="boss-item-${b.id}">
        <div class="boss-item-head">
          <img src="${esc(bossImg(b.image_url))}" alt="" width="44" height="44" />
          <div>
            <h3>${esc(b.name)} <span class="status boss-status-${esc(b.status)}">${esc(b.status)}</span></h3>
            <p class="meta">HP ${formatInt(b.current_hp)} / ${formatInt(b.total_hp)} · ${formatInt(b.total_participants)} players · ${formatInt(b.total_damage)} dmg</p>
            <p class="meta">${fmtDate(b.start_time)} → ${fmtDate(b.end_time)}</p>
            <p class="meta">Rewards: ${b.reward_status.credited} credited · ${b.reward_status.pending} pending · ${b.reward_status.failed} failed</p>
          </div>
        </div>
        <div class="btn-row">
          <button type="button" class="btn btn-secondary" data-boss-manage="${b.id}">Manage</button>
          ${b.status === "upcoming" ? `<button type="button" class="btn btn-primary" data-boss-start="${b.id}">Start</button>` : ""}
          ${b.status === "active" || b.status === "upcoming" ? `<button type="button" class="btn btn-danger" data-boss-stop="${b.id}">Stop</button>` : ""}
        </div>
      </article>
    `).join("") || "<p class='muted'>No Boss battles yet. Create one below.</p>";
    if (selectedBossId) await openBoss(selectedBossId);
  }

  async function openBoss(bossId) {
    selectedBossId = Number(bossId);
    const b = await request(`/admin/bosses/${selectedBossId}`);
    $("#boss-detail-card").hidden = false;
    $("#boss-detail-name").textContent = `${b.name} (#${b.id})`;
    $("#boss-detail-img").src = bossImg(b.image_url);
    $("#boss-detail-stats").innerHTML = `Status <strong>${esc(b.status)}</strong> · HP ${formatInt(b.current_hp)} / ${formatInt(b.total_hp)} (${b.hp_percent}%)<br/>
      ${formatInt(b.total_participants)} participants · ${formatInt(b.total_attacks)} attacks · ${formatInt(b.total_damage)} damage<br/>
      Rewards distributed: ${b.rewards_distributed_at ? fmtDate(b.rewards_distributed_at) : "no"}`;
    fillPresetSelect($("#boss-preset-select"), b.image_url);
    const form = $("#boss-edit-form");
    form.name.value = b.name;
    form.description.value = b.description || "";
    form.total_hp.value = b.total_hp;
    form.end_time.value = toLocalInput(b.end_time);
    BOSS_RULE_FIELDS.forEach((name) => { if (form[name]) form[name].value = b[name]; });
    const ended = ["defeated", "expired", "stopped"].includes(b.status);
    [...form.elements].forEach((el) => {
      if (el.name && !["name", "description"].includes(el.name)) el.disabled = ended;
    });
    await loadBossSubview(b);
  }

  async function loadBossSubview(bossDetail) {
    if (!selectedBossId) return;
    $$("[data-boss-view]").forEach((btn) => btn.classList.toggle("is-active", btn.dataset.bossView === bossSubview));
    const host = $("#boss-subview");
    if (bossSubview === "participants") {
      const data = await request(`/admin/bosses/${selectedBossId}/participants`);
      host.innerHTML = data.items.map((p) => `
        <article class="list-item"><h3>${p.rank ? `#${p.rank}` : "—"} ${esc(p.display_name)} <span class="status">${formatInt(p.total_damage)} dmg</span></h3>
        <p class="meta">${formatInt(p.attack_count)} attacks · energy ${p.current_energy} · user ${p.user_id} · last ${fmtDate(p.last_attack_at)}</p></article>`).join("")
        || "<p class='muted'>No participants yet.</p>";
    } else if (bossSubview === "attacks") {
      const data = await request(`/admin/bosses/${selectedBossId}/attacks`);
      host.innerHTML = data.items.map((a) => `
        <article class="list-item"><h3>${esc(a.display_name)} <span class="status">-${formatInt(a.damage_dealt)}</span>${a.is_killing_blow ? " ☠️ killing blow" : ""}</h3>
        <p class="meta">HP ${formatInt(a.boss_hp_before)} → ${formatInt(a.boss_hp_after)} · ${fmtDate(a.created_at)}</p></article>`).join("")
        || "<p class='muted'>No attacks yet.</p>";
    } else if (bossSubview === "rewards") {
      const data = await request(`/admin/bosses/${selectedBossId}/rewards`);
      const s = data.summary;
      host.innerHTML = `<p class="meta">Status ${esc(data.status)} · ${s.credited} credited (${formatInt(s.credited_amount)} pts) · ${s.pending} pending · ${s.failed} failed</p>
        ${data.status === "defeated" ? `<button type="button" class="btn btn-secondary" data-boss-retry="${selectedBossId}" data-testid="boss-retry">Retry pending / failed payouts</button>` : "<p class='muted'>Rewards are only paid when a Boss is defeated.</p>"}
        ${data.items.map((r) => `<article class="list-item"><h3>${esc(r.display_name)} <span class="status">${formatInt(r.amount)} pts</span></h3>
          <p class="meta">${r.reward_type === "participation" ? "Participation" : `Rank #${r.rank_position}`} · ${esc(r.status)} · attempts ${r.attempts}${r.transaction_id ? ` · tx ${r.transaction_id}` : ""}${r.error_message ? ` · ${esc(r.error_message)}` : ""}</p></article>`).join("")}`;
    } else {
      const detail = bossDetail || await request(`/admin/bosses/${selectedBossId}`);
      host.innerHTML = (detail.events || []).map((e) => `
        <article class="list-item"><h3>${esc(e.event_type)} <span class="status">${esc(e.actor_type)}</span></h3>
        <p class="meta">${fmtDate(e.created_at)} · ${esc(JSON.stringify(e.details)).slice(0, 240)}</p></article>`).join("")
        || "<p class='muted'>No events.</p>";
    }
  }

  async function createBoss(event) {
    event.preventDefault();
    const form = event.target;
    const preset = bossPresets.find((p) => p.key === form.image_preset.value);
    const body = {
      name: form.name.value.trim(),
      description: form.description.value.trim() || null,
      total_hp: Number(form.total_hp.value),
      duration_hours: Number(form.duration_hours.value),
      image_url: preset ? preset.url : undefined,
      start_now: form.start_mode.value === "now",
      ...ruleValues(form),
    };
    if (!body.start_now) {
      if (!form.start_time.value) throw new Error("Choose a start time for a scheduled Boss.");
      body.start_time = new Date(form.start_time.value).toISOString();
    }
    const created = await request("/admin/bosses", { method: "POST", body });
    toast(`Boss "${created.name}" created (${created.status}).`, "success");
    form.reset();
    form.querySelector("[data-boss-schedule]").hidden = true;
    selectedBossId = created.id;
    await loadBosses();
  }

  async function saveBoss(event) {
    event.preventDefault();
    if (!selectedBossId) return;
    const form = event.target;
    const body = { name: form.name.value.trim(), description: form.description.value.trim() || null };
    if (!form.total_hp.disabled) {
      body.total_hp = Number(form.total_hp.value);
      if (form.end_time.value) body.end_time = new Date(form.end_time.value).toISOString();
      Object.assign(body, ruleValues(form));
    }
    await request(`/admin/bosses/${selectedBossId}`, { method: "PATCH", body });
    toast("Boss updated.", "success");
    await loadBosses();
  }

  async function uploadBossImage(file) {
    if (!file || !selectedBossId) return;
    if (file.size > 1_000_000) throw new Error("Image must be 1 MB or smaller.");
    const dataUrl = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(new Error("Could not read the image."));
      reader.readAsDataURL(file);
    });
    await request(`/admin/bosses/${selectedBossId}/image`, {
      method: "POST",
      body: { data_base64: String(dataUrl), filename: file.name.slice(0, 120) },
    });
    toast("Boss image uploaded.", "success");
    await loadBosses();
  }

  document.addEventListener("click", (event) => {
    const manage = event.target.closest("[data-boss-manage]");
    if (manage) {
      openBoss(manage.dataset.bossManage)
        .then(() => $("#boss-detail-card").scrollIntoView({ behavior: "smooth", block: "start" }))
        .catch((err) => toast(err.message, "error"));
      return;
    }
    const start = event.target.closest("[data-boss-start]");
    if (start) {
      request(`/admin/bosses/${start.dataset.bossStart}/start`, { method: "POST", body: {} })
        .then(() => { toast("Boss battle started.", "success"); return loadBosses(); })
        .catch((err) => toast(err.message, "error"));
      return;
    }
    const stop = event.target.closest("[data-boss-stop]");
    if (stop) {
      if (!window.confirm("Stop this battle? No defeat rewards are paid for a stopped Boss.")) return;
      request(`/admin/bosses/${stop.dataset.bossStop}/stop`, { method: "POST", body: {} })
        .then(() => { toast("Boss battle stopped.", "success"); return loadBosses(); })
        .catch((err) => toast(err.message, "error"));
      return;
    }
    const retry = event.target.closest("[data-boss-retry]");
    if (retry) {
      request(`/admin/bosses/${retry.dataset.bossRetry}/rewards/retry`, { method: "POST", body: {} })
        .then((r) => { toast(`Retry done: ${r.credited_now} credited now, ${r.failed} failed.`, "success"); return loadBosses(); })
        .catch((err) => toast(err.message, "error"));
      return;
    }
    const view = event.target.closest("[data-boss-view]");
    if (view) {
      bossSubview = view.dataset.bossView;
      loadBossSubview().catch((err) => toast(err.message, "error"));
    }
  });

  $("#boss-create-form").addEventListener("submit", (event) => createBoss(event).catch((err) => toast(err.message, "error")));
  $("#boss-edit-form").addEventListener("submit", (event) => saveBoss(event).catch((err) => toast(err.message, "error")));
  $("#boss-create-form").start_mode.addEventListener("change", (event) => {
    event.target.form.querySelector("[data-boss-schedule]").hidden = event.target.value !== "schedule";
  });
  $("#boss-preset-apply").addEventListener("click", () => {
    if (!selectedBossId) return;
    request(`/admin/bosses/${selectedBossId}/image`, { method: "POST", body: { preset: $("#boss-preset-select").value } })
      .then(() => { toast("Boss image updated.", "success"); return loadBosses(); })
      .catch((err) => toast(err.message, "error"));
  });
  $("#boss-image-file").addEventListener("change", (event) => {
    uploadBossImage(event.target.files[0]).catch((err) => toast(err.message, "error")).finally(() => { event.target.value = ""; });
  });

  $("#login-form").addEventListener("submit", handleLogin);
  $("#logout-btn").addEventListener("click", logout);
  $("#user-search-form").addEventListener("submit", (event) => loadUsers(event).catch((err) => toast(err.message, "error")));
  $("#settings-form").addEventListener("submit", (event) => saveSettings(event).catch((err) => toast(err.message, "error")));
  $("#task-create-form").addEventListener("submit", (event) => createTask(event).catch((err) => toast(err.message, "error")));
  $("#tx-search-form").addEventListener("submit", (event) => loadTransactions(event).catch((err) => toast(err.message, "error")));
  $("#tx-export").addEventListener("click", () => exportCsv().catch((err) => toast(err.message, "error")));

  if (token()) {
    showDashboard(true);
    showTab("analytics");
  }
})();
