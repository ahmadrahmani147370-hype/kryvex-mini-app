/**
 * KRYVEX REST client for the FastAPI backend.
 *
 * Local Preview Mode stays active when no API base is configured or when
 * Telegram initData is missing. Live mode authenticates with
 * POST /api/v1/auth/telegram and then sends a Bearer JWT.
 */
import { resolveLiveApiBaseUrl } from "./config.js";
import { getInitDataForAuthHeader, getStartParam } from "./telegram.js";

let apiBaseUrl = null;
let accessToken = null;

export function configureApi({ baseUrl, token } = {}) {
  if (baseUrl !== undefined) apiBaseUrl = baseUrl;
  if (token !== undefined) accessToken = token;
}

export function isBackendConnected() {
  return apiBaseUrl !== null;
}

export function getApiBaseUrl() {
  return isBackendConnected() ? apiBaseUrl : null;
}

function previewError(path) {
  const err = new Error(
    `Backend not connected (Local Preview Mode). Endpoint ${path} is reserved for the live API.`,
  );
  err.code = "PREVIEW_MODE";
  err.path = path;
  return err;
}

async function request(path, { method = "GET", body = undefined, auth = true, timeoutMs = 0 } = {}) {
  if (!isBackendConnected()) {
    throw previewError(path);
  }

  const headers = { Accept: "application/json" };
  if (auth && accessToken) {
    headers.Authorization = `Bearer ${accessToken}`;
  }
  const init = { method, headers };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }

  const prefix = `${apiBaseUrl}/api/v1`;
  let timer = null;
  if (timeoutMs > 0 && typeof AbortController === "function") {
    const controller = new AbortController();
    init.signal = controller.signal;
    timer = setTimeout(() => controller.abort(), timeoutMs);
  }
  let res;
  try {
    res = await fetch(`${prefix}${path}`, init);
  } catch (cause) {
    if (timer) clearTimeout(timer);
    // Network failure / timeout: the server outcome is unknown (no status).
    const err = new Error("Network error — check your connection.");
    err.status = null;
    err.code = "network_error";
    err.cause = cause;
    throw err;
  }
  if (timer) clearTimeout(timer);
  const contentType = res.headers.get("content-type") || "";
  const payload = contentType.includes("application/json") ? await res.json() : await res.text();
  if (!res.ok) {
    const detail = payload && payload.detail ? payload.detail : `Request to ${path} failed with ${res.status}`;
    let message = `Request to ${path} failed with ${res.status}`;
    if (typeof detail === "string") message = detail;
    else if (detail && typeof detail === "object" && typeof detail.message === "string") message = detail.message;
    const err = new Error(message);
    err.status = res.status;
    err.payload = payload;
    err.code = detail && typeof detail === "object" ? detail.code || null : null;
    err.detail = detail;
    const retryAfter = Number(res.headers.get("retry-after"));
    err.retryAfterMs = Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter * 1000 : null;
    const preciseMs = Number(res.headers.get("x-retry-after-ms"));
    err.retryAfterPreciseMs = Number.isFinite(preciseMs) && preciseMs >= 0 ? preciseMs : null;
    throw err;
  }
  return payload;
}

export const api = {
  authTelegram(initData, startParam) {
    const body = { init_data: initData };
    if (startParam) body.start_param = startParam;
    return request("/auth/telegram", { method: "POST", body, auth: false });
  },
  me() {
    return request("/auth/me");
  },
  publicConfig() {
    return request("/config/public", { auth: false });
  },
  tapStatus() {
    return request("/taps/status");
  },
  tap(payload) {
    // One tap per request; a hung request is aborted so it is retried with the same id.
    return request("/taps", { method: "POST", body: payload ?? {}, timeoutMs: 15000 });
  },
  earningStatus() {
    return request("/earning/status");
  },
  startEarning() {
    return request("/earning/start", { method: "POST", body: {} });
  },
  collectEarning() {
    return request("/earning/collect", { method: "POST", body: {} });
  },
  checkinStatus() {
    return request("/checkin/status");
  },
  checkin() {
    return request("/checkin", { method: "POST", body: {} });
  },
  getTasks() {
    return request("/tasks");
  },
  claimTask(taskId) {
    return request(`/tasks/${taskId}/claim`, { method: "POST", body: {} });
  },
  getSocialTasks() {
    return request("/social-tasks");
  },
  submitSocialTask(platform, payload) {
    return request(`/social-tasks/${platform}/submit`, { method: "POST", body: payload ?? {} });
  },
  claimSocialTask(platform) {
    return request(`/social-tasks/${platform}/claim`, { method: "POST", body: {} });
  },
  getReferrals() {
    return request("/referrals");
  },
  evaluateReferrals() {
    return request("/referrals/evaluate", { method: "POST", body: {} });
  },
  getLeaderboard(period) {
    const query = period ? `?period=${encodeURIComponent(period)}` : "";
    return request(`/leaderboard${query}`);
  },
  getProfile() {
    return request("/profile");
  },
  getTransactions() {
    return request("/transactions");
  },
  getAchievements() {
    return request("/achievements");
  },
  claimAchievement(code) {
    return request(`/achievements/${encodeURIComponent(code)}/claim`, { method: "POST", body: {} });
  },
  tonConfig() {
    return request("/ton/config", { auth: false });
  },
  tonOrders() {
    return request("/ton/orders");
  },
  createTonOrder(productCode) {
    return request("/ton/orders", { method: "POST", body: { product_code: productCode } });
  },
  verifyTonOrder(orderId) {
    return request(`/ton/orders/${encodeURIComponent(orderId)}/verify`, { method: "POST", body: {}, timeoutMs: 30000 });
  },
  baseUrl() {
    return apiBaseUrl || "";
  },
  bossCurrent() {
    return request("/boss/current");
  },
  bossAttack(bossId, idempotencyKey) {
    // Only an idempotency key is sent: damage, energy and rewards are computed by the server.
    const path = bossId ? `/boss/${encodeURIComponent(bossId)}/attack` : "/boss/attack";
    return request(path, { method: "POST", body: { idempotency_key: idempotencyKey } });
  },
  bossLeaderboard(bossId) {
    return request(`/boss/${encodeURIComponent(bossId)}/leaderboard`);
  },
  bossHistory() {
    return request("/boss/history");
  },
  claimBossRewards(bossId) {
    return request(`/boss/${encodeURIComponent(bossId)}/rewards/claim`, { method: "POST", body: {} });
  },
};

export async function connectLiveBackend() {
  const initData = getInitDataForAuthHeader();
  const base = resolveLiveApiBaseUrl(Boolean(initData));
  if (base === null || !initData) {
    return null;
  }
  configureApi({ baseUrl: base });
  const auth = await api.authTelegram(initData, getStartParam());
  configureApi({ token: auth.access_token });
  return auth;
}

export default api;
