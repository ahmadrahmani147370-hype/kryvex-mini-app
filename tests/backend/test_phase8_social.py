"""Real PostgreSQL tests for Phase 8 social media tasks and verification."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.models import Balance, SocialAccount, SocialTaskVerification, Transaction
from backend.db.seed import seed_defaults
from backend.services.telegram_verify import (
    TelegramVerificationOutcome,
    has_recorded_bot_start,
    record_bot_start,
    verify_telegram_membership,
)
from backend.core.config import Settings

SOCIAL_URL = "/api/v1/social-tasks"

OFFICIAL_URLS = {
    "youtube": "https://youtube.com/@kryvexbot",
    "x": "https://x.com/KRYVEXBOTBOT",
    "tiktok": "https://www.tiktok.com/@kryvexbot",
    "telegram": "https://t.me/KRYVEX147",
}


def _seed(db: Session) -> None:
    seed_defaults(db)
    db.commit()


def _by_platform(items: list[dict], platform: str) -> dict:
    matches = [item for item in items if item["platform"] == platform]
    assert matches, f"missing {platform} in {items}"
    return matches[0]


def test_official_urls_are_seeded_accurately(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    _seed(db_session)
    headers = player["headers"]
    response = client.get(SOCIAL_URL, headers=headers)
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    platforms = {item["platform"] for item in items}
    assert platforms == {"youtube", "x", "tiktok", "telegram"}
    for platform, url in OFFICIAL_URLS.items():
        card = _by_platform(items, platform)
        assert card["account_name"] == "KRYVEX Bot"
        assert card["account_url"] == url
        assert card["reward_points"] == 1000
        assert card["status"] == "not_started"
        assert card["claimed"] is False
        assert card["verified_at"] is None
    assert _by_platform(items, "youtube")["verification_mode"] == "manual_review"
    assert _by_platform(items, "x")["verification_mode"] == "manual_review"
    assert _by_platform(items, "tiktok")["verification_mode"] == "manual_review"
    assert _by_platform(items, "telegram")["verification_mode"] == "backend_bot_check"

    db_session.expire_all()
    rows = db_session.execute(select(SocialAccount)).scalars().all()
    by_platform = {row.platform: row for row in rows}
    for platform, url in OFFICIAL_URLS.items():
        assert by_platform[platform].account_url == url
        assert by_platform[platform].bot_username is None


def test_youtube_x_tiktok_submit_never_self_verifies_or_awards_points(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    _seed(db_session)
    headers = player["headers"]
    starting_points = 0
    for platform in ("youtube", "x", "tiktok"):
        submitted = client.post(
            f"{SOCIAL_URL}/{platform}/submit",
            headers=headers,
            json={"proof_handle": "@kryvex_fan", "note": "followed"},
        )
        assert submitted.status_code == 200, submitted.text
        body = submitted.json()
        assert body["status"] == "pending_verification"
        assert body["claimed"] is False
        assert body["verified_at"] is None
        assert body["current_points"] == starting_points

    listed = client.get(SOCIAL_URL, headers=headers)
    assert listed.status_code == 200, listed.text
    for platform in ("youtube", "x", "tiktok"):
        card = _by_platform(listed.json()["items"], platform)
        assert card["status"] == "pending_verification"
        assert card["claimed"] is False
        assert card["verified_at"] is None
        assert card["submitted_at"] is not None

    db_session.expire_all()
    balance = db_session.get(Balance, player["user"].id)
    assert balance is not None
    assert balance.current_points == 0
    txs = db_session.execute(
        select(Transaction).where(Transaction.user_id == player["user"].id)
    ).scalars().all()
    assert txs == []
    rows = db_session.execute(
        select(SocialTaskVerification).where(SocialTaskVerification.user_id == player["user"].id)
    ).scalars().all()
    assert len(rows) == 3
    assert all(row.status == "pending_verification" for row in rows)
    assert all(row.reward_transaction_id is None for row in rows)


def test_unverified_social_claim_is_blocked_with_400(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    _seed(db_session)
    headers = player["headers"]
    # Claim without any submission.
    missing = client.post(f"{SOCIAL_URL}/youtube/claim", headers=headers)
    assert missing.status_code == 400, missing.text
    assert "not been verified" in missing.json()["detail"].lower()

    submitted = client.post(f"{SOCIAL_URL}/youtube/submit", headers=headers, json={})
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "pending_verification"

    blocked = client.post(f"{SOCIAL_URL}/youtube/claim", headers=headers)
    assert blocked.status_code == 400, blocked.text
    assert "not been verified" in blocked.json()["detail"].lower()
    db_session.expire_all()
    balance = db_session.get(Balance, player["user"].id)
    assert balance is not None
    assert balance.current_points == 0


def test_telegram_mock_success_verifies_then_claim_succeeds_once(
    client: TestClient,
    db_session: Session,
    player: dict,
    monkeypatch,
) -> None:
    _seed(db_session)
    headers = player["headers"]

    def fake_success(*_args, **_kwargs) -> TelegramVerificationOutcome:
        return TelegramVerificationOutcome(
            verified=True,
            status="verified",
            evidence={"source": "getChatMember", "member_status": "member"},
        )

    monkeypatch.setattr(
        "backend.api.routes.social.verify_telegram_membership",
        fake_success,
    )

    submitted = client.post(f"{SOCIAL_URL}/telegram/submit", headers=headers, json={})
    assert submitted.status_code == 200, submitted.text
    body = submitted.json()
    assert body["status"] == "verified"
    assert body["claimed"] is False
    assert body["verified_at"] is not None
    assert body["current_points"] == 0

    db_session.expire_all()
    balance = db_session.get(Balance, player["user"].id)
    assert balance is not None
    assert balance.current_points == 0

    claimed = client.post(f"{SOCIAL_URL}/telegram/claim", headers=headers)
    assert claimed.status_code == 200, claimed.text
    claim_body = claimed.json()
    assert claim_body["claimed"] is True
    assert claim_body["points_awarded"] == 1000
    assert claim_body["current_points"] == 1000
    assert claim_body["status"] == "verified"

    duplicate = client.post(f"{SOCIAL_URL}/telegram/claim", headers=headers)
    assert duplicate.status_code == 409, duplicate.text

    db_session.expire_all()
    balance = db_session.get(Balance, player["user"].id)
    assert balance is not None
    assert balance.current_points == 1000
    txs = db_session.execute(
        select(Transaction).where(
            Transaction.user_id == player["user"].id,
            Transaction.tx_type == "social_task",
        )
    ).scalars().all()
    assert len(txs) == 1
    assert txs[0].amount == 1000
    assert txs[0].idempotency_key == (
        f"social_task:{player['user'].id}:"
        f"{db_session.execute(select(SocialAccount).where(SocialAccount.platform=='telegram')).scalar_one().id}"
    )


def test_telegram_failed_check_never_marks_verified(
    client: TestClient,
    db_session: Session,
    player: dict,
    monkeypatch,
) -> None:
    _seed(db_session)
    headers = player["headers"]

    def fake_failure(*_args, **_kwargs) -> TelegramVerificationOutcome:
        return TelegramVerificationOutcome(
            verified=False,
            status="pending_verification",
            evidence={"source": "getChatMember", "member_status": "left"},
            reason="Telegram channel membership was not confirmed.",
        )

    monkeypatch.setattr(
        "backend.api.routes.social.verify_telegram_membership",
        fake_failure,
    )

    submitted = client.post(f"{SOCIAL_URL}/telegram/submit", headers=headers, json={})
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "pending_verification"
    assert submitted.json()["verified_at"] is None
    assert submitted.json()["current_points"] == 0

    blocked = client.post(f"{SOCIAL_URL}/telegram/claim", headers=headers)
    assert blocked.status_code == 400, blocked.text

    db_session.expire_all()
    balance = db_session.get(Balance, player["user"].id)
    assert balance is not None
    assert balance.current_points == 0
    row = db_session.execute(
        select(SocialTaskVerification).where(
            SocialTaskVerification.user_id == player["user"].id
        )
    ).scalar_one()
    assert row.status == "pending_verification"
    assert row.verified_at is None
    assert row.reward_transaction_id is None


def test_telegram_unconfigured_check_is_unavailable_and_does_not_verify(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    _seed(db_session)
    headers = player["headers"]
    # conftest leaves TELEGRAM_CHANNEL_ID empty, so the real service is unconfigured
    # and there is no recorded /start.
    submitted = client.post(f"{SOCIAL_URL}/telegram/submit", headers=headers, json={})
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "unavailable_for_auto_verification"
    assert submitted.json()["verified_at"] is None
    assert submitted.json()["current_points"] == 0
    blocked = client.post(f"{SOCIAL_URL}/telegram/claim", headers=headers)
    assert blocked.status_code == 400, blocked.text


def test_telegram_verification_service_respects_start_and_getchatmember(
    db_session: Session,
    player: dict,
) -> None:
    telegram_id = player["telegram_id"]
    user_id = player["user"].id

    unconfigured = verify_telegram_membership(
        db_session,
        telegram_id=telegram_id,
        user_id=user_id,
        settings=Settings(TELEGRAM_BOT_TOKEN="", TELEGRAM_CHANNEL_ID=""),
    )
    assert unconfigured.verified is False
    assert unconfigured.status == "unavailable_for_auto_verification"

    def not_a_member(_token: str, _chat: str, _tg_id: int) -> dict:
        return {"status": "left"}

    failed = verify_telegram_membership(
        db_session,
        telegram_id=telegram_id,
        user_id=user_id,
        settings=Settings(
            TELEGRAM_BOT_TOKEN="kryvex-test-bot-token-phase4-not-real",
            TELEGRAM_CHANNEL_ID="-100123",
        ),
        get_chat_member=not_a_member,
    )
    assert failed.verified is False
    assert failed.status == "pending_verification"
    assert failed.evidence["member_status"] == "left"

    def is_member(_token: str, _chat: str, _tg_id: int) -> dict:
        return {"status": "member"}

    success = verify_telegram_membership(
        db_session,
        telegram_id=telegram_id,
        user_id=user_id,
        settings=Settings(
            TELEGRAM_BOT_TOKEN="kryvex-test-bot-token-phase4-not-real",
            TELEGRAM_CHANNEL_ID="-100123",
        ),
        get_chat_member=is_member,
    )
    assert success.verified is True
    assert success.status == "verified"
    assert success.evidence["source"] == "getChatMember"

    record_bot_start(db_session, telegram_id=telegram_id, user_id=user_id)
    db_session.commit()
    assert has_recorded_bot_start(db_session, telegram_id) is not None
    started = verify_telegram_membership(
        db_session,
        telegram_id=telegram_id,
        user_id=user_id,
        settings=Settings(TELEGRAM_BOT_TOKEN="", TELEGRAM_CHANNEL_ID=""),
    )
    assert started.verified is True
    assert started.status == "verified"
    assert started.evidence["source"] == "bot_start"
    assert started.evidence["started_at"] is not None
