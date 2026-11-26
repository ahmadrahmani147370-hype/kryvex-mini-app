"""Real PostgreSQL tests for the Phase 12 Telegram bot webhook."""

from __future__ import annotations

from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.core.config import clear_settings_cache
from backend.db.models import Referral, TelegramBotEvent, User
from tests.backend.telegram_helpers import next_telegram_id

WEBHOOK = "/api/v1/bot/webhook"
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"
TEST_SECRET = "kryvex-test-webhook-secret-not-real"
MINI_APP_URL = "https://kryvex.example/app"


def _start_update(telegram_id: int, text: str, username: str = "bot_user") -> dict:
    return {
        "update_id": telegram_id,
        "message": {
            "message_id": 1,
            "text": text,
            "from": {
                "id": telegram_id,
                "is_bot": False,
                "username": username,
                "first_name": "Botty",
                "last_name": "Player",
            },
            "chat": {"id": telegram_id, "type": "private"},
        },
    }


def test_webhook_rejects_missing_or_invalid_secret(
    client: TestClient,
    monkeypatch,
) -> None:
    monkeypatch.setenv("MINI_APP_URL", MINI_APP_URL)
    clear_settings_cache()
    payload = _start_update(next_telegram_id(), "/start")
    missing = client.post(WEBHOOK, json=payload)
    assert missing.status_code in {403, 401, 503}
    wrong = client.post(
        WEBHOOK,
        json=payload,
        headers={SECRET_HEADER: "definitely-not-the-secret"},
    )
    assert wrong.status_code == 403


def test_start_referral_creates_user_event_and_webapp_button(
    client: TestClient,
    db_session: Session,
    player: dict,
    created_telegram_ids: list[int],
    monkeypatch,
) -> None:
    monkeypatch.setenv("MINI_APP_URL", MINI_APP_URL)
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "KRYVEXOfficialBot")
    clear_settings_cache()

    referrer = player["user"]
    telegram_id = next_telegram_id()
    created_telegram_ids.append(telegram_id)
    sent: list[dict] = []

    def fake_send(token: str, chat_id: int, text: str, reply_markup=None, **kwargs):
        sent.append(
            {
                "token": token,
                "chat_id": chat_id,
                "text": text,
                "reply_markup": reply_markup,
            }
        )
        return {"ok": True, "result": {"message_id": 99}}

    with patch("bot.bot.send_telegram_message", side_effect=fake_send):
        response = client.post(
            WEBHOOK,
            json=_start_update(
                telegram_id,
                f"/start ref_{referrer.referral_code}",
                username="referred_bot_user",
            ),
            headers={SECRET_HEADER: TEST_SECRET},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["result"]["handled"] is True
    assert body["result"]["created"] is True
    markup = body["result"]["reply_markup"]
    assert markup is not None
    button = markup["inline_keyboard"][0][0]
    assert button["text"] == "Open KRYVEX Game"
    assert button["web_app"]["url"] == MINI_APP_URL
    assert sent and sent[0]["reply_markup"] == markup
    assert "Welcome to KRYVEX" in sent[0]["text"]

    db_session.expire_all()
    user = db_session.execute(select(User).where(User.telegram_id == telegram_id)).scalar_one()
    assert user.referred_by_user_id == referrer.id
    event = db_session.execute(
        select(TelegramBotEvent).where(
            TelegramBotEvent.telegram_id == telegram_id,
            TelegramBotEvent.event_type == "start",
        )
    ).scalar_one()
    assert event.user_id == user.id
    referral = db_session.execute(
        select(Referral).where(Referral.referred_user_id == user.id)
    ).scalar_one()
    assert referral.referrer_user_id == referrer.id
    assert referral.status == "pending"


def test_notification_helpers_use_official_api(monkeypatch) -> None:
    from bot.bot import send_daily_checkin_reminder, send_earning_ready_notification

    monkeypatch.setenv("MINI_APP_URL", MINI_APP_URL)
    clear_settings_cache()
    captured: list[dict] = []

    def fake_send(token, chat_id, text, reply_markup=None, **kwargs):
        captured.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})
        return {"ok": True}

    with patch("bot.bot.send_telegram_message", side_effect=fake_send):
        send_daily_checkin_reminder(123)
        send_earning_ready_notification(123, points=200)

    assert len(captured) == 2
    assert "daily check-in" in captured[0]["text"].lower()
    assert "200" in captured[1]["text"]
    assert captured[0]["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"] == MINI_APP_URL
