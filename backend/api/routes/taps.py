"""Tap-to-earn endpoints: unlimited daily taps at a slow, server-validated pace."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.api.deps import get_current_user, get_db, get_user_balance
from backend.api.schemas import TapRequest, TapResponse, TapStatusResponse
from backend.db.ledger import credit_user_points
from backend.services.referrals import maybe_evaluate_referral_for_user
from backend.db.models import Balance, Tap, Transaction, User
from backend.services.fraud import record_rate_violation
from backend.services.game_settings import GameSettings, load_game_settings

router = APIRouter(prefix="/taps", tags=["taps"])

MAX_BATCH_SIZE = 10


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _taps_on_date(db: Session, user_id: int, tap_date: date) -> int:
    total = db.execute(
        select(func.coalesce(func.sum(Tap.tap_count), 0)).where(
            Tap.user_id == user_id,
            Tap.tap_date == tap_date,
        )
    ).scalar_one()
    return int(total)


def _taps_since(db: Session, user_id: int, since: datetime) -> tuple[int, datetime | None]:
    rows = db.execute(
        select(Tap.tap_count, Tap.created_at)
        .where(Tap.user_id == user_id, Tap.created_at >= since)
        .order_by(Tap.created_at.asc())
    ).all()
    total = sum(int(row.tap_count) for row in rows)
    oldest = _as_aware(rows[0].created_at) if rows else None
    return total, oldest


def _last_tap_at(db: Session, user_id: int) -> datetime | None:
    value = db.execute(
        select(func.max(Tap.created_at)).where(Tap.user_id == user_id)
    ).scalar_one()
    return _as_aware(value) if value is not None else None


def _cooldown_state(
    last_tap_at: datetime | None,
    now: datetime,
    cooldown_ms: int,
    batch_count: int = 1,
) -> tuple[datetime, int]:
    """Return (next_allowed_at, remaining_cooldown_ms) for a batch of taps."""
    required_ms = max(0, cooldown_ms) * max(1, batch_count)
    if last_tap_at is None or required_ms <= 0:
        return now, 0
    next_allowed = last_tap_at + timedelta(milliseconds=required_ms)
    remaining_ms = int(math.ceil((next_allowed - now).total_seconds() * 1000))
    if remaining_ms <= 0:
        return now, 0
    return next_allowed, remaining_ms


def _status_payload(
    *,
    balance: Balance,
    taps_today: int,
    settings: GameSettings,
    last_tap_at: datetime | None,
    now: datetime,
) -> TapStatusResponse:
    next_allowed, remaining = _cooldown_state(last_tap_at, now, settings.tap_cooldown_ms)
    return TapStatusResponse(
        current_points=balance.current_points,
        total_taps=balance.total_taps,
        taps_today=taps_today,
        daily_tap_limit=settings.daily_tap_limit,
        tap_reward=settings.tap_reward,
        tap_cooldown_ms=settings.tap_cooldown_ms,
        max_taps_per_minute=settings.max_taps_per_minute,
        next_allowed_at=next_allowed,
        remaining_cooldown_ms=remaining,
    )


def _persist_and_raise(db: Session, exc: HTTPException) -> None:
    """Commit fraud/rate evidence, then raise. get_db would otherwise roll back."""
    db.commit()
    raise exc


@router.get("/status", response_model=TapStatusResponse)
def read_tap_status(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> TapStatusResponse:
    now = _utcnow()
    settings = load_game_settings(db)
    balance = get_user_balance(db, current_user)
    return _status_payload(
        balance=balance,
        taps_today=_taps_on_date(db, current_user.id, now.date()),
        settings=settings,
        last_tap_at=_last_tap_at(db, current_user.id),
        now=now,
    )


@router.post("", response_model=TapResponse)
def submit_taps(
    payload: TapRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> TapResponse:
    now = _utcnow()
    settings = load_game_settings(db)
    client_batch_id = payload.client_batch_id.strip()
    if not client_batch_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="client_batch_id is required.",
        )
    if payload.tap_count > MAX_BATCH_SIZE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"tap_count must be between 1 and {MAX_BATCH_SIZE}.",
        )

    # Serialize tap decisions against the user's balance row.
    balance = db.execute(
        select(Balance).where(Balance.user_id == current_user.id).with_for_update()
    ).scalar_one_or_none()
    if balance is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="User balance is missing.",
        )

    idempotency_key = f"tap:{current_user.id}:{client_batch_id}"
    existing_tx = db.execute(
        select(Transaction).where(Transaction.idempotency_key == idempotency_key)
    ).scalar_one_or_none()
    existing_tap = db.execute(
        select(Tap).where(Tap.client_batch_id == client_batch_id)
    ).scalar_one_or_none()
    if existing_tap is not None and existing_tap.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This client_batch_id has already been used.",
        )
    if existing_tx is not None or existing_tap is not None:
        last_tap_at = _last_tap_at(db, current_user.id)
        next_allowed, remaining = _cooldown_state(
            last_tap_at, now, settings.tap_cooldown_ms
        )
        awarded = existing_tap.points_awarded if existing_tap is not None else 0
        tx_id = existing_tx.id if existing_tx is not None else 0
        return TapResponse(
            accepted=True,
            idempotent=True,
            points_awarded=awarded,
            tap_count=existing_tap.tap_count if existing_tap is not None else payload.tap_count,
            current_points=balance.current_points,
            total_taps=balance.total_taps,
            taps_today=_taps_on_date(db, current_user.id, now.date()),
            daily_tap_limit=settings.daily_tap_limit,
            next_allowed_at=next_allowed,
            remaining_cooldown_ms=remaining,
            transaction_id=tx_id,
        )

    last_tap_at = _last_tap_at(db, current_user.id)
    next_allowed, remaining_ms = _cooldown_state(
        last_tap_at, now, settings.tap_cooldown_ms, payload.tap_count
    )
    if remaining_ms > 0:
        record_rate_violation(
            db,
            user_id=current_user.id,
            signal_type="tap_cooldown_violation",
            evidence={
                "tap_count": payload.tap_count,
                "remaining_cooldown_ms": remaining_ms,
                "tap_cooldown_ms": settings.tap_cooldown_ms,
            },
        )
        retry_after = max(1, math.ceil(remaining_ms / 1000))
        _persist_and_raise(
            db,
            HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Tap cooldown is still active. Please wait before tapping again.",
                headers={"Retry-After": str(retry_after)},
            ),
        )

    window_start = now - timedelta(seconds=60)
    taps_in_window, oldest_in_window = _taps_since(db, current_user.id, window_start)
    if taps_in_window + payload.tap_count > settings.max_taps_per_minute:
        record_rate_violation(
            db,
            user_id=current_user.id,
            signal_type="tap_rate_limit_violation",
            evidence={
                "tap_count": payload.tap_count,
                "taps_in_last_minute": taps_in_window,
                "max_taps_per_minute": settings.max_taps_per_minute,
            },
        )
        if oldest_in_window is not None:
            retry_after = max(
                1,
                math.ceil((oldest_in_window + timedelta(seconds=60) - now).total_seconds()),
            )
        else:
            retry_after = 60
        _persist_and_raise(
            db,
            HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Maximum taps per minute exceeded.",
                headers={"Retry-After": str(retry_after)},
            ),
        )

    taps_today = _taps_on_date(db, current_user.id, now.date())
    if (
        settings.daily_tap_limit is not None
        and taps_today + payload.tap_count > settings.daily_tap_limit
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Daily tap limit reached.",
        )

    points_awarded = settings.tap_reward * payload.tap_count
    try:
        with db.begin_nested():
            transaction, created = credit_user_points(
                db,
                user_id=current_user.id,
                amount=points_awarded,
                tx_type="tap",
                description=(
                    f"Tap-to-earn reward ({payload.tap_count} tap"
                    f"{'s' if payload.tap_count != 1 else ''})"
                ),
                idempotency_key=idempotency_key,
                metadata={
                    "client_batch_id": client_batch_id,
                    "tap_count": payload.tap_count,
                    "tap_reward": settings.tap_reward,
                },
            )
            if created:
                locked = db.execute(
                    select(Balance)
                    .where(Balance.user_id == current_user.id)
                    .with_for_update()
                ).scalar_one()
                locked.total_taps = locked.total_taps + payload.tap_count
                locked.updated_at = now
                db.add(
                    Tap(
                        user_id=current_user.id,
                        tap_date=now.date(),
                        tap_count=payload.tap_count,
                        points_awarded=points_awarded,
                        client_batch_id=client_batch_id,
                        created_at=now,
                    )
                )
                db.flush()
                balance = locked
            else:
                db.refresh(balance)
    except IntegrityError:
        existing_tx = db.execute(
            select(Transaction).where(Transaction.idempotency_key == idempotency_key)
        ).scalar_one_or_none()
        existing_tap = db.execute(
            select(Tap).where(Tap.client_batch_id == client_batch_id)
        ).scalar_one_or_none()
        if existing_tx is None and (existing_tap is None or existing_tap.user_id != current_user.id):
            raise
        db.refresh(balance)
        last_tap_at = _last_tap_at(db, current_user.id)
        next_allowed, remaining = _cooldown_state(
            last_tap_at, now, settings.tap_cooldown_ms
        )
        return TapResponse(
            accepted=True,
            idempotent=True,
            points_awarded=existing_tap.points_awarded if existing_tap else points_awarded,
            tap_count=existing_tap.tap_count if existing_tap else payload.tap_count,
            current_points=balance.current_points,
            total_taps=balance.total_taps,
            taps_today=_taps_on_date(db, current_user.id, now.date()),
            daily_tap_limit=settings.daily_tap_limit,
            next_allowed_at=next_allowed,
            remaining_cooldown_ms=remaining,
            transaction_id=existing_tx.id if existing_tx is not None else 0,
        )

    last_tap_at = now
    next_allowed, remaining = _cooldown_state(
        last_tap_at, now, settings.tap_cooldown_ms
    )
    maybe_evaluate_referral_for_user(db, current_user.id)
    return TapResponse(
        accepted=True,
        idempotent=not created,
        points_awarded=points_awarded if created else transaction.amount,
        tap_count=payload.tap_count,
        current_points=balance.current_points,
        total_taps=balance.total_taps,
        taps_today=_taps_on_date(db, current_user.id, now.date()),
        daily_tap_limit=settings.daily_tap_limit,
        next_allowed_at=next_allowed,
        remaining_cooldown_ms=remaining,
        transaction_id=transaction.id,
    )
