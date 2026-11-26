"""Referral attribution, qualification, burst detection, and rewards."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from backend.db.ledger import credit_user_points
from backend.db.models import (
    Balance,
    DailyCheckin,
    EarningSession,
    FraudScore,
    Referral,
    SocialTaskVerification,
    SystemSetting,
    Tap,
    TaskClaim,
    User,
)
from backend.services.fraud import record_rate_violation
from backend.services.game_settings import as_int

DEFAULT_MIN_ACTIVE_DAYS = 3
DEFAULT_MIN_TAPS = 100
DEFAULT_REFERRAL_REWARD = 2000
ABUSE_SCORE_THRESHOLD = 80
BURST_WINDOW = timedelta(hours=1)
BURST_REFERRAL_LIMIT = 10


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def normalize_referral_code(raw: str | None) -> str | None:
    """Extract a referral code from `ref_<code>` or a bare code. Never invents one."""
    if not raw:
        return None
    value = str(raw).strip()
    if not value:
        return None
    if value.lower().startswith("ref_"):
        value = value[4:].strip()
    return value or None


def load_referral_settings(db: Session) -> dict[str, int]:
    rows = db.execute(select(SystemSetting)).scalars().all()
    settings_map = {row.key: row.value for row in rows}
    min_days = as_int(
        settings_map.get("referral_min_active_days", DEFAULT_MIN_ACTIVE_DAYS),
        DEFAULT_MIN_ACTIVE_DAYS,
    )
    min_taps = as_int(
        settings_map.get("referral_min_taps", DEFAULT_MIN_TAPS),
        DEFAULT_MIN_TAPS,
    )
    reward = as_int(
        settings_map.get("referral_reward_points", DEFAULT_REFERRAL_REWARD),
        DEFAULT_REFERRAL_REWARD,
    )
    return {
        "referral_min_active_days": max(1, min_days),
        "referral_min_taps": max(0, min_taps),
        "referral_reward": max(0, reward),
    }


def lookup_referrer(db: Session, code: str) -> User | None:
    exact = db.execute(select(User).where(User.referral_code == code)).scalar_one_or_none()
    if exact is not None:
        return exact
    # Referral codes are generated in uppercase; accept case-insensitive matches.
    return db.execute(
        select(User).where(func.upper(User.referral_code) == code.upper())
    ).scalar_one_or_none()


def _referral_burst_count(db: Session, referrer_user_id: int, now: datetime) -> int:
    return int(
        db.execute(
            select(func.count())
            .select_from(Referral)
            .where(
                Referral.referrer_user_id == referrer_user_id,
                Referral.created_at >= now - BURST_WINDOW,
            )
        ).scalar_one()
        or 0
    )


def attribute_referral(
    db: Session,
    new_user: User,
    start_param: str | None,
    *,
    now: datetime | None = None,
) -> Referral | None:
    """Attribute a brand-new user to a referrer from a start_param.

    Self-referrals and unknown codes are ignored. Existing users must not call this.
    """
    code = normalize_referral_code(start_param)
    if not code or new_user is None:
        return None
    if new_user.referred_by_user_id is not None:
        return None

    referrer = lookup_referrer(db, code)
    if referrer is None or referrer.id == new_user.id:
        return None

    existing = db.execute(
        select(Referral).where(Referral.referred_user_id == new_user.id)
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    settings = load_referral_settings(db)
    created_at = now or _utcnow()
    referral = Referral(
        referrer_user_id=referrer.id,
        referred_user_id=new_user.id,
        status="pending",
        reward_points=settings["referral_reward"],
        created_at=created_at,
        updated_at=created_at,
    )
    db.add(referral)
    new_user.referred_by_user_id = referrer.id
    new_user.updated_at = created_at
    db.flush()

    burst = _referral_burst_count(db, referrer.id, created_at)
    if burst > BURST_REFERRAL_LIMIT:
        record_rate_violation(
            db,
            user_id=referrer.id,
            signal_type="referral_burst",
            evidence={"referrals_in_window": burst, "window_hours": 1},
            increment=10,
        )
        # Suspicious bursts raise the referrer's fraud score but never auto-ban.
    return referral


def _activity_dates(db: Session, user_id: int) -> set:
    dates: set = set()
    for value in db.execute(select(Tap.tap_date).where(Tap.user_id == user_id)).scalars():
        dates.add(value)
    for value in db.execute(
        select(DailyCheckin.checkin_date).where(DailyCheckin.user_id == user_id)
    ).scalars():
        dates.add(value)
    for value in db.execute(
        select(func.date(TaskClaim.claimed_at)).where(TaskClaim.user_id == user_id)
    ).scalars():
        if value is not None:
            dates.add(value)
    for value in db.execute(
        select(func.date(EarningSession.started_at)).where(
            EarningSession.user_id == user_id
        )
    ).scalars():
        if value is not None:
            dates.add(value)
    return dates


def collect_qualification_stats(db: Session, user_id: int) -> dict[str, Any]:
    dates = _activity_dates(db, user_id)
    balance = db.get(Balance, user_id)
    taps_sum = int(
        db.execute(
            select(func.coalesce(func.sum(Tap.tap_count), 0)).where(Tap.user_id == user_id)
        ).scalar_one()
        or 0
    )
    total_taps = max(taps_sum, int(balance.total_taps) if balance is not None else 0)
    task_claims = int(
        db.execute(
            select(func.count()).select_from(TaskClaim).where(TaskClaim.user_id == user_id)
        ).scalar_one()
        or 0
    )
    social_verified = int(
        db.execute(
            select(func.count())
            .select_from(SocialTaskVerification)
            .where(
                SocialTaskVerification.user_id == user_id,
                SocialTaskVerification.status == "verified",
            )
        ).scalar_one()
        or 0
    )
    return {
        "active_days": len(dates),
        "total_taps": total_taps,
        "verified_missions": task_claims + social_verified,
        "task_claims": task_claims,
        "social_verified": social_verified,
    }


def _fraud_for(db: Session, user_id: int) -> FraudScore | None:
    return db.execute(
        select(FraudScore).where(FraudScore.user_id == user_id)
    ).scalar_one_or_none()


def evaluate_referral_qualification(
    db: Session,
    referred_user_id: int,
    *,
    now: datetime | None = None,
) -> Referral | None:
    """Evaluate a pending referral for `referred_user_id` and reward when qualified.

    Confirmed abuse is flagged instead of rewarded. Rewards are credited once
    via the ledger idempotency key ``referral_bonus:{referral.id}``.
    """
    referral = db.execute(
        select(Referral)
        .where(Referral.referred_user_id == referred_user_id)
        .with_for_update()
    ).scalar_one_or_none()
    if referral is None:
        return None
    if referral.status in {"rewarded", "flagged_abuse", "rejected"}:
        return referral

    moment = now or _utcnow()
    referred = db.get(User, referred_user_id)
    settings = load_referral_settings(db)
    stats = collect_qualification_stats(db, referred_user_id)
    referral.active_days_count = stats["active_days"]
    referral.updated_at = moment

    fraud = _fraud_for(db, referred_user_id) if referred is not None else None
    flagged = (
        referred is None
        or referred.status != "active"
        or (fraud is not None and int(fraud.score) >= ABUSE_SCORE_THRESHOLD)
    )
    snapshot = {
        **stats,
        "criteria": settings,
        "referred_status": None if referred is None else referred.status,
        "fraud_score": None if fraud is None else int(fraud.score),
        "evaluated_at": moment.isoformat(),
    }
    referral.qualification_snapshot = snapshot

    if flagged:
        referral.status = "flagged_abuse"
        db.flush()
        return referral

    qualifies = stats["active_days"] >= settings["referral_min_active_days"] and (
        stats["total_taps"] >= settings["referral_min_taps"]
        or stats["verified_missions"] >= 1
    )
    if not qualifies:
        db.flush()
        return referral

    reward = settings["referral_reward"]
    referral.reward_points = reward
    referral.qualified_at = referral.qualified_at or moment
    if reward > 0:
        transaction, _created = credit_user_points(
            db,
            user_id=referral.referrer_user_id,
            amount=reward,
            tx_type="referral_bonus",
            description="Referral qualification reward",
            idempotency_key=f"referral_bonus:{referral.id}",
            metadata={
                "referral_id": referral.id,
                "referred_user_id": referral.referred_user_id,
            },
        )
        referral.reward_transaction_id = transaction.id
    referral.status = "rewarded"
    db.flush()
    return referral


def evaluate_referrals_for_referrer(
    db: Session,
    referrer_user_id: int,
    *,
    now: datetime | None = None,
) -> list[Referral]:
    """Evaluate every pending referral owned by `referrer_user_id`."""
    pending_ids = list(
        db.execute(
            select(Referral.referred_user_id).where(
                Referral.referrer_user_id == referrer_user_id,
                Referral.status == "pending",
            )
        ).scalars()
    )
    results: list[Referral] = []
    for referred_id in pending_ids:
        row = evaluate_referral_qualification(db, referred_id, now=now)
        if row is not None:
            results.append(row)
    return results


def maybe_evaluate_referral_for_user(db: Session, user_id: int) -> Referral | None:
    """No-op when the user was not referred or the referral is already resolved."""
    exists = db.execute(
        select(Referral.id).where(
            Referral.referred_user_id == user_id,
            Referral.status == "pending",
        )
    ).first()
    if exists is None:
        return None
    return evaluate_referral_qualification(db, user_id)


def public_display_name(user: User) -> str:
    if user.username:
        return f"@{user.username}"
    if user.first_name:
        return user.first_name
    return f"Player {user.id}"


def referrer_stats(db: Session, referrer_user_id: int) -> dict[str, int]:
    rows = db.execute(
        select(Referral).where(Referral.referrer_user_id == referrer_user_id)
    ).scalars().all()
    invited = len(rows)
    qualified = sum(1 for row in rows if row.status == "rewarded")
    total_rewards = sum(
        int(row.reward_points or 0) for row in rows if row.status == "rewarded"
    )
    return {
        "invited_count": invited,
        "qualified_count": qualified,
        "total_referral_rewards": total_rewards,
    }
