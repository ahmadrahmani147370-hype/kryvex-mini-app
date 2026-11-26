/**
 * KRYVEX Phase 1 — Telegram Mini Apps SDK wrapper.
 *
 * Security rule: initData (the raw signed query string) is the only value that
 * will be sent to the backend as an authentication header in Phase 4.
 * Telegram.WebApp.initDataUnsafe is a client-side convenience object. It is
 * NEVER treated as proof of identity and must not be sent as a trusted credential.
 */
const THEME_BG = "#090714";
const THEME_HEADER = "#090714";

export function getWebApp() {
  return window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
}

export function isRunningInsideTelegram() {
  const wa = getWebApp();
  return Boolean(wa && typeof wa.initData === "string" && wa.initData.length > 0);
}

/**
 * Prepare the Mini App viewport and theme. Safe to call outside Telegram
 * (local browser preview) — it becomes a no-op if the SDK is missing.
 */
export function initTelegram() {
  const wa = getWebApp();

  if (!wa) {
    return {
      available: false,
      inTelegram: false,
      initData: "",
      displayUser: null,
    };
  }

  try {
    if (typeof wa.ready === "function") wa.ready();
  } catch (err) {
    console.warn("Telegram.WebApp.ready() failed", err);
  }

  try {
    if (typeof wa.expand === "function") wa.expand();
  } catch (err) {
    console.warn("Telegram.WebApp.expand() failed", err);
  }

  try {
    if (typeof wa.setHeaderColor === "function") wa.setHeaderColor(THEME_HEADER);
    if (typeof wa.setBackgroundColor === "function") wa.setBackgroundColor(THEME_BG);
  } catch {
    /* older clients may not support theme setters */
  }

  try {
    if (typeof wa.disableVerticalSwipes === "function") wa.disableVerticalSwipes();
  } catch {
    /* optional */
  }

  const initData = typeof wa.initData === "string" ? wa.initData : "";

  // Display-only hint. NEVER use this as authentication proof.
  const unsafeUser =
    wa.initDataUnsafe && wa.initDataUnsafe.user ? wa.initDataUnsafe.user : null;

  return {
    available: true,
    inTelegram: initData.length > 0,
    initData,
    displayUser: unsafeUser
      ? {
          id: unsafeUser.id ?? null,
          username: unsafeUser.username ?? null,
          firstName: unsafeUser.first_name ?? null,
          source: "initDataUnsafe-display-only",
        }
      : null,
  };
}

/**
 * Returns the raw initData string for the future Authorization header
 * (for example: `Authorization: tma <initData>`). Empty outside Telegram.
 */
export function getInitDataForAuthHeader() {
  const wa = getWebApp();
  if (!wa || typeof wa.initData !== "string") return "";
  return wa.initData;
}

export function haptic(kind = "impact") {
  const wa = getWebApp();
  const feedback = wa && wa.HapticFeedback;
  if (!feedback) return;
  try {
    if (kind === "success" && typeof feedback.notificationOccurred === "function") {
      feedback.notificationOccurred("success");
      return;
    }
    if (kind === "warning" && typeof feedback.notificationOccurred === "function") {
      feedback.notificationOccurred("warning");
      return;
    }
    if (kind === "error" && typeof feedback.notificationOccurred === "function") {
      feedback.notificationOccurred("error");
      return;
    }
    if (typeof feedback.impactOccurred === "function") {
      feedback.impactOccurred(kind === "light" ? "light" : "medium");
    }
  } catch {
    /* haptics are best-effort */
  }
}


/**
 * Optional Mini App start_param from the Telegram SDK (display / helper only).
 * The backend prefers the signed initData start_param when present.
 */
export function getStartParam() {
  const wa = getWebApp();
  if (!wa || !wa.initDataUnsafe) return "";
  const value = wa.initDataUnsafe.start_param;
  return typeof value === "string" ? value : "";
}
