"""Real PostgreSQL tests for Phase 6 automatic hourly earning."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.models import Balance, EarningSession, Transaction
from backend.db.seed import seed_defaults

STATUS_URL = "/api/v1/earning/status"
START_URL = "/api/v1/earning/start"
COLLECT_URL = "/api/v1/earning/collect"


def _seed(db: Session) -> None:
    seed_defaults(db)
    db.commit()


def _backdate_session(
    db: Session,
    user_id: int,
    *,
    hours: float | None = None,
    seconds: float | None = None,
    max_hours: int = 8,
) -> EarningSession:
    db.expire_all()
    session_row = db.execute(
        select(EarningSession).where(
            EarningSession.user_id == user_id,
            EarningSession.status == "active",
        )
    ).scalar_one()
    now = datetime.now(timezone.utc)
    delta = timedelta(seconds=seconds) if seconds is not None else timedelta(hours=hours or 0)
    session_row.started_at = now - delta
    session_row.ends_at = session_row.started_at + timedelta(hours=max_hours)
    db.commit()
    db.refresh(session_row)
    return session_row


def test_earning_requires_authentication(client: TestClient) -> None:
    assert client.get(STATUS_URL).status_code == 401
    assert client.post(START_URL).status_code == 401
    assert client.post(COLLECT_URL).status_code == 401


def test_start_session_and_conflict_on_second_active_session(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    _seed(db_session)
    headers = player["headers"]

    idle = client.get(STATUS_URL, headers=headers)
    assert idle.status_code == 200, idle.text
    assert idle.json()["status"] == "idle"
    assert idle.json()["hourly_rate"] == 100
    assert idle.json()["max_hours"] == 8
    assert idle.json()["accumulated_points"] == 0
    assert idle.json()["max_session_points"] == 800
    assert idle.json()["session_id"] is None

    started = client.post(START_URL, headers=headers)
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["status"] == "active"
    assert body["session_id"] is not None
    assert body["hourly_rate"] == 100
    assert body["max_hours"] == 8
    assert body["elapsed_seconds"] == 0
    assert body["accumulated_points"] == 0
    assert body["started_at"] is not None
    assert body["ends_at"] is not None

    conflict = client.post(START_URL, headers=headers)
    assert conflict.status_code == 409, conflict.text
    assert "already" in conflict.json()["detail"].lower()

    still = client.get(STATUS_URL, headers=headers)
    assert still.status_code == 200, still.text
    assert still.json()["session_id"] == body["session_id"]
    assert still.json()["status"] == "active"


def test_server_timestamp_accumulation_and_collect_credits_balance(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    _seed(db_session)
    headers = player["headers"]
    user_id = player["user"].id

    started = client.post(START_URL, headers=headers)
    assert started.status_code == 200, started.text
    session_id = started.json()["session_id"]

    too_soon = client.post(COLLECT_URL, headers=headers)
    assert too_soon.status_code == 400, too_soon.text
    assert "not enough time" in too_soon.json()["detail"].lower()

    # 36 seconds at 100 pts/hour yields exactly 1 point.
    _backdate_session(db_session, user_id, seconds=36)
    ready = client.get(STATUS_URL, headers=headers)
    assert ready.status_code == 200, ready.text
    assert ready.json()["status"] == "ready_to_collect"
    assert ready.json()["accumulated_points"] == 1
    assert ready.json()["elapsed_seconds"] >= 36

    collected = client.post(COLLECT_URL, headers=headers)
    assert collected.status_code == 200, collected.text
    body = collected.json()
    assert body["session_id"] == session_id
    assert body["points_collected"] == 1
    assert body["current_points"] == 1
    assert body["transaction_id"]

    db_session.expire_all()
    balance = db_session.get(Balance, user_id)
    assert balance is not None
    assert balance.current_points == 1
    assert balance.total_earned == 1
    session_row = db_session.get(EarningSession, session_id)
    assert session_row is not None
    assert session_row.status == "collected"
    assert session_row.points_collected == 1
    assert session_row.collected_at is not None
    tx = db_session.execute(
        select(Transaction).where(
            Transaction.user_id == user_id,
            Transaction.tx_type == "hourly_earning",
        )
    ).scalar_one()
    assert tx.amount == 1
    assert tx.idempotency_key == f"earning_session:{session_id}"


def test_eight_hour_cap_is_enforced(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    _seed(db_session)
    headers = player["headers"]
    started = client.post(START_URL, headers=headers)
    assert started.status_code == 200, started.text
    _backdate_session(db_session, player["user"].id, hours=10, max_hours=8)

    status = client.get(STATUS_URL, headers=headers)
    assert status.status_code == 200, status.text
    body = status.json()
    assert body["accumulated_points"] == 800
    assert body["max_session_points"] == 800
    assert body["elapsed_seconds"] >= 10 * 3600
    assert body["status"] == "ready_to_collect"

    collected = client.post(COLLECT_URL, headers=headers)
    assert collected.status_code == 200, collected.text
    assert collected.json()["points_collected"] == 800
    assert collected.json()["current_points"] == 800


def test_collect_is_idempotent_and_does_not_double_credit(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    _seed(db_session)
    headers = player["headers"]
    user_id = player["user"].id
    started = client.post(START_URL, headers=headers)
    assert started.status_code == 200, started.text
    _backdate_session(db_session, user_id, hours=2)

    first = client.post(COLLECT_URL, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["points_collected"] == 200
    assert first.json()["current_points"] == 200

    second = client.post(COLLECT_URL, headers=headers)
    assert second.status_code == 409, second.text

    db_session.expire_all()
    balance = db_session.get(Balance, user_id)
    assert balance is not None
    assert balance.current_points == 200
    txs = db_session.execute(
        select(Transaction).where(
            Transaction.user_id == user_id,
            Transaction.tx_type == "hourly_earning",
        )
    ).scalars().all()
    assert len(txs) == 1

    idle = client.get(STATUS_URL, headers=headers)
    assert idle.status_code == 200, idle.text
    assert idle.json()["status"] == "idle"
    # A new session can be started after collection.
    again = client.post(START_URL, headers=headers)
    assert again.status_code == 200, again.text
    assert again.json()["status"] == "active"
