"""Telegram bot webhook protected by X-Telegram-Bot-Api-Secret-Token."""

from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from backend.api.deps import get_db
from backend.core.config import MissingSecretError, get_settings
from bot.bot import handle_start_update

router = APIRouter(prefix="/bot", tags=["bot"])


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Invalid Telegram webhook secret.",
    )


@router.post("/webhook")
def telegram_bot_webhook(
    request: Request,
    payload: dict[str, Any],
    db: Session = Depends(get_db, scope="function"),
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> dict[str, Any]:
    settings = get_settings()
    try:
        expected = settings.require_webhook_secret()
    except MissingSecretError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    received = x_telegram_bot_api_secret_token or ""
    if not received or not hmac.compare_digest(received, expected):
        raise _unauthorized()

    # Always acknowledge well-formed, authenticated updates so Telegram does not retry.
    result = handle_start_update(db, payload)
    return {"ok": True, "result": result}
