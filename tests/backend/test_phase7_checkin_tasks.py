"""Real PostgreSQL tests for Phase 7 daily check-in and daily tasks."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.models import Balance, DailyCheckin, SystemSetting, Tap, TaskClaim, Transaction
from backend.db.seed import seed_defaults

CHECKIN_STATUS = "/api/v1/checkin/status"
CHECKIN_CLAIM = "/api/v1/checkin"
TASKS_URL = "/api/v1/tasks"
TAPS_URL = "/api/v1/taps"


def _seed(db: Session) -> None:
    seed_defaults(db)
    db.commit()


def _task_by_slug(items: list[dict], slug: str) -> dict:
    matches = [item for item in items if item["slug"] == slug]
    assert matches, f"missing task {slug} in {items}"
    return matches[0]


def test_checkin_and_tasks_require_authentication(client: TestClient) -> None:
    assert client.get(CHECKIN_STATUS).status_code == 401
    assert client.post(CHECKIN_CLAIM).status_code == 401
    assert client.get(TASKS_URL).status_code == 401
    assert client.post(f"{TASKS_URL}/1/claim").status_code == 401


def test_daily_checkin_awards_500_points(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    _seed(db_session)
    headers = player["headers"]
    before = client.get(CHECKIN_STATUS, headers=headers)
    assert before.status_code == 200, before.text
    assert before.json()["claimed_today"] is False
    assert before.json()["current_streak"] == 0
    assert before.json()["daily_reward"] == 500
    assert before.json()["history"] == []

    claimed = client.post(CHECKIN_CLAIM, headers=headers)
    assert claimed.status_code == 200, claimed.text
    body = claimed.json()
    assert body["claimed_today"] is True
    assert body["current_streak"] == 1
    assert body["points_awarded"] == 500
    assert body["current_points"] == 500

    after = client.get(CHECKIN_STATUS, headers=headers)
    assert after.status_code == 200, after.text
    assert after.json()["claimed_today"] is True
    assert after.json()["current_streak"] == 1
    assert after.json()["history"][0]["streak_day"] == 1
    assert after.json()["history"][0]["points_awarded"] == 500

    db_session.expire_all()
    balance = db_session.get(Balance, player["user"].id)
    assert balance is not None
    assert balance.current_points == 500
    tx = db_session.execute(
        select(Transaction).where(
            Transaction.user_id == player["user"].id,
            Transaction.tx_type == "daily_checkin",
        )
    ).scalar_one()
    today = datetime.now(timezone.utc).date()
    assert tx.idempotency_key == f"checkin:{player['user'].id}:{today.isoformat()}"
    assert tx.amount == 500


def test_checkin_streak_increments_across_consecutive_days(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    _seed(db_session)
    headers = player["headers"]
    user_id = player["user"].id
    yesterday = datetime.now(timezone.utc).date() - timedelta(days=1)
    db_session.add(
        DailyCheckin(
            user_id=user_id,
            checkin_date=yesterday,
            streak_day=1,
            points_awarded=500,
            claimed_at=datetime.now(timezone.utc) - timedelta(days=1),
        )
    )
    db_session.commit()

    status = client.get(CHECKIN_STATUS, headers=headers)
    assert status.status_code == 200, status.text
    assert status.json()["claimed_today"] is False
    assert status.json()["current_streak"] == 1
    # Streak tiers: day 2 pays the 500 base + 100 streak bonus.
    assert status.json()["next_streak_day"] == 2
    assert status.json()["next_reward"] == 600

    claimed = client.post(CHECKIN_CLAIM, headers=headers)
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["current_streak"] == 2
    assert claimed.json()["points_awarded"] == 600
    assert claimed.json()["current_points"] == 600

    after = client.get(CHECKIN_STATUS, headers=headers)
    assert after.json()["current_streak"] == 2
    assert after.json()["claimed_today"] is True


def test_duplicate_checkin_returns_409(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    _seed(db_session)
    headers = player["headers"]
    first = client.post(CHECKIN_CLAIM, headers=headers)
    assert first.status_code == 200, first.text
    second = client.post(CHECKIN_CLAIM, headers=headers)
    assert second.status_code == 409, second.text
    db_session.expire_all()
    balance = db_session.get(Balance, player["user"].id)
    assert balance is not None
    assert balance.current_points == 500
    rows = db_session.execute(
        select(DailyCheckin).where(DailyCheckin.user_id == player["user"].id)
    ).scalars().all()
    assert len(rows) == 1


def test_daily_task_claims_and_duplicate_block(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    _seed(db_session)
    headers = player["headers"]
    listed = client.get(TASKS_URL, headers=headers)
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    slugs = {item["slug"] for item in items}
    assert {"daily-login", "play-the-game", "complete-missions", "daily-activity"} <= slugs
    login = _task_by_slug(items, "daily-login")
    assert login["reward_points"] == 500
    assert login["claimed"] is False
    assert login["claimed_today"] is False

    claimed = client.post(f"{TASKS_URL}/{login['id']}/claim", headers=headers)
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["points_awarded"] == 500
    assert claimed.json()["current_points"] == 500
    assert claimed.json()["slug"] == "daily-login"

    again = client.post(f"{TASKS_URL}/{login['id']}/claim", headers=headers)
    assert again.status_code == 409, again.text

    listed_after = client.get(TASKS_URL, headers=headers)
    login_after = _task_by_slug(listed_after.json()["items"], "daily-login")
    assert login_after["claimed"] is True
    assert login_after["claimed_today"] is True

    db_session.expire_all()
    balance = db_session.get(Balance, player["user"].id)
    assert balance is not None
    assert balance.current_points == 500
    claims = db_session.execute(
        select(TaskClaim).where(TaskClaim.user_id == player["user"].id)
    ).scalars().all()
    assert len(claims) == 1


def test_play_game_task_requires_a_valid_tap_today(
    client: TestClient,
    db_session: Session,
    player: dict,
    restore_system_settings: None,
) -> None:
    _seed(db_session)
    headers = player["headers"]
    listed = client.get(TASKS_URL, headers=headers)
    play = _task_by_slug(listed.json()["items"], "play-the-game")

    blocked = client.post(f"{TASKS_URL}/{play['id']}/claim", headers=headers)
    assert blocked.status_code == 400, blocked.text
    assert "tap" in blocked.json()["detail"].lower()

    db_session.expire_all()
    balance = db_session.get(Balance, player["user"].id)
    assert balance is not None
    assert balance.current_points == 0

    # A committed valid tap (bypass cooldown for setup via the taps table + ledger path).
    cooldown = db_session.get(SystemSetting, "tap_cooldown_ms")
    assert cooldown is not None
    cooldown.value = 1
    db_session.commit()
    tapped = client.post(
        TAPS_URL,
        headers=headers,
        json={"tap_count": 1, "client_batch_id": f"play-{uuid.uuid4().hex}"},
    )
    assert tapped.status_code == 200, tapped.text

    claimed = client.post(f"{TASKS_URL}/{play['id']}/claim", headers=headers)
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["points_awarded"] == 500
    assert claimed.json()["current_points"] == 501

    db_session.expire_all()
    taps_today = db_session.execute(
        select(Tap).where(
            Tap.user_id == player["user"].id,
            Tap.tap_date == datetime.now(timezone.utc).date(),
        )
    ).scalars().all()
    assert len(taps_today) >= 1
