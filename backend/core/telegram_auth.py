"""Telegram Mini App initData HMAC-SHA256 verification.

This module never trusts a client-supplied telegram_id or initDataUnsafe.
The only accepted input is the raw initData string signed by Telegram.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any
from urllib.parse import parse_qsl


class TelegramAuthError(ValueError):
    """Raised when Telegram initData fails validation."""


def verify_telegram_init_data(
    init_data: str,
    bot_token: str,
    *,
    max_age_seconds: int,
    now: int | None = None,
) -> dict[str, Any]:
    """Verify a Telegram Web App initData payload and return the parsed user.

    Follows Telegram's documented algorithm:

    1. Parse URL-encoded initData (keeping blank values).
    2. Require `hash`, `auth_date`, and a `user` JSON object with an integer `id`.
    3. Reject stale or far-future `auth_date` values.
    4. Build `data_check_string` from sorted `key=value` pairs excluding `hash`.
    5. `secret_key = HMAC_SHA256(key="WebAppData", msg=bot_token)`.
    6. `expected_hash = HMAC_SHA256(key=secret_key, msg=data_check_string)`.
    7. Compare hashes in constant time with `hmac.compare_digest`.
    """
    if not (bot_token or "").strip():
        raise TelegramAuthError("Telegram bot token is not configured.")
    if not (init_data or "").strip():
        raise TelegramAuthError("initData is required.")

    parsed = dict(parse_qsl(init_data, keep_blank_values=True))

    received_hash = parsed.get("hash")
    if not received_hash:
        raise TelegramAuthError("initData is missing the hash field.")

    auth_date_raw = parsed.get("auth_date")
    if auth_date_raw is None or auth_date_raw == "":
        raise TelegramAuthError("initData is missing the auth_date field.")
    try:
        auth_date = int(auth_date_raw)
    except (TypeError, ValueError) as exc:
        raise TelegramAuthError("initData auth_date is invalid.") from exc

    current_ts = int(time.time()) if now is None else int(now)
    if current_ts - auth_date > int(max_age_seconds):
        raise TelegramAuthError("initData has expired.")
    if auth_date > current_ts + 60:
        raise TelegramAuthError("initData auth_date is in the future.")

    user_raw = parsed.get("user")
    if not user_raw:
        raise TelegramAuthError("initData is missing the user field.")
    try:
        user = json.loads(user_raw)
    except json.JSONDecodeError as exc:
        raise TelegramAuthError("initData user field is not valid JSON.") from exc
    if not isinstance(user, dict):
        raise TelegramAuthError("initData user field must be a JSON object.")
    if not isinstance(user.get("id"), int):
        raise TelegramAuthError("initData user.id must be an integer.")

    data_check_string = "\n".join(
        f"{key}={value}" for key, value in sorted(parsed.items()) if key != "hash"
    )
    secret_key = hmac.new(
        b"WebAppData",
        bot_token.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    expected_hash = hmac.new(
        secret_key,
        data_check_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected_hash, received_hash):
        raise TelegramAuthError("initData hash is invalid.")

    return user



def extract_start_param(init_data: str) -> str | None:
    """Return the signed start_param from a verified initData string, if present."""
    if not (init_data or "").strip():
        return None
    parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    value = (parsed.get("start_param") or "").strip()
    return value or None
