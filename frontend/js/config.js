/**
 * KRYVEX Phase 1 — centralized frontend configuration.
 * Official social account URLs are intentionally null until the owner provides them.
 * Do not invent YouTube, X, TikTok, or Telegram links or usernames.
 */
export const CONFIG = Object.freeze({
  API_BASE_URL: null,
  TAP_REWARD: 1,
  DAILY_TAP_LIMIT: 1000,
  HOURLY_EARN_RATE: 100,
  MAX_EARN_HOURS: 8,
  DAILY_CHECKIN_REWARD: 500,
  REFERRAL_REWARD: 2000,
  PROPOSED_TOTAL_SUPPLY: "1,000,000,000 KRYVEX",
  PREVIEW_LABEL: "Phase 1 Preview — Backend connects in Phase 4",
  STORAGE_KEY: "kryvex.phase1.preview.v1",
  /** Soft client-side tap interval (ms). Not a substitute for server validation in Phase 5. */
  TAP_MIN_INTERVAL_MS: 80,
});

export const SOCIAL_ACCOUNTS = Object.freeze({
  youtube: Object.freeze({
    id: "youtube",
    platform: "YouTube",
    name: "KRYVEX Bot",
    url: null,
    actionLabel: "Subscribe",
    reward: 1000,
    policy:
      "Opening a link is not proof of a follow or subscribe. Automatic verification depends on permitted platform APIs or manual review in Phase 8.",
  }),
  x: Object.freeze({
    id: "x",
    platform: "X (Twitter)",
    name: "KRYVEX Bot",
    url: null,
    actionLabel: "Follow",
    reward: 1000,
    policy:
      "Opening a link is not proof of a follow or subscribe. Automatic verification depends on permitted platform APIs or manual review in Phase 8.",
  }),
  tiktok: Object.freeze({
    id: "tiktok",
    platform: "TikTok",
    name: "KRYVEX Bot",
    url: null,
    actionLabel: "Follow",
    reward: 1000,
    policy:
      "Opening a link is not proof of a follow or subscribe. Automatic verification depends on permitted platform APIs or manual review in Phase 8.",
  }),
  telegram: Object.freeze({
    id: "telegram",
    platform: "Telegram",
    name: "KRYVEX Bot",
    url: null,
    actionLabel: "Start Bot",
    reward: 1500,
    policy:
      "Telegram tasks are verified through official bot interaction in Phase 8 and Phase 12. A Start tap is not proof of completion.",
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

export const SOCIAL_CLAIM_BLOCKED_MESSAGE =
  "Social task rewards are awarded only after official verification in Phase 8. Status was not changed and no points were added.";

export const TOKEN_DISCLAIMER =
  "Proposed future total supply: 1,000,000,000 KRYVEX. Game points are off-chain, separate from cryptocurrency, and have no guaranteed monetary value.";
