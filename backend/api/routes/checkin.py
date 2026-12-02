"""Daily check-in rewards. One claim per UTC calendar day."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.api.deps import get_current_user, get_db, get_user_balance
from backend.api.schemas import (
    CheckinClaimResponse,
    CheckinHistoryItem,
    CheckinStatusResponse,
    CheckinStreakTier,
)
from backend.db.ledger import credit_user_points
from backend.services.referrals import maybe_evaluate_referral_for_user
from backend.db.models import DailyCheckin, User
from backend.services.game_settings import load_game_settings
from backend.services.ton_shop import (
    STREAK_SHIELD_MAX_MISSED_DAYS,
    consume_streak_shield,
    count_ready,
)

router = APIRouter(prefix="/checkin", tags=["checkin"])

HISTORY_LIMIT = 30


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _today() -> date:
    return _utcnow().date()


def _history(db: Session, user_id: int) -> list[DailyCheckin]:
    return list(
        db.execute(
            select(DailyCheckin)
            .where(DailyCheckin.user_id == user_id)
            .order_by(DailyCheckin.checkin_date.desc(), DailyCheckin.id.desc())
            .limit(HISTORY_LIMIT)
        )
        .scalars()
        .all()
    )


def _checkin_on(db: Session, user_id: int, checkin_date: date) -> DailyCheckin | None:
    return db.execute(
        select(DailyCheckin).where(
            DailyCheckin.user_id == user_id,
            DailyCheckin.checkin_date == checkin_date,
        )
    ).scalar_one_or_none()


def _last_checkin_before(db: Session, user_id: int, day: date) -> DailyCheckin | None:
    return db.execute(
        select(DailyCheckin)
        .where(DailyCheckin.user_id == user_id, DailyCheckin.checkin_date < day)
        .order_by(DailyCheckin.checkin_date.desc())
        .limit(1)
    ).scalar_one_or_none()


def _shield_covers_gap(last_row: DailyCheckin | None, today: date) -> bool:
    """True when ``last_row`` is 1-3 missed days back (a streak shield can bridge it)."""
    if last_row is None:
        return False
    missed = (today - last_row.checkin_date).days - 1
    return 1 <= missed <= STREAK_SHIELD_MAX_MISSED_DAYS


def _current_streak(db: Session, user_id: int, today: date) -> int:
    today_row = _checkin_on(db, user_id, today)
    if today_row is not None:
        return today_row.streak_day
    yesterday_row = _checkin_on(db, user_id, today - timedelta(days=1))
    if yesterday_row is not None:
        return yesterday_row.streak_day
    # A paid streak shield keeps the streak alive across up to 3 missed days.
    last_row = _last_checkin_before(db, user_id, today)
    if _shield_covers_gap(last_row, today) and count_ready(db, user_id, "streak_shield") > 0:
        return last_row.streak_day
    return 0


@router.get("/status", response_model=CheckinStatusResponse)
def read_checkin_status(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> CheckinStatusResponse:
    settings = load_game_settings(db)
    today = _today()
    today_row = _checkin_on(db, current_user.id, today)
    history = _history(db, current_user.id)
    current_streak = _current_streak(db, current_user.id, today)
    if today_row is not None:
        next_day = today_row.streak_day + 1
    else:
        next_day = current_streak + 1
    return CheckinStatusResponse(
        claimed_today=today_row is not None,
        current_streak=current_streak,
        daily_reward=settings.daily_checkin_reward,
        next_reward=settings.checkin_reward_for(next_day),
        next_streak_day=next_day,
        streak_shield_ready=count_ready(db, current_user.id, "streak_shield"),
        streak_tiers=[
            CheckinStreakTier(streak_day=day, reward=settings.checkin_reward_for(day))
            for day in range(1, 8)
        ],
        history=[
            CheckinHistoryItem(
                checkin_date=row.checkin_date,
                streak_day=row.streak_day,
                points_awarded=row.points_awarded,
                claimed_at=row.claimed_at,
            )
            for row in history
        ],
    )


@router.post("", response_model=CheckinClaimResponse)
def claim_daily_checkin(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> CheckinClaimResponse:
    settings = load_game_settings(db)
    today = _today()
    existing = _checkin_on(db, current_user.id, today)
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Daily check-in has already been claimed today.",
        )

    yesterday = _checkin_on(db, current_user.id, today - timedelta(days=1))
    streak_day = (yesterday.streak_day + 1) if yesterday is not None else 1
    protected_by_shield = False
    if yesterday is None:
        last_row = _last_checkin_before(db, current_user.id, today)
        # Uses one paid streak shield (if any) to keep the streak across 1-3 missed days.
        # If the claim below fails, the request errors and the whole transaction rolls back.
        if _shield_covers_gap(last_row, today) and consume_streak_shield(db, current_user.id):
            protected_by_shield = True
            streak_day = last_row.streak_day + 1
    reward = settings.checkin_reward_for(streak_day)
    now = _utcnow()
    try:
        with db.begin_nested():
            row = DailyCheckin(
                user_id=current_user.id,
                checkin_date=today,
                streak_day=streak_day,
                points_awarded=reward,
                claimed_at=now,
            )
            db.add(row)
            db.flush()
            transaction, _created = credit_user_points(
                db,
                user_id=current_user.id,
                amount=reward,
                tx_type="daily_checkin",
                description=f"Daily check-in (streak day {streak_day})",
                idempotency_key=f"checkin:{current_user.id}:{today.isoformat()}",
                metadata={"checkin_date": today.isoformat(), "streak_day": streak_day},
            )
            row.transaction_id = transaction.id
            db.flush()
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Daily check-in has already been claimed today.",
        ) from exc

    maybe_evaluate_referral_for_user(db, current_user.id)
    balance = get_user_balance(db, current_user)
    return CheckinClaimResponse(
        claimed_today=True,
        current_streak=streak_day,
        points_awarded=reward,
        current_points=balance.current_points,
        checkin_date=today,
        transaction_id=transaction.id,
        streak_protected=protected_by_shield,
    )
