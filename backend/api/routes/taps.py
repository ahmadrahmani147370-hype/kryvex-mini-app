"""Energy-based tap-to-earn endpoints.

Every valid tap is validated server-side inside one database transaction
that holds a row lock on the user (``SELECT ... FOR UPDATE``):

* the global ``tapping_enabled`` switch,
* the admin-configurable cooldown (``tap_cooldown_ms``, default 0 = off;
  ``users.last_valid_tap``, server time only),
* the rolling per-minute rate limit,
* the optional daily cap (unlimited by default),
* energy availability (regenerated from server timestamps; never negative).

Points are credited only through the immutable transactions ledger with an
idempotency key, so replays and duplicate requests never double-award.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.api.deps import get_current_user, get_db, get_user_balance
from backend.api.schemas import EnergySummary, TapRequest, TapResponse, TapStatusResponse
from backend.db.ledger import credit_user_points
from backend.services.referrals import maybe_evaluate_referral_for_user
from backend.db.models import Balance, Tap, Transaction, User
from backend.services.fraud import record_rate_violation
from backend.services.energy import EnergyState, apply_energy_state, compute_energy, energy_for_user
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
    # Aggregate in SQL: with one row per tap, loading every row of the last
    # minute into Python on each tap would get slower the faster a user taps.
    total, oldest = db.execute(
        select(func.coalesce(func.sum(Tap.tap_count), 0), func.min(Tap.created_at)).where(
            Tap.user_id == user_id, Tap.created_at >= since
        )
    ).one()
    return int(total), (_as_aware(oldest) if oldest is not None else None)


def _last_tap_at(db: Session, user_id: int, user: User | None = None) -> datetime | None:
    """Server timestamp of the last valid tap (users.last_valid_tap, else taps table)."""
    if user is not None and user.last_valid_tap is not None:
        return _as_aware(user.last_valid_tap)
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


def _lock_user(db: Session, user_id: int) -> User:
    user = db.execute(
        select(User)
        .where(User.id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found.")
    return user


def _energy_state(user: User, settings: GameSettings, now: datetime) -> EnergyState:
    return energy_for_user(
        user,
        now=now,
        max_energy=settings.max_energy,
        regen_seconds=settings.energy_regen_seconds,
    )


def sync_user_energy(
    db: Session, user: User, settings: GameSettings | None = None, now: datetime | None = None
) -> EnergyState:
    """Regenerate energy from server time and persist it when it changed.

    Reads take a row lock only when a write is actually needed.
    """
    settings = settings or load_game_settings(db)
    now = now or _utcnow()
    state = _energy_state(user, settings, now)
    if state.changed:
        user = _lock_user(db, user.id)
        now = _utcnow()
        state = _energy_state(user, settings, now)
        if state.changed:
            apply_energy_state(user, state)
            db.flush()
    return state


def _energy_fields(user: User, settings: GameSettings, state: EnergyState, now: datetime) -> dict:
    return {
        "current_energy": state.current_energy,
        "max_energy": state.max_energy,
        "energy_per_tap": settings.energy_per_tap,
        "energy_regen_seconds": settings.energy_regen_seconds,
        "seconds_to_next_energy": state.seconds_to_next_energy,
        "seconds_to_full_energy": state.seconds_to_full_energy,
        "tapping_enabled": settings.tapping_enabled,
        "points_per_tap": settings.tap_reward,
        "tap_cooldown_ms": settings.tap_cooldown_ms,
        "total_valid_taps": int(user.total_valid_taps or 0),
        "total_tap_points": int(user.total_tap_points or 0),
        "server_time": now,
    }


def build_energy_summary(db: Session, user: User) -> EnergySummary:
    """Energy block returned by /auth/telegram and /auth/me."""
    settings = load_game_settings(db)
    now = _utcnow()
    state = sync_user_energy(db, user, settings, now)
    fields = _energy_fields(user, settings, state, now)
    return EnergySummary(daily_tap_limit=settings.daily_tap_limit, **fields)


def _status_payload(
    *,
    balance: Balance,
    taps_today: int,
    settings: GameSettings,
    last_tap_at: datetime | None,
    now: datetime,
    user: User,
    state: EnergyState,
) -> TapStatusResponse:
    next_allowed, remaining = _cooldown_state(last_tap_at, now, settings.tap_cooldown_ms)
    fields = _energy_fields(user, settings, state, now)
    return TapStatusResponse(
        current_points=balance.current_points,
        total_taps=balance.total_taps,
        taps_today=taps_today,
        daily_tap_limit=settings.daily_tap_limit,
        tap_reward=settings.tap_reward,
        max_taps_per_minute=settings.max_taps_per_minute,
        next_allowed_at=next_allowed,
        remaining_cooldown_ms=remaining,
        **fields,
    )


def _persist_and_raise(db: Session, exc: HTTPException) -> None:
    """Commit fraud/rate evidence and regenerated energy, then raise."""
    db.commit()
    raise exc


@router.get("/status", response_model=TapStatusResponse)
def read_tap_status(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> TapStatusResponse:
    now = _utcnow()
    settings = load_game_settings(db)
    state = sync_user_energy(db, current_user, settings, now)
    balance = get_user_balance(db, current_user)
    return _status_payload(
        balance=balance,
        taps_today=_taps_on_date(db, current_user.id, now.date()),
        settings=settings,
        last_tap_at=_last_tap_at(db, current_user.id, current_user),
        now=now,
        user=current_user,
        state=state,
    )


def _tap_response(
    db: Session,
    *,
    user: User,
    balance: Balance,
    settings: GameSettings,
    now: datetime,
    state: EnergyState,
    idempotent: bool,
    points_awarded: int,
    tap_count: int,
    transaction_id: int,
) -> TapResponse:
    last_tap_at = _last_tap_at(db, user.id, user)
    next_allowed, remaining = _cooldown_state(last_tap_at, now, settings.tap_cooldown_ms)
    return TapResponse(
        accepted=True,
        idempotent=idempotent,
        points_awarded=points_awarded,
        tap_count=tap_count,
        current_points=balance.current_points,
        total_taps=balance.total_taps,
        taps_today=_taps_on_date(db, user.id, now.date()),
        daily_tap_limit=settings.daily_tap_limit,
        next_allowed_at=next_allowed,
        remaining_cooldown_ms=remaining,
        transaction_id=transaction_id,
        **_energy_fields(user, settings, state, now),
    )


@router.post("", response_model=TapResponse)
def submit_taps(
    payload: TapRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> TapResponse:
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

    # Serialize every tap decision for this user: lock the user row (energy,
    # cooldown) and then the balance row. Concurrent requests wait here.
    user = _lock_user(db, current_user.id)
    balance = db.execute(
        select(Balance)
        .where(Balance.user_id == user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if balance is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="User balance is missing.",
        )
    # Server time is read only after the lock is held.
    now = _utcnow()
    state = _energy_state(user, settings, now)
    apply_energy_state(user, state)

    idempotency_key = f"tap:{user.id}:{client_batch_id}"
    existing_tx = db.execute(
        select(Transaction).where(Transaction.idempotency_key == idempotency_key)
    ).scalar_one_or_none()
    existing_tap = db.execute(
        select(Tap).where(Tap.client_batch_id == client_batch_id)
    ).scalar_one_or_none()
    if existing_tap is not None and existing_tap.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This client_batch_id has already been used.",
        )
    if existing_tx is not None or existing_tap is not None:
        # Replay / duplicate: no points, no energy consumed.
        return _tap_response(
            db,
            user=user,
            balance=balance,
            settings=settings,
            now=now,
            state=state,
            idempotent=True,
            points_awarded=existing_tap.points_awarded if existing_tap is not None else 0,
            tap_count=existing_tap.tap_count if existing_tap is not None else payload.tap_count,
            transaction_id=existing_tx.id if existing_tx is not None else 0,
        )

    energy_info = {
        "current_energy": state.current_energy,
        "max_energy": state.max_energy,
        "energy_per_tap": settings.energy_per_tap,
        "energy_regen_seconds": settings.energy_regen_seconds,
        "seconds_to_next_energy": state.seconds_to_next_energy,
        "seconds_to_full_energy": state.seconds_to_full_energy,
    }

    if not settings.tapping_enabled:
        _persist_and_raise(
            db,
            HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "tapping_disabled",
                    "message": "Tapping is temporarily disabled by the administrator.",
                    **energy_info,
                },
            ),
        )

    last_tap_at = _last_tap_at(db, user.id, user)
    next_allowed, remaining_ms = _cooldown_state(
        last_tap_at, now, settings.tap_cooldown_ms, payload.tap_count
    )
    if remaining_ms > 0:
        record_rate_violation(
            db,
            user_id=user.id,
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
                headers={"Retry-After": str(retry_after), "X-Retry-After-Ms": str(remaining_ms)},
            ),
        )

    window_start = now - timedelta(seconds=60)
    taps_in_window, oldest_in_window = _taps_since(db, user.id, window_start)
    if taps_in_window + payload.tap_count > settings.max_taps_per_minute:
        record_rate_violation(
            db,
            user_id=user.id,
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

    taps_today = _taps_on_date(db, user.id, now.date())
    if (
        settings.daily_tap_limit is not None
        and taps_today + payload.tap_count > settings.daily_tap_limit
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Daily tap limit reached.",
        )

    affordable = state.current_energy // settings.energy_per_tap
    if affordable < 1:
        # Log the attempt for review without raising the fraud score: running
        # out of energy is normal gameplay, not evidence of cheating.
        record_rate_violation(
            db,
            user_id=user.id,
            signal_type="energy_depleted_attempt",
            evidence={"tap_count": payload.tap_count, "current_energy": state.current_energy},
            increment=0,
        )
        retry_after = max(1, math.ceil(state.seconds_to_next_energy or settings.energy_regen_seconds))
        _persist_and_raise(
            db,
            HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={
                    "code": "energy_depleted",
                    "message": "Energy depleted. Wait for it to recharge.",
                    **energy_info,
                },
                headers={"Retry-After": str(retry_after)},
            ),
        )

    accepted_taps = min(payload.tap_count, affordable)
    energy_used = accepted_taps * settings.energy_per_tap
    points_awarded = settings.tap_reward * accepted_taps
    try:
        with db.begin_nested():
            transaction, created = credit_user_points(
                db,
                user_id=user.id,
                amount=points_awarded,
                tx_type="tap",
                description=(
                    f"Tap-to-earn reward ({accepted_taps} tap"
                    f"{'s' if accepted_taps != 1 else ''})"
                ),
                idempotency_key=idempotency_key,
                metadata={
                    "client_batch_id": client_batch_id,
                    "tap_count": accepted_taps,
                    "requested_tap_count": payload.tap_count,
                    "tap_reward": settings.tap_reward,
                    "energy_used": energy_used,
                    "energy_after": state.current_energy - energy_used,
                },
            )
            if created:
                locked = db.execute(
                    select(Balance)
                    .where(Balance.user_id == user.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                ).scalar_one()
                locked.total_taps = locked.total_taps + accepted_taps
                locked.updated_at = now
                db.add(
                    Tap(
                        user_id=user.id,
                        tap_date=now.date(),
                        tap_count=accepted_taps,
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
        if existing_tx is None and (existing_tap is None or existing_tap.user_id != user.id):
            raise
        db.refresh(balance)
        return _tap_response(
            db,
            user=user,
            balance=balance,
            settings=settings,
            now=now,
            state=state,
            idempotent=True,
            points_awarded=existing_tap.points_awarded if existing_tap else 0,
            tap_count=existing_tap.tap_count if existing_tap else payload.tap_count,
            transaction_id=existing_tx.id if existing_tx is not None else 0,
        )

    if created:
        # Deduct energy only for taps that were actually credited.
        user.current_energy = max(0, state.current_energy - energy_used)
        user.last_valid_tap = now
        user.total_valid_taps = int(user.total_valid_taps or 0) + accepted_taps
        user.total_tap_points = int(user.total_tap_points or 0) + points_awarded
        user.last_active_at = now
        db.flush()
    state = _energy_state(user, settings, now)
    apply_energy_state(user, state)
    db.flush()

    maybe_evaluate_referral_for_user(db, user.id)
    return _tap_response(
        db,
        user=user,
        balance=balance,
        settings=settings,
        now=now,
        state=state,
        idempotent=not created,
        points_awarded=points_awarded if created else transaction.amount,
        tap_count=accepted_taps,
        transaction_id=transaction.id,
    )
