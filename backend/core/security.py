"""JWT access-token creation and verification (HS256)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import jwt

from backend.core.config import Settings, get_settings


class TokenError(ValueError):
    """Raised when a JWT is missing, malformed, or expired."""


def create_access_token(
    user_id: int,
    telegram_id: int,
    *,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> str:
    """Create a signed user access token.

    Claims: `sub` (user id as string), `tg_id`, `iat`, `exp`, `typ="user"`.
    """
    cfg = settings or get_settings()
    issued_at = now or datetime.now(timezone.utc)
    if issued_at.tzinfo is None:
        issued_at = issued_at.replace(tzinfo=timezone.utc)
    expires_at = issued_at + timedelta(minutes=cfg.JWT_EXPIRE_MINUTES)
    payload = {
        "sub": str(user_id),
        "tg_id": int(telegram_id),
        "iat": int(issued_at.timestamp()),
        "exp": expires_at,
        "typ": "user",
    }
    return jwt.encode(payload, cfg.require_jwt_secret(), algorithm=cfg.JWT_ALGORITHM)


def decode_access_token(
    token: str,
    *,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Verify a user JWT and return its claims."""
    if not (token or "").strip():
        raise TokenError("Access token is missing.")
    cfg = settings or get_settings()
    try:
        payload = jwt.decode(
            token,
            cfg.require_jwt_secret(),
            algorithms=[cfg.JWT_ALGORITHM],
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenError("Access token has expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise TokenError("Access token is invalid.") from exc

    if payload.get("typ") != "user":
        raise TokenError("Access token type is not accepted.")
    subject = payload.get("sub")
    if subject is None:
        raise TokenError("Access token is missing the subject claim.")
    try:
        payload["sub"] = str(int(subject))
    except (TypeError, ValueError) as exc:
        raise TokenError("Access token subject is invalid.") from exc
    return payload
