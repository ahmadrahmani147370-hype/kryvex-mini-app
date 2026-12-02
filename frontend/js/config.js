/**
 * KRYVEX frontend configuration.
 *
 * Official social account URLs were provided by the owner and are wired here
 * exactly. The Telegram bot username is still not invented.
 */
export const OFFICIAL_SOCIAL_URLS = Object.freeze({
  youtube: "https://youtube.com/@kryvexbot",
  x: "https://x.com/KRYVEXBOTBOT",
  tiktok: "https://www.tiktok.com/@kryvexbot",
  telegram: "https://t.me/KRYVEX147",
});

export const CONFIG = {
  API_BASE_URL: null,
  TAP_REWARD: 1,
  DAILY_TAP_LIMIT: null,
  TAP_COOLDOWN_MS: 0,
  MAX_TAPS_PER_MINUTE: 1000,
  /** Energy-based tapping (backend-configurable; these are the published defaults). */
  MAX_ENERGY: 1000,
  ENERGY_PER_TAP: 1,
  ENERGY_REGEN_SECONDS: 3,
  TAPPING_ENABLED: true,
  HOURLY_EARN_RATE: 100,
  MAX_EARN_HOURS: 8,
  DAILY_CHECKIN_REWARD: 500,
  REFERRAL_REWARD: 2000,
  PROPOSED_TOTAL_SUPPLY: "1,000,000,000 KRYVEX",
  PREVIEW_LABEL: "Preview mode — open KRYVEX in Telegram to play live",
  STORAGE_KEY: "kryvex.phase1.preview.v1",
  /** No client-side tap lock: taps are limited by energy (and any admin cooldown). */
  TAP_MIN_INTERVAL_MS: 0,
};

export function getExplicitApiBaseUrl() {
  if (typeof window === "undefined") return null;
  if (typeof window.KRYVEX_API_BASE_URL === "string" && window.KRYVEX_API_BASE_URL.trim()) {
    return window.KRYVEX_API_BASE_URL.trim().replace(/\/$/, "");
  }
  const params = new URLSearchParams(window.location.search);
  const fromQuery = params.get("api");
  if (fromQuery && fromQuery.trim()) {
    return fromQuery.trim().replace(/\/$/, "");
  }
  return null;
}

export function resolveLiveApiBaseUrl(hasInitData) {
  const explicit = getExplicitApiBaseUrl();
  if (explicit !== null) return explicit;
  if (
    hasInitData &&
    typeof window !== "undefined" &&
    /^https?:$/.test(window.location.protocol)
  ) {
    return "";
  }
  return null;
}

export const SOCIAL_ACCOUNTS = Object.freeze({
  youtube: Object.freeze({
    id: "youtube",
    platform: "YouTube",
    name: "KRYVEX Bot",
    url: OFFICIAL_SOCIAL_URLS.youtube,
    actionLabel: "Subscribe",
    reward: 1000,
    policy:
      "Opening a link is not proof of a follow or subscribe. Automatic verification depends on permitted platform APIs or manual review.",
  }),
  x: Object.freeze({
    id: "x",
    platform: "X (Twitter)",
    name: "KRYVEX Bot",
    url: OFFICIAL_SOCIAL_URLS.x,
    actionLabel: "Follow",
    reward: 1000,
    policy:
      "Opening a link is not proof of a follow or subscribe. Automatic verification depends on permitted platform APIs or manual review.",
  }),
  tiktok: Object.freeze({
    id: "tiktok",
    platform: "TikTok",
    name: "KRYVEX Bot",
    url: OFFICIAL_SOCIAL_URLS.tiktok,
    actionLabel: "Follow",
    reward: 1000,
    policy:
      "Opening a link is not proof of a follow or subscribe. Automatic verification depends on permitted platform APIs or manual review.",
  }),
  telegram: Object.freeze({
    id: "telegram",
    platform: "Telegram",
    name: "KRYVEX Bot",
    url: OFFICIAL_SOCIAL_URLS.telegram,
    actionLabel: "Start Bot",
    reward: 1500,
    policy:
      "Telegram tasks are verified through official bot interaction. Opening this link is not proof of completion.",
  }),
});

export const DAILY_TASKS = Object.freeze([
  Object.freeze({
    id: "daily_login",
    title: "Daily Login",
    description: "Open KRYVEX today and claim your login reward.",
    reward: 500,
  }),
  Object.freeze({
    id: "play_the_game",
    title: "Play the Game",
    description: "Record at least one valid tap today, then claim this mission.",
    reward: 750,
  }),
  Object.freeze({
    id: "complete_missions",
    title: "Complete Available Missions",
    description: "Finish Daily Login and Play the Game, then claim this bonus.",
    reward: 1000,
  }),
]);

export const SOCIAL_STATUS = Object.freeze({
  NOT_STARTED: "not_started",
  PENDING: "pending",
  VERIFIED: "verified",
  REJECTED: "rejected",
  UNAVAILABLE: "unavailable",
});

export const SOCIAL_STATUS_LABELS = Object.freeze({
  not_started: "Not started",
  pending: "Pending verification",
  verified: "Verified",
  rejected: "Rejected",
  unavailable: "Unavailable for automatic verification",
});

export const TX_TYPE = Object.freeze({
  TAP: "tap",
  CHECKIN: "checkin",
  EARNING_COLLECT: "earning_collect",
  DAILY_TASK: "daily_task",
});

export const MISSING_SOCIAL_LINK_MESSAGE =
  "Official KRYVEX link will be added once configured";

export const SOCIAL_OPEN_MESSAGE =
  "Opening the official KRYVEX page is not proof of a follow or subscribe. Claim stays locked until official verification.";

export const SOCIAL_CLAIM_BLOCKED_MESSAGE =
  "Social task rewards are awarded only after official verification. Status was not changed and no points were added.";

export const TOKEN_DISCLAIMER =
  "Proposed future total supply: 1,000,000,000 KRYVEX. Game points are off-chain, separate from cryptocurrency, and have no guaranteed monetary value.";
