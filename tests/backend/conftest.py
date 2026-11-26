"""Shared fixtures for Phase 4 API tests.

Environment values set here are test-only placeholders, never real secrets.
"""

from __future__ import annotations

import os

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
os.environ.setdefault("CORS_ORIGINS", "")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.orm import Session

from backend.core.config import clear_settings_cache
from backend.core.rate_limit import reset_auth_rate_limiter
from backend.db.models import User
from backend.db.session import get_sessionmaker
from backend.main import create_app

TEST_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TEST_JWT_SECRET = os.environ["JWT_SECRET_KEY"]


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
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@pytest.fixture
def client() -> TestClient:
    clear_settings_cache()
    reset_auth_rate_limiter()
    application = create_app()
    with TestClient(application) as test_client:
        yield test_client
    reset_auth_rate_limiter()
    clear_settings_cache()
