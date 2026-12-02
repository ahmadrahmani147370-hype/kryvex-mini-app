"""Automatic hourly earning. Rewards are computed from server UTC timestamps."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.api.deps import get_current_user, get_db, get_user_balance
from backend.api.schemas import EarningCollectResponse, EarningStatusResponse
from backend.db.ledger import credit_user_points
from backend.services.referrals import maybe_evaluate_referral_for_user
from backend.services.ton_shop import apply_session_boosts
from backend.db.models import EarningSession, User
from backend.services.game_settings import load_game_settings

router = APIRouter(prefix="/earning", tags=["earning"])


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def compute_session_progress(
    session: EarningSession,
    *,
    now: datetime | None = None,
) -> tuple[int, int, int]:
    """Return (elapsed_seconds, accumulated_points, max_session_points).

    accumulated_points = floor(min(elapsed_seconds, max_hours * 3600) / 3600 * hourly_rate)
    """
    moment = now or _utcnow()
    started = _as_aware(session.started_at)
    elapsed_seconds = max(0, int((moment - started).total_seconds()))
    capped_seconds = min(elapsed_seconds, int(session.max_hours) * 3600)
    accumulated = int(capped_seconds / 3600 * session.hourly_rate)
    max_points = int(session.hourly_rate) * int(session.max_hours)
    return elapsed_seconds, accumulated, max_points


def _public_status(
    session_row: EarningSession | None,
    *,
    hourly_rate: int,
    max_hours: int,
    now: datetime,
) -> EarningStatusResponse:
    max_session_points = hourly_rate * max_hours
    if session_row is None:
        return EarningStatusResponse(
            status="idle",
            hourly_rate=hourly_rate,
            max_hours=max_hours,
            elapsed_seconds=0,
            accumulated_points=0,
            max_session_points=max_session_points,
        )
    elapsed, accumulated, session_max = compute_session_progress(session_row, now=now)
    status_name = "ready_to_collect" if accumulated >= 1 else "active"
    return EarningStatusResponse(
        status=status_name,
        session_id=session_row.id,
        started_at=_as_aware(session_row.started_at),
        ends_at=_as_aware(session_row.ends_at),
        hourly_rate=session_row.hourly_rate,
        max_hours=session_row.max_hours,
        elapsed_seconds=elapsed,
        accumulated_points=accumulated,
        max_session_points=session_max,
    )


def _active_session(db: Session, user_id: int, *, for_update: bool = False) -> EarningSession | None:
    stmt = select(EarningSession).where(
        EarningSession.user_id == user_id,
        EarningSession.status == "active",
    )
    if for_update:
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalar_one_or_none()


@router.get("/status", response_model=EarningStatusResponse)
def read_earning_status(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> EarningStatusResponse:
    settings = load_game_settings(db)
    return _public_status(
        _active_session(db, current_user.id),
        hourly_rate=settings.hourly_earn_rate,
        max_hours=settings.max_earn_hours,
        now=_utcnow(),
    )


@router.post("/start", response_model=EarningStatusResponse)
def start_earning_session(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> EarningStatusResponse:
    settings = load_game_settings(db)
    existing = _active_session(db, current_user.id)
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An active earning session already exists.",
        )

    now = _utcnow()
    session_row = EarningSession(
        user_id=current_user.id,
        hourly_rate=settings.hourly_earn_rate,
        max_hours=settings.max_earn_hours,
        started_at=now,
        ends_at=now + timedelta(hours=settings.max_earn_hours),
        points_collected=0,
        status="active",
    )
    try:
        with db.begin_nested():
            db.add(session_row)
            db.flush()
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An active earning session already exists.",
        ) from exc

    # KRYVEX Pro or a paid 2x boost (TON shop) doubles this new session's rate.
    apply_session_boosts(db, current_user, session_row)

    maybe_evaluate_referral_for_user(db, current_user.id)
    return _public_status(
        session_row,
        hourly_rate=session_row.hourly_rate,
        max_hours=session_row.max_hours,
        now=now,
    )


@router.post("/collect", response_model=EarningCollectResponse)
def collect_earning_session(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> EarningCollectResponse:
    now = _utcnow()
    session_row = _active_session(db, current_user.id, for_update=True)
    if session_row is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No active earning session to collect.",
        )

    elapsed, accumulated, _max_points = compute_session_progress(session_row, now=now)
    if accumulated < 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Not enough time has elapsed to earn at least 1 point yet.",
        )

    idempotency_key = f"earning_session:{session_row.id}"
    transaction, created = credit_user_points(
        db,
        user_id=current_user.id,
        amount=accumulated,
        tx_type="hourly_earning",
        description="Automatic hourly earning collection",
        idempotency_key=idempotency_key,
        metadata={
            "session_id": session_row.id,
            "elapsed_seconds": elapsed,
            "hourly_rate": session_row.hourly_rate,
            "max_hours": session_row.max_hours,
        },
    )
    session_row.status = "collected"
    session_row.collected_at = now
    session_row.points_collected = accumulated
    db.flush()

    maybe_evaluate_referral_for_user(db, current_user.id)
    balance = get_user_balance(db, current_user)
    return EarningCollectResponse(
        session_id=session_row.id,
        points_collected=accumulated,
        current_points=balance.current_points,
        started_at=_as_aware(session_row.started_at),
        ends_at=_as_aware(session_row.ends_at),
        collected_at=now,
        elapsed_seconds=elapsed,
        transaction_id=transaction.id,
        idempotent=not created,
    )
