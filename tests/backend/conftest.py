"""Shared fixtures for KRYVEX backend API tests.

Environment values set here are test-only placeholders, never real secrets.
"""

from __future__ import annotations

import os
import secrets
import string
from collections.abc import Iterator

# Force test-only placeholders so a host-provided bot token or JWT secret
# cannot make signed initData fail verification. These values are not real secrets.
os.environ["TELEGRAM_BOT_TOKEN"] = "kryvex-test-bot-token-phase4-not-real"
os.environ["JWT_SECRET_KEY"] = (
    "kryvex-phase4-test-jwt-secret-key-do-not-use-in-production"
)
os.environ["JWT_ALGORITHM"] = "HS256"
os.environ["JWT_EXPIRE_MINUTES"] = "1440"
os.environ["TELEGRAM_AUTH_MAX_AGE_SECONDS"] = "300"
os.environ["RATE_LIMIT_AUTH_PER_MINUTE"] = "20"
os.environ["TELEGRAM_CHANNEL_ID"] = ""
os.environ["TELEGRAM_BOT_USERNAME"] = ""
os.environ["MINI_APP_URL"] = ""
os.environ["TELEGRAM_WEBHOOK_SECRET"] = "kryvex-test-webhook-secret-not-real"
os.environ["ADMIN_SESSION_SECRET"] = ""
os.environ["ADMIN_JWT_EXPIRE_MINUTES"] = "480"
os.environ["RATE_LIMIT_ADMIN_LOGIN_PER_MINUTE"] = "10"
os.environ.setdefault("CORS_ORIGINS", "")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.core.config import clear_settings_cache
from backend.core.rate_limit import reset_admin_login_rate_limiter, reset_auth_rate_limiter
from backend.core.security import create_access_token
from backend.db.models import Balance, FraudScore, SystemSetting, User
from backend.db.session import get_sessionmaker
from backend.main import create_app

TEST_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TEST_JWT_SECRET = os.environ["JWT_SECRET_KEY"]


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def db_session() -> Session:
    session = get_sessionmaker()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@pytest.fixture
def created_telegram_ids() -> list[int]:
    ids: list[int] = []
    yield ids
    if not ids:
        return
    session = get_sessionmaker()()
    try:
        session.execute(delete(User).where(User.telegram_id.in_(ids)))
        session.commit()
    except IntegrityError:
        # Immutable transactions.user_id is ON DELETE RESTRICT, so users who
        # received ledger credits cannot be removed. Anonymize them instead.
        session.rollback()
        users = session.execute(select(User).where(User.telegram_id.in_(ids))).scalars().all()
        for user in users:
            user.telegram_id = -abs(int(user.id)) - 1_000_000_000_000
            user.referral_code = f"del_{user.id}_{secrets.token_hex(6)}"
            user.username = None
            user.status = "suspended"
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@pytest.fixture
def client() -> TestClient:
    clear_settings_cache()
    reset_auth_rate_limiter()
    reset_admin_login_rate_limiter()
    application = create_app()
    with TestClient(application) as test_client:
        yield test_client
    reset_auth_rate_limiter()
    reset_admin_login_rate_limiter()
    clear_settings_cache()


@pytest.fixture
def player(db_session: Session, created_telegram_ids: list[int]) -> dict:
    """Insert a real user with balance and fraud score, and issue a JWT."""
    telegram_id = secrets.randbelow(1_000_000_000) + 800_000_000
    created_telegram_ids.append(telegram_id)
    alphabet = string.ascii_uppercase + string.digits
    referral_code = "KV" + "".join(secrets.choice(alphabet) for _ in range(10))
    user = User(
        telegram_id=telegram_id,
        username=f"player_{telegram_id}",
        first_name="Phase",
        last_name="Tester",
        referral_code=referral_code,
    )
    db_session.add(user)
    db_session.flush()
    db_session.add(Balance(user_id=user.id, current_points=0, total_earned=0, total_taps=0))
    db_session.add(FraudScore(user_id=user.id, score=0, risk_level="low", signals={}))
    db_session.commit()
    db_session.refresh(user)
    token = create_access_token(user.id, user.telegram_id)
    return {
        "user": user,
        "token": token,
        "headers": auth_header(token),
        "telegram_id": telegram_id,
    }


@pytest.fixture
def restore_system_settings(db_session: Session) -> Iterator[None]:
    """Restore system_settings values changed during a test."""
    snapshot = {
        row.key: row.value
        for row in db_session.execute(select(SystemSetting)).scalars().all()
    }
    yield
    db_session.expire_all()
    current = {
        row.key: row
        for row in db_session.execute(select(SystemSetting)).scalars().all()
    }
    for key, value in snapshot.items():
        row = current.get(key)
        if row is not None:
            row.value = value
    db_session.commit()
