"""Telegram Mini App authentication, current-user profile, and public game config."""

from __future__ import annotations

import secrets
import string
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.api.deps import get_current_user, get_db, get_user_balance
from backend.api.routes.taps import build_energy_summary
from backend.api.schemas import (
    AuthResponse,
    BalanceSummary,
    MeResponse,
    PublicConfigResponse,
    TelegramAuthRequest,
    UserSummary,
)
from backend.core.config import MissingSecretError, get_settings
from backend.core.rate_limit import rate_limit_auth
from backend.core.security import create_access_token
from backend.core.telegram_auth import (
    TelegramAuthError,
    extract_start_param,
    verify_telegram_init_data,
)
from backend.db.models import Balance, FraudScore, SystemSetting, User
from backend.services.referrals import attribute_referral

router = APIRouter(tags=["auth"])

_RESTRICTED_STATUSES = frozenset({"banned", "suspended"})
_REFERRAL_ALPHABET = string.ascii_uppercase + string.digits
_DEFAULT_DISCLAIMER = (
    "Game points are off-chain and have no guaranteed monetary value. "
    "KRYVEX does not include TON integration and does not promise an airdrop."
)

# Fallback values used only when a system_settings row has not been seeded yet.
# They match the published product rules: unlimited energy-based taps, no default cooldown.
_PUBLIC_CONFIG_DEFAULTS: dict[str, Any] = {
    "tap_reward_points": 1,
    "daily_tap_limit": None,
    "tap_cooldown_ms": 0,
    "max_taps_per_minute": 1000,
    "hourly_earning_rate": 100,
    "hourly_earning_max_hours": 8,
    "daily_checkin_points": 500,
    "max_energy": 1000,
    "energy_per_tap": 1,
    "energy_regen_seconds": 3,
    "tapping_enabled": True,
    "referral_reward_points": 2000,
    "proposed_total_supply": 1_000_000_000,
    "points_have_monetary_value": False,
    "ton_integration_enabled": False,
    "airdrop_enabled": False,
}


class AccountRestrictedError(Exception):
    def __init__(self, account_status: str) -> None:
        self.account_status = account_status
        super().__init__(account_status)


def _unique_referral_code(db: Session) -> str:
    for _ in range(24):
        code = "KV" + "".join(secrets.choice(_REFERRAL_ALPHABET) for _ in range(8))
        exists = db.execute(select(User.id).where(User.referral_code == code)).first()
        if exists is None:
            return code
    raise RuntimeError("Could not generate a unique referral code.")


def _ensure_balance_and_fraud_score(db: Session, user_id: int) -> None:
    if db.get(Balance, user_id) is None:
        db.add(Balance(user_id=user_id))
    fraud = db.execute(
        select(FraudScore).where(FraudScore.user_id == user_id)
    ).scalar_one_or_none()
    if fraud is None:
        db.add(FraudScore(user_id=user_id))


def _get_or_create_telegram_user(
    db: Session, tg_user: dict[str, Any], start_param: str | None = None
) -> User:
    telegram_id = int(tg_user["id"])
    now = datetime.now(timezone.utc)

    existing = db.execute(
        select(User).where(User.telegram_id == telegram_id).with_for_update()
    ).scalar_one_or_none()
    if existing is not None:
        if existing.status in _RESTRICTED_STATUSES:
            raise AccountRestrictedError(existing.status)
        existing.username = tg_user.get("username")
        existing.first_name = tg_user.get("first_name")
        existing.last_name = tg_user.get("last_name")
        existing.last_active_at = now
        existing.updated_at = now
        _ensure_balance_and_fraud_score(db, existing.id)
        db.flush()
        return existing

    user = User(
        telegram_id=telegram_id,
        username=tg_user.get("username"),
        first_name=tg_user.get("first_name"),
        last_name=tg_user.get("last_name"),
        referral_code=_unique_referral_code(db),
        last_active_at=now,
    )
    try:
        with db.begin_nested():
            db.add(user)
            db.flush()
    except IntegrityError:
        # A concurrent request may have created the same telegram_id.
        raced = db.execute(
            select(User).where(User.telegram_id == telegram_id).with_for_update()
        ).scalar_one_or_none()
        if raced is None:
            raise
        if raced.status in _RESTRICTED_STATUSES:
            raise AccountRestrictedError(raced.status)
        raced.username = tg_user.get("username")
        raced.first_name = tg_user.get("first_name")
        raced.last_name = tg_user.get("last_name")
        raced.last_active_at = now
        raced.updated_at = now
        _ensure_balance_and_fraud_score(db, raced.id)
        db.flush()
        return raced

    db.add(Balance(user_id=user.id))
    db.add(FraudScore(user_id=user.id))
    db.flush()
    if start_param:
        attribute_referral(db, user, start_param)
        db.flush()
    return user


def _setting_value(settings_map: dict[str, Any], key: str) -> Any:
    if key in settings_map:
        return settings_map[key]
    return _PUBLIC_CONFIG_DEFAULTS[key]


def _as_int(value: Any, default: int) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_optional_int(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    return default


def build_public_config(db: Session) -> PublicConfigResponse:
    rows = db.execute(select(SystemSetting)).scalars().all()
    settings_map = {row.key: row.value for row in rows}

    supply = _as_int(
        _setting_value(settings_map, "proposed_total_supply"),
        1_000_000_000,
    )
    tap_reward = max(1, _as_int(_setting_value(settings_map, "tap_reward_points"), 1))
    return PublicConfigResponse(
        tap_reward=tap_reward,
        points_per_tap=tap_reward,
        max_energy=max(1, _as_int(_setting_value(settings_map, "max_energy"), 1000)),
        energy_per_tap=max(1, _as_int(_setting_value(settings_map, "energy_per_tap"), 1)),
        energy_regen_seconds=max(
            1, _as_int(_setting_value(settings_map, "energy_regen_seconds"), 3)
        ),
        tapping_enabled=_as_bool(_setting_value(settings_map, "tapping_enabled"), True),
        daily_tap_limit=_as_optional_int(
            settings_map["daily_tap_limit"]
            if "daily_tap_limit" in settings_map
            else _PUBLIC_CONFIG_DEFAULTS["daily_tap_limit"]
        ),
        tap_cooldown_ms=_as_int(_setting_value(settings_map, "tap_cooldown_ms"), 0),
        max_taps_per_minute=_as_int(
            _setting_value(settings_map, "max_taps_per_minute"), 1000
        ),
        hourly_earn_rate=_as_int(
            _setting_value(settings_map, "hourly_earning_rate"), 100
        ),
        max_earn_hours=_as_int(
            _setting_value(settings_map, "hourly_earning_max_hours"), 8
        ),
        daily_checkin_reward=_as_int(
            _setting_value(settings_map, "daily_checkin_points"), 500
        ),
        referral_reward=_as_int(
            _setting_value(settings_map, "referral_reward_points"), 2000
        ),
        proposed_total_supply=supply,
        proposed_total_supply_label=f"{supply:,} KRYVEX",
        points_have_monetary_value=_as_bool(
            _setting_value(settings_map, "points_have_monetary_value"), False
        ),
        ton_integration_enabled=_as_bool(
            _setting_value(settings_map, "ton_integration_enabled"), False
        ),
        airdrop_enabled=_as_bool(_setting_value(settings_map, "airdrop_enabled"), False),
        disclaimer=_DEFAULT_DISCLAIMER,
    )


@router.post(
    "/auth/telegram",
    response_model=AuthResponse,
    dependencies=[Depends(rate_limit_auth)],
)
def authenticate_telegram(
    payload: TelegramAuthRequest,
    db: Session = Depends(get_db, scope="function"),
) -> AuthResponse:
    settings = get_settings()
    try:
        bot_token = settings.require_telegram_bot_token()
        settings.require_jwt_secret()
        telegram_user = verify_telegram_init_data(
            payload.init_data,
            bot_token,
            max_age_seconds=settings.TELEGRAM_AUTH_MAX_AGE_SECONDS,
        )
        start_param = extract_start_param(payload.init_data) or payload.start_param
        user = _get_or_create_telegram_user(db, telegram_user, start_param=start_param)
        access_token = create_access_token(
            user.id,
            user.telegram_id,
            settings=settings,
        )
    except MissingSecretError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    except TelegramAuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc
    except AccountRestrictedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"This account is {exc.account_status}.",
        ) from exc

    balance = get_user_balance(db, user)
    return AuthResponse(
        access_token=access_token,
        token_type="bearer",
        expires_in=settings.jwt_expire_seconds,
        user=UserSummary.model_validate(user),
        balance=BalanceSummary.model_validate(balance),
        energy=build_energy_summary(db, user),
    )


@router.get("/auth/me", response_model=MeResponse)
def read_me(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> MeResponse:
    balance = get_user_balance(db, current_user)
    return MeResponse(
        user=UserSummary.model_validate(current_user),
        balance=BalanceSummary.model_validate(balance),
        energy=build_energy_summary(db, current_user),
    )


@router.get("/config/public", response_model=PublicConfigResponse, tags=["config"])
def read_public_config(db: Session = Depends(get_db, scope="function")) -> PublicConfigResponse:
    return build_public_config(db)
