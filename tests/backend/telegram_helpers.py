"""Shared helpers for signing test Telegram initData payloads."""

from __future__ import annotations

import hashlib
import hmac
import itertools
import json
import time
from typing import Any
from urllib.parse import urlencode

TEST_BOT_TOKEN = "kryvex-test-bot-token-phase4-not-real"
TEST_JWT_SECRET = "kryvex-phase4-test-jwt-secret-key-do-not-use-in-production"

AUTH_URL = "/api/v1/auth/telegram"
_TELEGRAM_IDS = itertools.count(910_000_000)


def next_telegram_id() -> int:
    return next(_TELEGRAM_IDS)


def build_init_data(
    user: dict[str, Any],
    bot_token: str = TEST_BOT_TOKEN,
    *,
    auth_date: int | None = None,
    extra: dict[str, str] | None = None,
    override_hash: str | None = None,
) -> str:
    fields: dict[str, str] = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "query_id": "AAEphase9test",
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
        "username": f"user_{telegram_id}",
        "first_name": "Kryvex",
        "last_name": "Player",
        "language_code": "en",
    }
    payload.update(overrides)
    return payload
