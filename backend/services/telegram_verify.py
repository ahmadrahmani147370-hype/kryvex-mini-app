"""Official Telegram verification for the KRYVEX channel task.

A social task is marked verified only when a recorded bot /start exists or
when the official Bot API getChatMember call confirms membership. Opening a
link or submitting a form is never enough on its own.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.core.config import Settings, get_settings
from backend.db.models import TelegramBotEvent

MEMBER_STATUSES = frozenset({"creator", "administrator", "member", "restricted"})
GET_CHAT_MEMBER_URL = "https://api.telegram.org/bot{token}/getChatMember"


class ChatMemberLookup(Protocol):
    def __call__(self, bot_token: str, chat_id: str, telegram_id: int) -> dict[str, Any]:
        ...


@dataclass(frozen=True, slots=True)
class TelegramVerificationOutcome:
    verified: bool
    status: str
    evidence: dict[str, Any] = field(default_factory=dict)
    reason: str | None = None


def record_bot_start(
    session: Session,
    *,
    telegram_id: int,
    user_id: int | None = None,
    payload: dict[str, Any] | None = None,
) -> TelegramBotEvent:
    """Record a bot /start interaction. Idempotent per telegram_id."""
    existing = session.execute(
        select(TelegramBotEvent).where(
            TelegramBotEvent.telegram_id == telegram_id,
            TelegramBotEvent.event_type == "start",
        )
    ).scalar_one_or_none()
    if existing is not None:
        if user_id is not None and existing.user_id is None:
            existing.user_id = user_id
            session.flush()
        return existing

    event = TelegramBotEvent(
        user_id=user_id,
        telegram_id=telegram_id,
        event_type="start",
        payload=payload or {},
        created_at=datetime.now(timezone.utc),
    )
    try:
        with session.begin_nested():
            session.add(event)
            session.flush()
            return event
    except IntegrityError:
        existing = session.execute(
            select(TelegramBotEvent).where(
                TelegramBotEvent.telegram_id == telegram_id,
                TelegramBotEvent.event_type == "start",
            )
        ).scalar_one()
        return existing


def has_recorded_bot_start(session: Session, telegram_id: int) -> TelegramBotEvent | None:
    return session.execute(
        select(TelegramBotEvent).where(
            TelegramBotEvent.telegram_id == telegram_id,
            TelegramBotEvent.event_type == "start",
        )
    ).scalar_one_or_none()


def default_get_chat_member(bot_token: str, chat_id: str, telegram_id: int) -> dict[str, Any]:
    """Call the official Telegram Bot API getChatMember method."""
    url = GET_CHAT_MEMBER_URL.format(token=bot_token)
    with httpx.Client(timeout=10.0) as client:
        response = client.get(
            url,
            params={"chat_id": chat_id, "user_id": telegram_id},
        )
        try:
            body = response.json()
        except ValueError as exc:
            raise RuntimeError(
                f"Telegram getChatMember returned non-JSON (HTTP {response.status_code})."
            ) from exc
        if response.status_code >= 400 or not body.get("ok"):
            description = body.get("description") or f"HTTP {response.status_code}"
            raise RuntimeError(str(description))
        return body.get("result") or {}


def verify_telegram_membership(
    session: Session,
    *,
    telegram_id: int,
    user_id: int | None = None,
    settings: Settings | None = None,
    get_chat_member: Callable[[str, str, int], dict[str, Any]] | None = None,
) -> TelegramVerificationOutcome:
    """Return a verification outcome. Never marks verified on weak or missing evidence."""
    cfg = settings or get_settings()
    start_event = has_recorded_bot_start(session, telegram_id)
    if start_event is not None:
        return TelegramVerificationOutcome(
            verified=True,
            status="verified",
            evidence={
                "source": "bot_start",
                "telegram_id": telegram_id,
                "user_id": user_id or start_event.user_id,
                "started_at": start_event.created_at.isoformat()
                if start_event.created_at
                else None,
            },
        )

    bot_token = (cfg.TELEGRAM_BOT_TOKEN or "").strip()
    channel_id = (cfg.TELEGRAM_CHANNEL_ID or "").strip()
    if not bot_token or not channel_id:
        return TelegramVerificationOutcome(
            verified=False,
            status="unavailable_for_auto_verification",
            evidence={
                "source": "unconfigured",
                "bot_token_configured": bool(bot_token),
                "channel_id_configured": bool(channel_id),
            },
            reason=(
                "Automatic Telegram verification is not configured. "
                "A recorded bot /start or a getChatMember check is required."
            ),
        )

    lookup = get_chat_member or default_get_chat_member
    try:
        result = lookup(bot_token, channel_id, telegram_id)
    except Exception as exc:  # noqa: BLE001 — API/network failures must not self-verify
        return TelegramVerificationOutcome(
            verified=False,
            status="pending_verification",
            evidence={
                "source": "getChatMember",
                "chat_id": channel_id,
                "telegram_id": telegram_id,
                "error": str(exc),
            },
            reason="Telegram membership could not be confirmed yet.",
        )

    member_status = str(result.get("status") or "")
    evidence = {
        "source": "getChatMember",
        "chat_id": channel_id,
        "telegram_id": telegram_id,
        "member_status": member_status,
    }
    if member_status in MEMBER_STATUSES:
        return TelegramVerificationOutcome(
            verified=True,
            status="verified",
            evidence=evidence,
        )
    return TelegramVerificationOutcome(
        verified=False,
        status="pending_verification",
        evidence=evidence,
        reason="Telegram channel membership was not confirmed.",
    )
