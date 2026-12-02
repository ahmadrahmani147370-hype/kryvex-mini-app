"""Idempotent seed data for system settings, daily tasks, and social accounts.

Official KRYVEX social account URLs were provided by the owner and are stored
here exactly. The Telegram bot username stays NULL until it is provided.
Re-seeding fills NULL account_url values but never overwrites later admin edits.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from backend.db.models import Boss, BossEventHistory, SocialAccount, SystemSetting, Task
from backend.db.session import session_scope

# JSON-backed configuration used by later game phases. Values match the
# published product rules and do not invent extra promises.
DEFAULT_SYSTEM_SETTINGS: list[dict] = [
    {
        "key": "daily_tap_limit",
        "value": None,
        "description": (
            "Maximum valid taps a user can be rewarded for per calendar day. "
            "Null means unlimited; pace is limited by tap_cooldown_ms and "
            "max_taps_per_minute."
        ),
    },
    {
        "key": "tap_cooldown_ms",
        "value": 0,
        "description": (
            "Minimum interval between valid taps, in milliseconds. "
            "Default is 0 (no cooldown); tapping is limited by energy. "
            "Admins may set a positive value to enforce a cooldown."
        ),
    },
    {
        "key": "max_taps_per_minute",
        "value": 1000,
        "description": (
            "Maximum valid taps accepted in any rolling 60-second window. "
            "Default is 1000 so rapid tapping through the full energy pool is "
            "never falsely rate-limited while scripted spam is still capped."
        ),
    },
    {
        "key": "tap_reward_points",
        "value": 1,
        "description": "Points awarded for each valid tap.",
    },
    {
        "key": "max_energy",
        "value": 1000,
        "description": "Maximum tap energy a user can hold.",
    },
    {
        "key": "energy_per_tap",
        "value": 1,
        "description": "Energy consumed by each valid tap.",
    },
    {
        "key": "energy_regen_seconds",
        "value": 3,
        "description": "Seconds needed to regenerate 1 energy (server timestamps only).",
    },
    {
        "key": "tapping_enabled",
        "value": True,
        "description": "Global switch: when false, taps are rejected.",
    },
    {
        "key": "hourly_earning_rate",
        "value": 100,
        "description": "Base automatic earning rate in points per hour. Not CPU mining.",
    },
    {
        "key": "hourly_earning_max_hours",
        "value": 8,
        "description": "Maximum automatic earning session length in hours.",
    },
    {
        "key": "daily_checkin_points",
        "value": 500,
        "description": "Base points for a daily check-in (streak day 1).",
    },
    {
        "key": "checkin_streak_bonus_step",
        "value": 100,
        "description": "Extra check-in points per consecutive streak day after day 1.",
    },
    {
        "key": "checkin_streak_bonus_max_steps",
        "value": 5,
        "description": "Maximum number of streak bonus steps (5 = day 6 and later get +500).",
    },
    {
        "key": "checkin_weekly_bonus",
        "value": 1000,
        "description": "Extra check-in points on every 7th consecutive day (7, 14, 21, ...).",
    },
    {
        "key": "referral_reward_points",
        "value": 2000,
        "description": "Points awarded to the referrer when a referral qualifies.",
    },
    {
        "key": "referral_min_active_days",
        "value": 3,
        "description": "Distinct UTC active days required before a referral can qualify.",
    },
    {
        "key": "referral_min_taps",
        "value": 100,
        "description": "Minimum valid taps required to qualify when the referred user has no verified mission.",
    },
    {
        "key": "proposed_total_supply",
        "value": 1_000_000_000,
        "description": (
            "Proposed future token supply shown in the product. Game points are "
            "off-chain and have no guaranteed monetary value."
        ),
    },
    {
        "key": "points_have_monetary_value",
        "value": False,
        "description": "Game points are off-chain and have no guaranteed monetary value.",
    },
    {
        "key": "ton_integration_enabled",
        "value": False,
        "description": "TON integration is not included in KRYVEX.",
    },
    {
        "key": "airdrop_enabled",
        "value": False,
        "description": "No airdrop is enabled or promised.",
    },
]

DEFAULT_TASKS: list[dict] = [
    {
        "slug": "daily-login",
        "title": "Daily Login",
        "description": "Open KRYVEX and complete your daily login.",
        "category": "daily",
        "reward_points": 500,
        "is_repeatable_daily": True,
        "is_active": True,
        "sort_order": 10,
    },
    {
        "slug": "play-the-game",
        "title": "Play the Game",
        "description": "Earn points by tapping the official KRYVEX mascot.",
        "category": "daily",
        "reward_points": 500,
        "is_repeatable_daily": True,
        "is_active": True,
        "sort_order": 20,
    },
    {
        "slug": "complete-missions",
        "title": "Complete Available Missions",
        "description": "Finish the missions available to you today.",
        "category": "mission",
        "reward_points": 1000,
        "is_repeatable_daily": True,
        "is_active": True,
        "sort_order": 30,
    },
    {
        "slug": "daily-activity",
        "title": "Stay Active",
        "description": "Keep your KRYVEX activity going today.",
        "category": "daily",
        "reward_points": 2000,
        "is_repeatable_daily": True,
        "is_active": True,
        "sort_order": 40,
    },
]

# Official public account URLs provided by the owner. bot_username stays None
# until the official Telegram bot username is provided separately.
DEFAULT_SOCIAL_ACCOUNTS: list[dict] = [
    {
        "platform": "youtube",
        "account_name": "KRYVEX Bot",
        "account_url": "https://youtube.com/@kryvexbot",
        "bot_username": None,
        "reward_points": 1000,
        "verification_mode": "manual_review",
        "is_enabled": True,
    },
    {
        "platform": "x",
        "account_name": "KRYVEX Bot",
        "account_url": "https://x.com/KRYVEXBOTBOT",
        "bot_username": None,
        "reward_points": 1000,
        "verification_mode": "manual_review",
        "is_enabled": True,
    },
    {
        "platform": "tiktok",
        "account_name": "KRYVEX Bot",
        "account_url": "https://www.tiktok.com/@kryvexbot",
        "bot_username": None,
        "reward_points": 1000,
        "verification_mode": "manual_review",
        "is_enabled": True,
    },
    {
        "platform": "telegram",
        "account_name": "KRYVEX Bot",
        "account_url": "https://t.me/KRYVEX147",
        "bot_username": None,
        "reward_points": 1000,
        "verification_mode": "backend_bot_check",
        "is_enabled": True,
    },
]

OFFICIAL_SOCIAL_BY_PLATFORM = {item["platform"]: item for item in DEFAULT_SOCIAL_ACCOUNTS}

LEGACY_SOCIAL_VERIFICATION_MODES = {
    "youtube": "unavailable_for_auto_verification",
    "x": "unavailable_for_auto_verification",
    "tiktok": "unavailable_for_auto_verification",
}


def _fill_null_official_social_urls(session: Session) -> None:
    """Fill NULL account_url rows with official URLs.

    Existing non-NULL URLs (including later admin edits) are left untouched.
    Legacy YouTube / X / TikTok verification modes are upgraded to
    manual_review only while the URL is still being filled from NULL.
    """
    accounts = session.execute(select(SocialAccount)).scalars().all()
    for account in accounts:
        official = OFFICIAL_SOCIAL_BY_PLATFORM.get(account.platform)
        if official is None:
            continue
        if account.account_url is None and official.get("account_url"):
            account.account_url = official["account_url"]
            expected_legacy = LEGACY_SOCIAL_VERIFICATION_MODES.get(account.platform)
            if (
                expected_legacy is not None
                and account.verification_mode == expected_legacy
            ):
                account.verification_mode = official["verification_mode"]
    session.flush()


def seed_defaults(session: Session) -> None:
    """Insert default rows. Existing keys / slugs / platforms are left untouched."""
    session.execute(
        insert(SystemSetting)
        .values(DEFAULT_SYSTEM_SETTINGS)
        .on_conflict_do_nothing(index_elements=["key"])
    )
    session.execute(
        insert(Task)
        .values(DEFAULT_TASKS)
        .on_conflict_do_nothing(index_elements=["slug"])
    )
    session.execute(
        insert(SocialAccount)
        .values(DEFAULT_SOCIAL_ACCOUNTS)
        .on_conflict_do_nothing(index_elements=["platform"])
    )
    # Product change (Phase 4): unlimited slow taps replaced the legacy
    # 1,000 daily cap. Only rewrite the old default so later admin/custom
    # values are preserved (see test_seed_does_not_overwrite_later_setting_changes).
    limit = session.get(SystemSetting, "daily_tap_limit")
    if limit is not None and limit.value == 1000:
        limit.value = None
        limit.description = (
            "Maximum valid taps a user can be rewarded for per calendar day. "
            "Null means unlimited; pace is limited by tap_cooldown_ms and "
            "max_taps_per_minute."
        )
    _fill_null_official_social_urls(session)
    session.flush()


def seed_first_boss(session: Session) -> Boss | None:
    """Create the launch Boss once, only if no Boss has ever been created.

    A real, playable battle (1,000,000 HP, 24 hours, default rules and rewards).
    It never runs again after the first Boss exists, so admin-created Bosses
    are never touched. Disable with KRYVEX_SEED_FIRST_BOSS=false.
    """
    if os.environ.get("KRYVEX_SEED_FIRST_BOSS", "true").strip().lower() in {"0", "false", "no", "off"}:
        return None
    if session.execute(select(Boss.id).limit(1)).scalar_one_or_none() is not None:
        return None
    now = datetime.now(timezone.utc)
    boss = Boss(
        name="KRYVEX Warlord",
        description="The first global raid boss. Every KRYVEX player attacks the same HP pool — defeat it before the timer ends to share the rewards.",
        image_url="/assets/kryvex-boss.svg",
        total_hp=1_000_000,
        current_hp=1_000_000,
        status="active",
        start_time=now,
        end_time=now + timedelta(hours=24),
    )
    session.add(boss)
    session.flush()
    session.add(
        BossEventHistory(
            boss_id=boss.id,
            event_type="created",
            actor_type="system",
            details_json={"source": "seed_first_boss", "status": "active"},
        )
    )
    session.flush()
    return boss


def main() -> None:
    with session_scope() as session:
        seed_defaults(session)
        first_boss = seed_first_boss(session)
        if first_boss is not None:
            print(f"Seeded launch Boss '{first_boss.name}' (24h, 1,000,000 HP).")
        accounts = session.execute(select(SocialAccount)).scalars().all()
        by_platform = {row.platform: row.account_url for row in accounts}
    print("Seed complete.")
    for platform in ("youtube", "x", "tiktok", "telegram"):
        print(f"  {platform}: {by_platform.get(platform)}")
    print(
        "The Telegram bot username was left unset (NULL) until the owner provides it."
    )


if __name__ == "__main__":
    main()
