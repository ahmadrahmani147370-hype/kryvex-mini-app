"""Real PostgreSQL tests for the KRYVEX Phase 4 FastAPI authentication API.

These tests use FastAPI's TestClient against a live PostgreSQL database.
They do not mock HMAC verification, JWT signing, or database writes.
"""

from __future__ import annotations

import hashlib
import hmac
import itertools
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.core.config import get_settings
from backend.core.rate_limit import reset_auth_rate_limiter
from backend.db.models import Balance, FraudScore, User
from backend.db.seed import seed_defaults
TEST_BOT_TOKEN = "kryvex-test-bot-token-phase4-not-real"
TEST_JWT_SECRET = "kryvex-phase4-test-jwt-secret-key-do-not-use-in-production"

HEALTH_URL = "/api/v1/health"
AUTH_URL = "/api/v1/auth/telegram"
ME_URL = "/api/v1/auth/me"
CONFIG_URL = "/api/v1/config/public"


_TELEGRAM_IDS = itertools.count(900_000_000)


def _next_telegram_id() -> int:
    return next(_TELEGRAM_IDS)


def build_init_data(
    user: dict[str, Any],
    bot_token: str = TEST_BOT_TOKEN,
    *,
    auth_date: int | None = None,
    extra: dict[str, str] | None = None,
    override_hash: str | None = None,
) -> str:
    """Build a Telegram Mini App initData string signed with HMAC-SHA256."""
    fields: dict[str, str] = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "query_id": "AAEphase4test",
        "user": json.dumps(user, separators=(",", ":"), ensure_ascii=False),
    }
    if extra:
        fields.update(extra)
    data_check_string = "\n".join(
        f"{key}={value}" for key, value in sorted(fields.items()) if key != "hash"
    )
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    digest = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    fields["hash"] = override_hash if override_hash is not None else digest
    return urlencode(fields)


def sample_user(telegram_id: int, **overrides: Any) -> dict[str, Any]:
    payload = {
        "id": telegram_id,
        "username": "kryvex_tester",
        "first_name": "Kryvex",
        "last_name": "Player",
        "language_code": "en",
    }
    payload.update(overrides)
    return payload


def auth_json(init_data: str) -> dict[str, str]:
    return {"init_data": init_data}


def count_users(db: Session, telegram_id: int) -> int:
    return int(
        db.execute(
            select(func.count()).select_from(User).where(User.telegram_id == telegram_id)
        ).scalar_one()
    )


def get_user(db: Session, telegram_id: int) -> User:
    user = db.execute(select(User).where(User.telegram_id == telegram_id)).scalar_one()
    db.refresh(user)
    return user


def test_health_returns_200_with_database_connected(client: TestClient) -> None:
    response = client.get(HEALTH_URL)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ok"
    assert body["database"] == "connected"
    assert body["service"] == "kryvex-api"
    assert response.headers.get("X-Content-Type-Options") == "nosniff"
    assert response.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"


def test_telegram_auth_creates_user_balance_and_fraud_score(
    client: TestClient,
    db_session: Session,
    created_telegram_ids: list[int],
) -> None:
    telegram_id = _next_telegram_id()
    created_telegram_ids.append(telegram_id)
    init_data = build_init_data(sample_user(telegram_id, username="phase4_new"))

    response = client.post(AUTH_URL, json=auth_json(init_data))
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 1440 * 60
    assert body["access_token"]
    assert body["user"]["telegram_id"] == telegram_id
    assert body["user"]["username"] == "phase4_new"
    assert body["user"]["first_name"] == "Kryvex"
    assert body["user"]["last_name"] == "Player"
    assert body["user"]["status"] == "active"
    assert body["user"]["referral_code"].startswith("KV")
    assert body["balance"] == {"current_points": 0, "total_earned": 0, "total_taps": 0}

    claims = jwt.decode(body["access_token"], TEST_JWT_SECRET, algorithms=["HS256"])
    assert claims["sub"] == str(body["user"]["id"])
    assert claims["tg_id"] == telegram_id
    assert claims["typ"] == "user"
    assert "iat" in claims and "exp" in claims

    db_session.expire_all()
    user = get_user(db_session, telegram_id)
    assert user.id == body["user"]["id"]
    assert user.referral_code == body["user"]["referral_code"]
    balance = db_session.get(Balance, user.id)
    assert balance is not None
    assert balance.current_points == 0
    fraud = db_session.execute(
        select(FraudScore).where(FraudScore.user_id == user.id)
    ).scalar_one()
    assert fraud.score == 0
    assert fraud.risk_level == "low"

    me = client.get(ME_URL, headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200, me.text
    assert me.json()["user"]["id"] == user.id
    assert me.json()["balance"]["current_points"] == 0


def test_repeat_login_updates_profile_without_duplicating_rows(
    client: TestClient,
    db_session: Session,
    created_telegram_ids: list[int],
) -> None:
    telegram_id = _next_telegram_id()
    created_telegram_ids.append(telegram_id)

    first = client.post(
        AUTH_URL,
        json=auth_json(
            build_init_data(
                sample_user(
                    telegram_id,
                    username="alice",
                    first_name="Alice",
                    last_name="One",
                )
            )
        ),
    )
    assert first.status_code == 200, first.text
    first_body = first.json()
    user_id = first_body["user"]["id"]
    referral_code = first_body["user"]["referral_code"]

    db_session.expire_all()
    user = get_user(db_session, telegram_id)
    original_last_active = user.last_active_at
    # Move last_active_at into the past so the second login is visibly later.
    user.last_active_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    db_session.commit()

    second = client.post(
        AUTH_URL,
        json=auth_json(
            build_init_data(
                sample_user(
                    telegram_id,
                    username="alice2",
                    first_name="Alicia",
                    last_name="Two",
                )
            )
        ),
    )
    assert second.status_code == 200, second.text
    second_body = second.json()
    assert second_body["user"]["id"] == user_id
    assert second_body["user"]["referral_code"] == referral_code
    assert second_body["user"]["username"] == "alice2"
    assert second_body["user"]["first_name"] == "Alicia"
    assert second_body["user"]["last_name"] == "Two"
    assert second_body["access_token"]

    db_session.expire_all()
    assert count_users(db_session, telegram_id) == 1
    user = get_user(db_session, telegram_id)
    assert user.username == "alice2"
    assert user.first_name == "Alicia"
    assert user.last_name == "Two"
    assert user.last_active_at is not None
    if original_last_active is not None:
        assert user.last_active_at > original_last_active - timedelta(minutes=5)
    # last_active_at must have been refreshed after we backdated it.
    assert user.last_active_at > datetime.now(timezone.utc) - timedelta(minutes=1)

    balances = db_session.execute(
        select(func.count()).select_from(Balance).where(Balance.user_id == user_id)
    ).scalar_one()
    fraud_rows = db_session.execute(
        select(func.count()).select_from(FraudScore).where(FraudScore.user_id == user_id)
    ).scalar_one()
    assert int(balances) == 1
    assert int(fraud_rows) == 1


@pytest.mark.parametrize(
    "tamper",
    [
        "altered_user_id",
        "bad_hash",
        "wrong_bot_token",
    ],
)
def test_tampered_init_data_returns_401(
    client: TestClient,
    created_telegram_ids: list[int],
    tamper: str,
) -> None:
    telegram_id = _next_telegram_id()
    created_telegram_ids.append(telegram_id)
    user = sample_user(telegram_id)

    if tamper == "altered_user_id":
        signed = build_init_data(user)
        parsed = dict(parse_qsl(signed, keep_blank_values=True))
        altered_user = sample_user(telegram_id + 1)
        parsed["user"] = json.dumps(altered_user, separators=(",", ":"))
        init_data = urlencode(parsed)
    elif tamper == "bad_hash":
        init_data = build_init_data(user, override_hash="0" * 64)
    else:
        init_data = build_init_data(user, bot_token="definitely-the-wrong-bot-token")

    response = client.post(AUTH_URL, json=auth_json(init_data))
    assert response.status_code == 401, response.text
    assert "hash" in response.json()["detail"].lower() or "invalid" in response.json()["detail"].lower()


def test_expired_auth_date_returns_401(
    client: TestClient,
    created_telegram_ids: list[int],
) -> None:
    telegram_id = _next_telegram_id()
    created_telegram_ids.append(telegram_id)
    expired_at = int(time.time()) - (get_settings().TELEGRAM_AUTH_MAX_AGE_SECONDS + 1)
    init_data = build_init_data(sample_user(telegram_id), auth_date=expired_at)
    response = client.post(AUTH_URL, json=auth_json(init_data))
    assert response.status_code == 401, response.text
    assert "expired" in response.json()["detail"].lower()


def test_me_rejects_missing_invalid_and_expired_tokens(
    client: TestClient,
    db_session: Session,
    created_telegram_ids: list[int],
) -> None:
    missing = client.get(ME_URL)
    assert missing.status_code == 401, missing.text

    invalid = client.get(ME_URL, headers={"Authorization": "Bearer not-a-real-token"})
    assert invalid.status_code == 401, invalid.text

    telegram_id = _next_telegram_id()
    created_telegram_ids.append(telegram_id)
    created = client.post(AUTH_URL, json=auth_json(build_init_data(sample_user(telegram_id))))
    assert created.status_code == 200, created.text
    user_id = created.json()["user"]["id"]

    expired = jwt.encode(
        {
            "sub": str(user_id),
            "tg_id": telegram_id,
            "iat": int((datetime.now(timezone.utc) - timedelta(hours=2)).timestamp()),
            "exp": datetime.now(timezone.utc) - timedelta(minutes=1),
            "typ": "user",
        },
        TEST_JWT_SECRET,
        algorithm="HS256",
    )
    expired_response = client.get(ME_URL, headers={"Authorization": f"Bearer {expired}"})
    assert expired_response.status_code == 401, expired_response.text
    assert "expired" in expired_response.json()["detail"].lower()


def test_me_returns_live_profile_and_balance(
    client: TestClient,
    db_session: Session,
    created_telegram_ids: list[int],
) -> None:
    telegram_id = _next_telegram_id()
    created_telegram_ids.append(telegram_id)
    created = client.post(
        AUTH_URL,
        json=auth_json(
            build_init_data(
                sample_user(telegram_id, username="live_profile", first_name="Live")
            )
        ),
    )
    assert created.status_code == 200, created.text
    token = created.json()["access_token"]
    user_id = created.json()["user"]["id"]

    db_session.expire_all()
    balance = db_session.get(Balance, user_id)
    assert balance is not None
    balance.current_points = 42
    balance.total_earned = 42
    balance.total_taps = 7
    db_session.commit()

    me = client.get(ME_URL, headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200, me.text
    body = me.json()
    assert body["user"]["id"] == user_id
    assert body["user"]["telegram_id"] == telegram_id
    assert body["user"]["username"] == "live_profile"
    assert body["user"]["first_name"] == "Live"
    assert body["balance"] == {
        "current_points": 42,
        "total_earned": 42,
        "total_taps": 7,
    }


@pytest.mark.parametrize("account_status", ["banned", "suspended"])
def test_restricted_users_receive_403_on_auth_and_me(
    client: TestClient,
    db_session: Session,
    created_telegram_ids: list[int],
    account_status: str,
) -> None:
    telegram_id = _next_telegram_id()
    created_telegram_ids.append(telegram_id)
    created = client.post(AUTH_URL, json=auth_json(build_init_data(sample_user(telegram_id))))
    assert created.status_code == 200, created.text
    token = created.json()["access_token"]

    db_session.expire_all()
    user = get_user(db_session, telegram_id)
    user.status = account_status
    db_session.commit()

    retry = client.post(AUTH_URL, json=auth_json(build_init_data(sample_user(telegram_id))))
    assert retry.status_code == 403, retry.text
    assert account_status in retry.json()["detail"]

    me = client.get(ME_URL, headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 403, me.text
    assert account_status in me.json()["detail"]


def test_public_config_returns_unlimited_slow_tap_settings(
    client: TestClient,
    db_session: Session,
) -> None:
    seed_defaults(db_session)
    db_session.commit()

    response = client.get(CONFIG_URL)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["daily_tap_limit"] is None
    assert body["tap_cooldown_ms"] == 0
    assert body["max_taps_per_minute"] == 1000
    assert body["tap_reward"] == 1
    assert body["points_per_tap"] == 1
    assert body["max_energy"] == 1000
    assert body["energy_per_tap"] == 1
    assert body["energy_regen_seconds"] == 3
    assert body["tapping_enabled"] is True
    assert body["hourly_earn_rate"] == 100
    assert body["max_earn_hours"] == 8
    assert body["daily_checkin_reward"] == 500
    assert body["referral_reward"] == 2000
    assert body["proposed_total_supply"] == 1_000_000_000
    assert body["proposed_total_supply_label"] == "1,000,000,000 KRYVEX"
    assert body["points_have_monetary_value"] is False
    assert body["ton_integration_enabled"] is False
    assert body["airdrop_enabled"] is False
    assert "off-chain" in body["disclaimer"].lower()
    assert "no guaranteed monetary value" in body["disclaimer"].lower()


def test_auth_rate_limiter_returns_429_with_retry_after(client: TestClient) -> None:
    reset_auth_rate_limiter()
    limit = get_settings().RATE_LIMIT_AUTH_PER_MINUTE
    # Send well-formed but invalid initData so requests still hit the limiter.
    payload = auth_json("hash=00&auth_date=1&user=%7B%7D")
    statuses = []
    last = None
    for _ in range(limit + 1):
        last = client.post(AUTH_URL, json=payload)
        statuses.append(last.status_code)
    assert last is not None
    assert statuses[:limit] == [401] * limit
    assert last.status_code == 429, last.text
    assert "Retry-After" in last.headers
    retry_after = int(last.headers["Retry-After"])
    assert retry_after >= 1
    assert "too many" in last.json()["detail"].lower()
