"""Achievements: one-time milestone rewards paid in in-app points.

Progress is derived from data the game already stores (taps, check-ins,
referrals, earning sessions, Boss attacks), so no extra tracking table is
needed. Each reward is credited through the immutable ledger with the
idempotency key ``achievement:<user_id>:<code>``; the unique key makes a
double claim (two taps, two devices, a retried request) impossible.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.db.models import (
    Balance,
    BossParticipant,
    DailyCheckin,
    EarningSession,
    Referral,
    Transaction,
)

ACHIEVEMENT_TX_TYPE = "achievement"


@dataclass(frozen=True, slots=True)
class Achievement:
    code: str
    title: str
    description: str
    metric: str
    target: int
    reward: int
    icon: str


# Rewards are real in-app points (not crypto, no monetary value).
ACHIEVEMENTS: tuple[Achievement, ...] = (
    Achievement("first_tap", "First Tap", "Make your first valid tap.", "taps", 1, 100, "👆"),
    Achievement("taps_1k", "Tapper", "Reach 1,000 valid taps.", "taps", 1_000, 500, "✋"),
    Achievement("taps_10k", "Tap Master", "Reach 10,000 valid taps.", "taps", 10_000, 2_000, "🔥"),
    Achievement("taps_100k", "Tap Legend", "Reach 100,000 valid taps.", "taps", 100_000, 10_000, "👑"),
    Achievement("streak_3", "On a Roll", "Reach a 3-day check-in streak.", "best_streak", 3, 300, "📅"),
    Achievement("streak_7", "Weekly Warrior", "Reach a 7-day check-in streak.", "best_streak", 7, 1_000, "🗓️"),
    Achievement("streak_30", "Unstoppable", "Reach a 30-day check-in streak.", "best_streak", 30, 5_000, "🏆"),
    Achievement("auto_pilot", "Auto Pilot", "Collect one automatic earning session.", "sessions", 1, 200, "⏱️"),
    Achievement("boss_fighter", "Boss Fighter", "Attack a Boss at least once.", "boss_battles", 1, 500, "⚔️"),
    Achievement("friend_1", "First Friend", "Get 1 qualified referral.", "referrals", 1, 500, "🤝"),
    Achievement("friends_5", "Squad Leader", "Get 5 qualified referrals.", "referrals", 5, 2_500, "👥"),
)
ACHIEVEMENTS_BY_CODE = {item.code: item for item in ACHIEVEMENTS}


def achievement_key(user_id: int, code: str) -> str:
    return f"achievement:{int(user_id)}:{code}"


def user_metrics(db: Session, user_id: int) -> dict[str, int]:
    taps = db.execute(
        select(func.coalesce(Balance.total_taps, 0)).where(Balance.user_id == user_id)
    ).scalar_one_or_none()
    best_streak = db.execute(
        select(func.coalesce(func.max(DailyCheckin.streak_day), 0)).where(
            DailyCheckin.user_id == user_id
        )
    ).scalar_one()
    sessions = db.execute(
        select(func.count()).select_from(EarningSession).where(
            EarningSession.user_id == user_id, EarningSession.status == "collected"
        )
    ).scalar_one()
    boss_battles = db.execute(
        select(func.count()).select_from(BossParticipant).where(
            BossParticipant.user_id == user_id, BossParticipant.attack_count > 0
        )
    ).scalar_one()
    referrals = db.execute(
        select(func.count()).select_from(Referral).where(
            Referral.referrer_user_id == user_id, Referral.status == "rewarded"
        )
    ).scalar_one()
    return {
        "taps": int(taps or 0),
        "best_streak": int(best_streak or 0),
        "sessions": int(sessions or 0),
        "boss_battles": int(boss_battles or 0),
        "referrals": int(referrals or 0),
    }


def claimed_codes(db: Session, user_id: int) -> set[str]:
    prefix = f"achievement:{int(user_id)}:"
    keys = db.execute(
        select(Transaction.idempotency_key).where(
            Transaction.user_id == user_id,
            Transaction.tx_type == ACHIEVEMENT_TX_TYPE,
        )
    ).scalars().all()
    return {key[len(prefix):] for key in keys if key.startswith(prefix)}


def achievement_rows(db: Session, user_id: int) -> list[dict]:
    metrics = user_metrics(db, user_id)
    claimed = claimed_codes(db, user_id)
    rows: list[dict] = []
    for item in ACHIEVEMENTS:
        progress = metrics.get(item.metric, 0)
        unlocked = progress >= item.target
        rows.append(
            {
                "code": item.code,
                "title": item.title,
                "description": item.description,
                "icon": item.icon,
                "target": item.target,
                "progress": min(progress, item.target),
                "reward": item.reward,
                "unlocked": unlocked,
                "claimed": item.code in claimed,
                "claimable": unlocked and item.code not in claimed,
            }
        )
    return rows
