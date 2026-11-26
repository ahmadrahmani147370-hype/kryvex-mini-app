"""Idempotent seed data for system settings, daily tasks, and social accounts.

Official social account URLs and the Telegram bot username stay NULL until
the owner provides the real values. This module never invents those links.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from backend.db.models import SocialAccount, SystemSetting, Task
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
        "value": 2000,
        "description": (
            "Minimum interval between valid taps, in milliseconds. "
            "Used to keep unlimited tapping on a slow, anti-automation pace."
        ),
    },
    {
        "key": "max_taps_per_minute",
        "value": 30,
        "description": "Maximum valid taps accepted in any rolling 60-second window.",
    },
    {
        "key": "tap_reward_points",
        "value": 1,
        "description": "Points awarded for each valid tap.",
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
        "description": "Points awarded for one successful daily check-in.",
    },
    {
        "key": "referral_reward_points",
        "value": 2000,
        "description": "Points awarded to the referrer when a referral qualifies.",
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

# account_url and bot_username MUST remain None until official values are provided.
DEFAULT_SOCIAL_ACCOUNTS: list[dict] = [
    {
        "platform": "youtube",
        "account_name": "KRYVEX Bot",
        "account_url": None,
        "bot_username": None,
        "reward_points": 1000,
        "verification_mode": "unavailable_for_auto_verification",
        "is_enabled": True,
    },
    {
        "platform": "x",
        "account_name": "KRYVEX Bot",
        "account_url": None,
        "bot_username": None,
        "reward_points": 1000,
        "verification_mode": "unavailable_for_auto_verification",
        "is_enabled": True,
    },
    {
        "platform": "tiktok",
        "account_name": "KRYVEX Bot",
        "account_url": None,
        "bot_username": None,
        "reward_points": 1000,
        "verification_mode": "unavailable_for_auto_verification",
        "is_enabled": True,
    },
    {
        "platform": "telegram",
        "account_name": "KRYVEX Bot",
        "account_url": None,
        "bot_username": None,
        "reward_points": 1000,
        "verification_mode": "backend_bot_check",
        "is_enabled": True,
    },
]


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
    session.flush()


def social_accounts_are_unconfigured(session: Session) -> bool:
    """Return True when every official social row still has a null URL and bot username."""
    accounts = session.execute(select(SocialAccount)).scalars().all()
    if len(accounts) != 4:
        return False
    return all(row.account_url is None and row.bot_username is None for row in accounts)


def main() -> None:
    with session_scope() as session:
        seed_defaults(session)
        platforms = [
            row.platform
            for row in session.execute(select(SocialAccount.platform)).all()
        ]
    print("Seed complete.")
    print("Social platforms:", ", ".join(sorted(platforms)))
    print(
        "Official account URLs and the Telegram bot username were left unset "
        "(NULL) until the owner provides them."
    )


if __name__ == "__main__":
    main()
