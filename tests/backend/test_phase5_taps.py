"""Real PostgreSQL tests for Phase 5 tap-to-earn and transaction history."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.models import Balance, FraudScore, SystemSetting, Tap, Transaction, User
from backend.db.seed import seed_defaults

TAPS_URL = "/api/v1/taps"
STATUS_URL = "/api/v1/taps/status"
TX_URL = "/api/v1/transactions"


def _seed(db: Session) -> None:
    seed_defaults(db)
    db.commit()


def _batch() -> str:
    return f"tap-{uuid.uuid4().hex}"


def _backdate_last_tap(db: Session, user_id: int, seconds: float = 3.0) -> None:
    db.expire_all()
    last = db.execute(
        select(Tap).where(Tap.user_id == user_id).order_by(Tap.created_at.desc())
    ).scalars().first()
    assert last is not None
    when = datetime.now(timezone.utc) - timedelta(seconds=seconds)
    last.created_at = when
    user = db.get(User, user_id)
    assert user is not None
    user.last_valid_tap = when
    db.commit()


def _set_setting(db: Session, key: str, value) -> None:
    row = db.get(SystemSetting, key)
    assert row is not None, key
    row.value = value
    db.commit()


def test_taps_require_authentication(client: TestClient) -> None:
    assert client.get(STATUS_URL).status_code == 401
    assert client.post(TAPS_URL, json={"tap_count": 1, "client_batch_id": _batch()}).status_code == 401
    assert client.get(TX_URL).status_code == 401


def test_unlimited_paced_taps_credit_balance_and_history(
    client: TestClient,
    db_session: Session,
    player: dict,
    restore_system_settings: None,
) -> None:
    _seed(db_session)
    headers = player["headers"]
    user_id = player["user"].id

    status = client.get(STATUS_URL, headers=headers)
    assert status.status_code == 200, status.text
    body = status.json()
    assert body["current_points"] == 0
    assert body["total_taps"] == 0
    assert body["taps_today"] == 0
    assert body["daily_tap_limit"] is None
    assert body["tap_reward"] == 1
    assert body["tap_cooldown_ms"] == 0
    assert body["max_taps_per_minute"] == 1000
    assert body["remaining_cooldown_ms"] == 0
    assert body["current_energy"] == 1000
    assert body["max_energy"] == 1000

    first = client.post(
        TAPS_URL, headers=headers, json={"tap_count": 1, "client_batch_id": _batch()}
    )
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["accepted"] is True
    assert first_body["idempotent"] is False
    assert first_body["points_awarded"] == 1
    assert first_body["current_points"] == 1
    assert first_body["total_taps"] == 1
    assert first_body["taps_today"] == 1
    assert first_body["daily_tap_limit"] is None
    # Default: no cooldown, so the very next tap is allowed immediately.
    assert first_body["remaining_cooldown_ms"] == 0
    assert first_body["current_energy"] == 999

    second = client.post(
        TAPS_URL, headers=headers, json={"tap_count": 1, "client_batch_id": _batch()}
    )
    assert second.status_code == 200, second.text
    assert second.json()["current_points"] == 2
    assert second.json()["total_taps"] == 2

    db_session.expire_all()
    balance = db_session.get(Balance, user_id)
    assert balance is not None
    assert balance.current_points == 2
    assert balance.total_earned == 2
    assert balance.total_taps == 2
    taps = db_session.execute(select(Tap).where(Tap.user_id == user_id)).scalars().all()
    assert len(taps) == 2
    txs = db_session.execute(
        select(Transaction).where(Transaction.user_id == user_id, Transaction.tx_type == "tap")
    ).scalars().all()
    assert len(txs) == 2
    assert all(row.amount == 1 for row in txs)


def test_tap_after_200ms_cooldown_is_accepted(
    client: TestClient,
    db_session: Session,
    player: dict,
    restore_system_settings: None,
) -> None:
    _seed(db_session)
    _set_setting(db_session, "tap_cooldown_ms", 200)
    headers = player["headers"]
    user_id = player["user"].id
    first = client.post(
        TAPS_URL, headers=headers, json={"tap_count": 1, "client_batch_id": _batch()}
    )
    assert first.status_code == 200, first.text
    # A little over the 200 ms default so clock/ceil rounding cannot reject a legal tap.
    _backdate_last_tap(db_session, user_id, seconds=0.25)
    second = client.post(
        TAPS_URL, headers=headers, json={"tap_count": 1, "client_batch_id": _batch()}
    )
    assert second.status_code == 200, second.text
    assert second.json()["accepted"] is True
    assert second.json()["current_points"] == 2
    db_session.expire_all()
    fraud = db_session.execute(select(FraudScore).where(FraudScore.user_id == user_id)).scalar_one()
    assert fraud.score == 0


def test_cooldown_returns_429_with_retry_after(
    client: TestClient,
    db_session: Session,
    player: dict,
    restore_system_settings: None,
) -> None:
    _seed(db_session)
    _set_setting(db_session, "tap_cooldown_ms", 200)
    headers = player["headers"]
    first = client.post(
        TAPS_URL, headers=headers, json={"tap_count": 1, "client_batch_id": _batch()}
    )
    assert first.status_code == 200, first.text
    second = client.post(
        TAPS_URL, headers=headers, json={"tap_count": 1, "client_batch_id": _batch()}
    )
    assert second.status_code == 429, second.text
    assert "Retry-After" in second.headers
    assert int(second.headers["Retry-After"]) >= 1
    assert "cooldown" in second.json()["detail"].lower()

    db_session.expire_all()
    balance = db_session.get(Balance, player["user"].id)
    assert balance is not None
    assert balance.current_points == 1
    assert balance.total_taps == 1


def test_max_taps_per_minute_returns_429(
    client: TestClient,
    db_session: Session,
    player: dict,
    restore_system_settings: None,
) -> None:
    _seed(db_session)
    setting = db_session.get(SystemSetting, "max_taps_per_minute")
    assert setting is not None
    setting.value = 2
    cooldown = db_session.get(SystemSetting, "tap_cooldown_ms")
    assert cooldown is not None
    cooldown.value = 1
    db_session.commit()

    headers = player["headers"]
    user_id = player["user"].id
    accepted = []
    for _ in range(2):
        if accepted:
            _backdate_last_tap(db_session, user_id, seconds=1)
        response = client.post(
            TAPS_URL, headers=headers, json={"tap_count": 1, "client_batch_id": _batch()}
        )
        assert response.status_code == 200, response.text
        accepted.append(response.json())

    # Keep the two taps inside the rolling minute but past the 1ms cooldown.
    _backdate_last_tap(db_session, user_id, seconds=1)
    blocked = client.post(
        TAPS_URL, headers=headers, json={"tap_count": 1, "client_batch_id": _batch()}
    )
    assert blocked.status_code == 429, blocked.text
    assert "Retry-After" in blocked.headers
    assert "minute" in blocked.json()["detail"].lower()
    db_session.expire_all()
    balance = db_session.get(Balance, user_id)
    assert balance is not None
    assert balance.current_points == 2
    assert balance.total_taps == 2


def test_duplicate_client_batch_id_is_idempotent(
    client: TestClient,
    db_session: Session,
    player: dict,
    restore_system_settings: None,
) -> None:
    _seed(db_session)
    headers = player["headers"]
    batch_id = _batch()
    first = client.post(
        TAPS_URL, headers=headers, json={"tap_count": 1, "client_batch_id": batch_id}
    )
    assert first.status_code == 200, first.text
    second = client.post(
        TAPS_URL, headers=headers, json={"tap_count": 1, "client_batch_id": batch_id}
    )
    assert second.status_code == 200, second.text
    assert second.json()["idempotent"] is True
    assert second.json()["current_points"] == 1
    assert second.json()["total_taps"] == 1
    assert second.json()["transaction_id"] == first.json()["transaction_id"]

    db_session.expire_all()
    taps = db_session.execute(select(Tap).where(Tap.user_id == player["user"].id)).scalars().all()
    assert len(taps) == 1
    txs = db_session.execute(
        select(Transaction).where(Transaction.user_id == player["user"].id)
    ).scalars().all()
    assert len(txs) == 1


def test_rate_limit_violations_raise_fraud_score_without_auto_ban(
    client: TestClient,
    db_session: Session,
    player: dict,
    restore_system_settings: None,
) -> None:
    _seed(db_session)
    _set_setting(db_session, "tap_cooldown_ms", 200)
    headers = player["headers"]
    user_id = player["user"].id

    first = client.post(
        TAPS_URL, headers=headers, json={"tap_count": 1, "client_batch_id": _batch()}
    )
    assert first.status_code == 200, first.text
    burst = client.post(
        TAPS_URL, headers=headers, json={"tap_count": 1, "client_batch_id": _batch()}
    )
    assert burst.status_code == 429, burst.text

    db_session.expire_all()
    fraud = db_session.execute(select(FraudScore).where(FraudScore.user_id == user_id)).scalar_one()
    assert fraud.score > 0
    assert int((fraud.signals or {}).get("tap_cooldown_violation_count") or 0) >= 1
    events = (fraud.signals or {}).get("events") or []
    assert events and events[-1]["type"] == "tap_cooldown_violation"
    assert fraud.requires_manual_review is False

    fraud.score = 45
    db_session.commit()

    still_blocked = client.post(
        TAPS_URL, headers=headers, json={"tap_count": 1, "client_batch_id": _batch()}
    )
    assert still_blocked.status_code == 429, still_blocked.text

    db_session.expire_all()
    fraud = db_session.execute(select(FraudScore).where(FraudScore.user_id == user_id)).scalar_one()
    assert fraud.score >= 50
    assert fraud.requires_manual_review is True
    user = db_session.get(User, user_id)
    assert user is not None
    assert user.status == "active"


def test_positive_daily_tap_limit_is_still_enforced(
    client: TestClient,
    db_session: Session,
    player: dict,
    restore_system_settings: None,
) -> None:
    _seed(db_session)
    limit = db_session.get(SystemSetting, "daily_tap_limit")
    cooldown = db_session.get(SystemSetting, "tap_cooldown_ms")
    assert limit is not None and cooldown is not None
    limit.value = 1
    cooldown.value = 1
    db_session.commit()

    headers = player["headers"]
    first = client.post(
        TAPS_URL, headers=headers, json={"tap_count": 1, "client_batch_id": _batch()}
    )
    assert first.status_code == 200, first.text
    _backdate_last_tap(db_session, player["user"].id, seconds=1)
    blocked = client.post(
        TAPS_URL, headers=headers, json={"tap_count": 1, "client_batch_id": _batch()}
    )
    assert blocked.status_code == 400, blocked.text
    assert "daily tap limit" in blocked.json()["detail"].lower()
    db_session.expire_all()
    balance = db_session.get(Balance, player["user"].id)
    assert balance is not None
    assert balance.current_points == 1


def test_transaction_history_is_paginated_filtered_and_immutable(
    client: TestClient,
    db_session: Session,
    player: dict,
    restore_system_settings: None,
) -> None:
    _seed(db_session)
    cooldown = db_session.get(SystemSetting, "tap_cooldown_ms")
    assert cooldown is not None
    cooldown.value = 1
    db_session.commit()

    headers = player["headers"]
    user_id = player["user"].id
    for _ in range(3):
        if client.get(STATUS_URL, headers=headers).json()["remaining_cooldown_ms"] > 0:
            _backdate_last_tap(db_session, user_id, seconds=1)
        response = client.post(
            TAPS_URL, headers=headers, json={"tap_count": 1, "client_batch_id": _batch()}
        )
        assert response.status_code == 200, response.text

    checkin = client.post("/api/v1/checkin", headers=headers)
    assert checkin.status_code == 200, checkin.text

    listed = client.get(TX_URL, headers=headers, params={"limit": 2, "offset": 0})
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["limit"] == 2
    assert body["offset"] == 0
    assert body["total"] == 4
    assert len(body["items"]) == 2
    amounts_after = [item["balance_after"] for item in body["items"]]
    # Newest first: check-in then the last tap.
    assert amounts_after == sorted(amounts_after, reverse=True)
    required_fields = {
        "id",
        "tx_type",
        "amount",
        "balance_after",
        "status",
        "description",
        "created_at",
    }
    assert required_fields <= set(body["items"][0])

    taps_only = client.get(TX_URL, headers=headers, params={"tx_type": "tap"})
    assert taps_only.status_code == 200, taps_only.text
    tap_items = taps_only.json()["items"]
    assert taps_only.json()["total"] == 3
    assert all(item["tx_type"] == "tap" for item in tap_items)
    assert all(item["status"] == "completed" for item in tap_items)

    db_session.expire_all()
    tx = db_session.get(Transaction, body["items"][0]["id"])
    assert tx is not None
    try:
        tx.description = "mutated"
        db_session.flush()
        db_session.commit()
        assert False, "transaction mutation should have been blocked"
    except Exception:
        db_session.rollback()
    db_session.expire_all()
    unchanged = db_session.get(Transaction, body["items"][0]["id"])
    assert unchanged is not None
    assert unchanged.description != "mutated"
