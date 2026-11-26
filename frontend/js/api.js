/**
 * KRYVEX Phase 1 — REST client interface for the future FastAPI backend.
 *
 * Phase 1 runs in Local Preview Mode because CONFIG.API_BASE_URL is null.
 * Nothing in this module fabricates server responses. Callers must use
 * isBackendConnected() and keep preview data clearly labeled.
 */
import { CONFIG } from "./config.js";
import { getInitDataForAuthHeader } from "./telegram.js";

export function isBackendConnected() {
  return typeof CONFIG.API_BASE_URL === "string" && CONFIG.API_BASE_URL.length > 0;
}

export function getApiBaseUrl() {
  return isBackendConnected() ? CONFIG.API_BASE_URL : null;
}

function previewError(path) {
  const err = new Error(
    `Backend not connected (Phase 1 Local Preview Mode). Endpoint ${path} is reserved for Phase 4+.`,
  );
  err.code = "PREVIEW_MODE";
  err.path = path;
  return err;
}

async function request(path, { method = "GET", body = undefined } = {}) {
  if (!isBackendConnected()) {
    throw previewError(path);
  }

  const headers = {
    Accept: "application/json",
  };

  // Phase 4 will send the raw Telegram initData. initDataUnsafe is never attached.
  const initData = getInitDataForAuthHeader();
  if (initData) {
    headers.Authorization = `tma ${initData}`;
  }

  const init = { method, headers };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }

  const url = `${CONFIG.API_BASE_URL}${path}`;
  const res = await fetch(url, init);
  const contentType = res.headers.get("content-type") || "";
  const payload = contentType.includes("application/json")
    ? await res.json()
    : await res.text();

  if (!res.ok) {
    const err = new Error(`Request to ${path} failed with ${res.status}`);
    err.status = res.status;
    err.payload = payload;
    throw err;
  }
  return payload;
}

/**
 * Endpoint wrappers matching the planned FastAPI surface.
 * These throw in Phase 1 (preview mode) and become live in Phase 4+.
 */
export const api = {
  authTelegram(initData) {
    return request("/auth/telegram", { method: "POST", body: { initData } });
  },
  tap(payload) {
    return request("/taps", { method: "POST", body: payload ?? {} });
  },
  startEarning() {
    return request("/earning/start", { method: "POST", body: {} });
  },
  collectEarning() {
    return request("/earning/collect", { method: "POST", body: {} });
  },
  checkin() {
    return request("/checkin", { method: "POST", body: {} });
  },
  getTasks() {
    return request("/tasks");
  },
  claimTask(taskId) {
    return request("/tasks", { method: "POST", body: { taskId } });
  },
  getSocialTasks() {
    return request("/social-tasks");
  },
  claimSocialTask(platform) {
    return request("/social-tasks", { method: "POST", body: { platform } });
  },
  getReferrals() {
    return request("/referrals");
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
};

export default api;
