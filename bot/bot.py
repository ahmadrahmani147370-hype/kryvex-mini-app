"""Official KRYVEX Telegram bot: /start, referral deep links, and notifications.

Supports webhook mode (best for free web hosting — no VPS or Termux) and a
long-polling runner (`python -m bot.bot`) for local testing.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.core.config import MissingSecretError, get_settings
from backend.db.models import Balance, FraudScore, TelegramBotEvent, User
from backend.db.session import session_scope
from backend.services.referrals import attribute_referral

logger = logging.getLogger(__name__)

TELEGRAM_API_BASE = "https://api.telegram.org"
SendMessageFn = Callable[[str, int, str, dict[str, Any] | None], dict[str, Any]]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _unique_referral_code(db: Session) -> str:
    import secrets
    import string

    alphabet = string.ascii_uppercase + string.digits
    for _ in range(24):
        code = "KV" + "".join(secrets.choice(alphabet) for _ in range(8))
        exists = db.execute(select(User.id).where(User.referral_code == code)).first()
        if exists is None:
            return code
    raise RuntimeError("Could not generate a unique referral code.")


def record_bot_start_event(
    db: Session,
    *,
    telegram_id: int,
    user_id: int | None,
    payload: dict[str, Any] | None = None,
) -> TelegramBotEvent:
    """Record a /start interaction once per telegram_id (used by Phase 8 verification)."""
    existing = db.execute(
        select(TelegramBotEvent).where(
            TelegramBotEvent.telegram_id == telegram_id,
            TelegramBotEvent.event_type == "start",
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.user_id is None and user_id is not None:
            existing.user_id = user_id
        return existing
    event = TelegramBotEvent(
        user_id=user_id,
        telegram_id=telegram_id,
        event_type="start",
        payload=payload or {},
    )
    try:
        with db.begin_nested():
            db.add(event)
            db.flush()
            return event
    except IntegrityError:
        existing = db.execute(
            select(TelegramBotEvent).where(
                TelegramBotEvent.telegram_id == telegram_id,
                TelegramBotEvent.event_type == "start",
            )
        ).scalar_one_or_none()
        if existing is None:
            raise
        return existing


def get_or_create_bot_user(db: Session, tg_from: dict[str, Any]) -> tuple[User, bool]:
    """Create a KRYVEX user from an official Telegram Bot API `from` object."""
    telegram_id = int(tg_from["id"])
    now = _utcnow()
    existing = db.execute(
        select(User).where(User.telegram_id == telegram_id).with_for_update()
    ).scalar_one_or_none()
    if existing is not None:
        existing.username = tg_from.get("username", existing.username)
        existing.first_name = tg_from.get("first_name", existing.first_name)
        existing.last_name = tg_from.get("last_name", existing.last_name)
        existing.last_active_at = now
        existing.updated_at = now
        if db.get(Balance, existing.id) is None:
            db.add(Balance(user_id=existing.id))
        fraud = db.execute(
            select(FraudScore).where(FraudScore.user_id == existing.id)
        ).scalar_one_or_none()
        if fraud is None:
            db.add(FraudScore(user_id=existing.id))
        db.flush()
        return existing, False

    user = User(
        telegram_id=telegram_id,
        username=tg_from.get("username"),
        first_name=tg_from.get("first_name"),
        last_name=tg_from.get("last_name"),
        referral_code=_unique_referral_code(db),
        last_active_at=now,
    )
    db.add(user)
    db.flush()
    db.add(Balance(user_id=user.id))
    db.add(FraudScore(user_id=user.id))
    db.flush()
    return user, True


def parse_start_payload(text: str | None) -> str | None:
    """Return the deep-link payload after `/start`, if any."""
    if not text:
        return None
    parts = text.strip().split(maxsplit=1)
    if not parts or parts[0].split("@", 1)[0] != "/start":
        return None
    if len(parts) < 2:
        return None
    return parts[1].strip() or None


def build_welcome_reply(first_name: str | None = None) -> tuple[str, dict[str, Any] | None]:
    """Return (message_text, reply_markup_or_none). Never invents a Mini App URL."""
    settings = get_settings()
    name = (first_name or "player").strip() or "player"
    mini_app_url = settings.mini_app_url()
    text = (
        f"Welcome to KRYVEX, {name}!\n\n"
        "Tap the official mascot, complete daily missions, and invite friends. "
        "Game points are off-chain and have no guaranteed monetary value."
    )
    if not mini_app_url:
        return (
            text
            + "\n\nThe Mini App open button will appear once MINI_APP_URL is configured.",
            None,
        )
    markup = {
        "inline_keyboard": [
            [{"text": "Open KRYVEX Game", "web_app": {"url": mini_app_url}}]
        ]
    }
    return text, markup


def send_telegram_message(
    bot_token: str,
    chat_id: int,
    text: str,
    reply_markup: dict[str, Any] | None = None,
    *,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Send a message through the official Telegram Bot API."""
    url = f"{TELEGRAM_API_BASE}/bot{bot_token}/sendMessage"
    payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    if client is not None:
        response = client.post(url, json=payload, timeout=20)
        response.raise_for_status()
        return response.json()
    with httpx.Client(timeout=20) as owned:
        response = owned.post(url, json=payload)
        response.raise_for_status()
        return response.json()


def handle_start_update(
    db: Session,
    update: dict[str, Any],
    *,
    send_message: SendMessageFn | None = None,
) -> dict[str, Any]:
    """Process a Telegram update that may contain `/start` (with optional ref code)."""
    message = update.get("message") or update.get("edited_message") or {}
    tg_from = message.get("from") or {}
    chat = message.get("chat") or {}
    text = message.get("text") or ""
    if not isinstance(tg_from, dict) or "id" not in tg_from:
        return {"handled": False, "reason": "missing_from"}
    if not text.startswith("/start"):
        return {"handled": False, "reason": "not_start"}

    telegram_id = int(tg_from["id"])
    chat_id = int(chat.get("id") or telegram_id)
    start_param = parse_start_payload(text)
    user, created = get_or_create_bot_user(db, tg_from)
    if created and start_param:
        attribute_referral(db, user, start_param)
    record_bot_start_event(
        db,
        telegram_id=telegram_id,
        user_id=user.id,
        payload={"text": text, "update_id": update.get("update_id")},
    )
    welcome, markup = build_welcome_reply(user.first_name)
    settings = get_settings()
    token = settings.require_telegram_bot_token()
    sender = send_message or send_telegram_message
    send_error = None
    api_result: dict = {}
    try:
        api_result = sender(token, chat_id, welcome, markup) or {}
    except Exception as exc:  # noqa: BLE001 — persist the start event even if Telegram send fails
        send_error = str(exc)
        api_result = {"ok": False, "error": send_error}
    return {
        "handled": True,
        "created": created,
        "user_id": user.id,
        "telegram_id": telegram_id,
        "start_param": start_param,
        "telegram_api": api_result,
        "reply_markup": markup,
        "text": welcome,
        "send_error": send_error,
    }


def send_daily_checkin_reminder(
    telegram_id: int,
    *,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    token = settings.require_telegram_bot_token()
    text = (
        "Your KRYVEX daily check-in is ready. Open the Mini App to claim it: "
        "500 points on day 1, more for every day in a row, and 2,000 on day 7. "
        "In-app points, not crypto."
    )
    _welcome, markup = build_welcome_reply()
    return send_telegram_message(token, telegram_id, text, markup, client=client)


def send_earning_ready_notification(
    telegram_id: int,
    *,
    points: int | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    token = settings.require_telegram_bot_token()
    if points is not None:
        text = (
            f"Your KRYVEX automatic earning session has points ready to collect "
            f"({points} pts). Open the Mini App and tap Collect."
        )
    else:
        text = (
            "Your KRYVEX automatic earning session has points ready to collect. "
            "Open the Mini App and tap Collect."
        )
    _welcome, markup = build_welcome_reply()
    return send_telegram_message(token, telegram_id, text, markup, client=client)


def process_update(update: dict[str, Any], *, send_message: SendMessageFn | None = None) -> dict[str, Any]:
    with session_scope() as session:
        return handle_start_update(session, update, send_message=send_message)


def run_polling(stop_after: int | None = None, poll_timeout: int = 25) -> None:
    """Long-polling runner for local testing. Not required for webhook hosting."""
    settings = get_settings()
    token = settings.require_telegram_bot_token()
    offset = 0
    processed = 0
    logger.info("Starting KRYVEX bot long polling.")
    with httpx.Client(timeout=poll_timeout + 10) as client:
        while True:
            response = client.get(
                f"{TELEGRAM_API_BASE}/bot{token}/getUpdates",
                params={"offset": offset, "timeout": poll_timeout},
            )
            response.raise_for_status()
            payload = response.json()
            for update in payload.get("result") or []:
                offset = max(offset, int(update.get("update_id", 0)) + 1)
                try:
                    process_update(update)
                except Exception:  # noqa: BLE001
                    logger.exception("Failed to process Telegram update %s", update.get("update_id"))
                processed += 1
                if stop_after is not None and processed >= stop_after:
                    return
            if stop_after is not None and processed >= stop_after:
                return
            time.sleep(0.2)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        run_polling()
    except MissingSecretError as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
