"""Real PostgreSQL tests for the energy-based tap-to-earn system.

Covers the 12 required scenarios plus admin settings and the Alembic 0004
migration. No mocks of the database, row locks, or constraints.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.api.routes.taps import submit_taps
from backend.api.schemas import TapRequest
from backend.db.create_admin import upsert_admin
from backend.db.models import Balance, SystemSetting, Tap, Transaction, User
from backend.db.seed import seed_defaults
from backend.db.session import get_database_url, get_sessionmaker
from backend.services.energy import compute_energy
from tests.backend.conftest import auth_header

ROOT = Path(__file__).resolve().parents[2]
TAPS_URL = "/api/v1/taps"
STATUS_URL = "/api/v1/taps/status"
ME_URL = "/api/v1/auth/me"
ADMIN_LOGIN = "/api/v1/admin/login"
ADMIN_SETTINGS = "/api/v1/admin/settings"


def _batch() -> str:
    return f"tap-{uuid.uuid4().hex}"


def _seed(db: Session) -> None:
    seed_defaults(db)
    db.commit()


def _set_setting(db: Session, key: str, value) -> None:
    row = db.get(SystemSetting, key)
    assert row is not None, key
    row.value = value
    db.commit()


def _set_energy(db: Session, user_id: int, energy: int, *, seconds_ago: float = 0.0) -> datetime:
    db.expire_all()
    user = db.get(User, user_id)
    assert user is not None
    when = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    user.current_energy = energy
    user.last_energy_update = when
    db.commit()
    return when


def _tap(client: TestClient, headers: dict, count: int = 1, batch: str | None = None, **extra):
    body = {"tap_count": count, "client_batch_id": batch or _batch(), **extra}
    return client.post(TAPS_URL, headers=headers, json=body)


def _user(db: Session, user_id: int) -> User:
    db.expire_all()
    user = db.get(User, user_id)
    assert user is not None
    return user


def _balance(db: Session, user_id: int) -> Balance:
    db.expire_all()
    balance = db.get(Balance, user_id)
    assert balance is not None
    return balance


# ---------------------------------------------------------------------------
# Pure regeneration maths (server timestamps only)
# ---------------------------------------------------------------------------

NOW = datetime(2026, 11, 27, 12, 0, 0, tzinfo=timezone.utc)


def _compute(current: int, seconds_ago: float, *, stored_max: int = 1000, max_energy: int = 1000, regen: int = 3):
    return compute_energy(
        current_energy=current,
        stored_max_energy=stored_max,
        last_energy_update=NOW - timedelta(seconds=seconds_ago),
        now=NOW,
        effective_max_energy=max_energy,
        regen_seconds=regen,
    )


def test_pure_regen_one_energy_every_three_seconds_with_fraction_preserved() -> None:
    state = _compute(10, 10)  # 10s -> +3 energy, 1s remainder kept
    assert state.current_energy == 13
    assert state.last_energy_update == NOW - timedelta(seconds=1)
    assert state.seconds_to_next_energy == pytest.approx(2.0)
    assert state.seconds_to_full_energy == pytest.approx(2.0 + (1000 - 13 - 1) * 3)

    assert _compute(10, 2.999).current_energy == 10
    assert _compute(10, 3).current_energy == 11


def test_pure_regen_caps_at_max_and_stops_banking_time() -> None:
    state = _compute(999, 3000)
    assert state.current_energy == 1000
    assert state.last_energy_update == NOW
    assert state.seconds_to_next_energy == 0
    # Already full: never exceeds max, regardless of elapsed time.
    assert _compute(1000, 10**6).current_energy == 1000


def test_pure_regen_900_energy_closed_for_300_seconds_is_full() -> None:
    assert _compute(900, 300).current_energy == 1000
    assert _compute(900, 150).current_energy == 950


def test_pure_regen_future_timestamp_never_grants_energy() -> None:
    state = _compute(100, -3600)  # last update 1h in the future
    assert state.current_energy == 100
    assert state.last_energy_update == NOW


def test_pure_admin_max_change_clamps_and_does_not_backfill() -> None:
    lowered = _compute(800, 0, stored_max=1000, max_energy=500)
    assert lowered.current_energy == 500 and lowered.max_energy == 500
    # Full user idle for an hour, admin raises max: no retroactive banked energy.
    raised = _compute(1000, 3600, stored_max=1000, max_energy=2000)
    assert raised.current_energy == 1000
    assert raised.max_energy == 2000
    assert raised.last_energy_update == NOW
    assert raised.seconds_to_next_energy == pytest.approx(3.0)


# ---------------------------------------------------------------------------
# API scenarios 1-12
# ---------------------------------------------------------------------------


def test_01_02_valid_tap_awards_one_point_and_consumes_one_energy(
    client: TestClient, db_session: Session, player: dict, restore_system_settings: None
) -> None:
    _seed(db_session)
    user_id = player["user"].id
    status = client.get(STATUS_URL, headers=player["headers"]).json()
    assert status["current_energy"] == 1000
    assert status["max_energy"] == 1000
    assert status["energy_per_tap"] == 1
    assert status["energy_regen_seconds"] == 3
    assert status["points_per_tap"] == 1
    assert status["tap_cooldown_ms"] == 0
    assert status["tapping_enabled"] is True

    response = _tap(client, player["headers"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["points_awarded"] == 1
    assert body["current_points"] == 1
    assert body["current_energy"] == 999
    assert body["total_valid_taps"] == 1
    assert body["total_tap_points"] == 1

    user = _user(db_session, user_id)
    assert user.current_energy == 999
    assert user.total_valid_taps == 1
    assert user.total_tap_points == 1
    assert user.last_valid_tap is not None
    assert _balance(db_session, user_id).current_points == 1
    txs = db_session.execute(
        select(Transaction).where(Transaction.user_id == user_id, Transaction.tx_type == "tap")
    ).scalars().all()
    assert len(txs) == 1 and txs[0].amount == 1
    assert txs[0].metadata_json["energy_used"] == 1


def test_default_no_cooldown_allows_immediate_rapid_tapping(
    client: TestClient, db_session: Session, player: dict, restore_system_settings: None
) -> None:
    _seed(db_session)
    for i in range(25):
        response = _tap(client, player["headers"])
        assert response.status_code == 200, f"tap {i}: {response.text}"
    body = response.json()
    assert body["current_points"] == 25
    assert body["current_energy"] == 975
    batch = _tap(client, player["headers"], count=10)
    assert batch.status_code == 200, batch.text
    assert batch.json()["current_points"] == 35
    assert batch.json()["current_energy"] == 965


def test_03_no_artificial_daily_cap(
    client: TestClient, db_session: Session, player: dict, restore_system_settings: None
) -> None:
    _seed(db_session)
    assert db_session.get(SystemSetting, "daily_tap_limit").value is None
    user_id = player["user"].id
    # 50,000 taps already rewarded today (outside the rolling minute window).
    long_ago = datetime.now(timezone.utc) - timedelta(minutes=5)
    if long_ago.date() != datetime.now(timezone.utc).date():
        long_ago = datetime.now(timezone.utc) - timedelta(seconds=90)
    for _ in range(5):
        db_session.add(
            Tap(
                user_id=user_id,
                tap_date=datetime.now(timezone.utc).date(),
                tap_count=10_000,
                points_awarded=10_000,
                client_batch_id=_batch(),
                created_at=long_ago,
            )
        )
    db_session.commit()
    response = _tap(client, player["headers"])
    assert response.status_code == 200, response.text
    assert response.json()["taps_today"] == 50_001
    assert response.json()["daily_tap_limit"] is None


def test_04_tapping_stops_at_zero_energy_and_never_goes_negative(
    client: TestClient, db_session: Session, player: dict, restore_system_settings: None
) -> None:
    _seed(db_session)
    user_id = player["user"].id
    _set_energy(db_session, user_id, 2)
    batch = _tap(client, player["headers"], count=5)  # only 2 are affordable
    assert batch.status_code == 200, batch.text
    assert batch.json()["tap_count"] == 2
    assert batch.json()["points_awarded"] == 2
    assert batch.json()["current_energy"] == 0

    blocked = _tap(client, player["headers"])
    assert blocked.status_code == 429, blocked.text
    detail = blocked.json()["detail"]
    assert detail["code"] == "energy_depleted"
    assert detail["current_energy"] == 0
    assert detail["max_energy"] == 1000
    assert detail["energy_regen_seconds"] == 3
    assert 0 < detail["seconds_to_next_energy"] <= 3
    assert int(blocked.headers["Retry-After"]) >= 1

    assert _user(db_session, user_id).current_energy == 0
    assert _balance(db_session, user_id).current_points == 2

    user = _user(db_session, user_id)
    user.current_energy = -1
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_05_energy_regenerates_one_per_three_seconds(
    client: TestClient, db_session: Session, player: dict, restore_system_settings: None
) -> None:
    _seed(db_session)
    user_id = player["user"].id
    _set_energy(db_session, user_id, 0, seconds_ago=10)
    status = client.get(STATUS_URL, headers=player["headers"]).json()
    assert status["current_energy"] == 3
    assert 1.5 < status["seconds_to_next_energy"] <= 2.0
    user = _user(db_session, user_id)
    assert user.current_energy == 3
    # Remainder (~1s) preserved in the stored timestamp.
    remainder = (datetime.now(timezone.utc) - user.last_energy_update).total_seconds()
    assert 0.9 <= remainder < 2.0

    # Depleted user becomes able to tap again once energy regenerates.
    _set_energy(db_session, user_id, 0, seconds_ago=3.1)
    assert _tap(client, player["headers"]).status_code == 200


def test_06_maximum_energy_is_enforced(
    client: TestClient, db_session: Session, player: dict, restore_system_settings: None
) -> None:
    _seed(db_session)
    user_id = player["user"].id
    _set_energy(db_session, user_id, 999, seconds_ago=86_400)
    status = client.get(STATUS_URL, headers=player["headers"]).json()
    assert status["current_energy"] == 1000
    assert status["seconds_to_next_energy"] == 0
    tapped = _tap(client, player["headers"]).json()
    # No overflow time was banked: the next energy needs a full 3 seconds.
    assert tapped["current_energy"] == 999
    assert 2.5 < tapped["seconds_to_next_energy"] <= 3.0

    _set_setting(db_session, "max_energy", 500)
    status = client.get(STATUS_URL, headers=player["headers"]).json()
    assert status["current_energy"] == 500 and status["max_energy"] == 500
    assert _user(db_session, user_id).max_energy == 500


def test_07_configured_200ms_cooldown_is_enforced(
    client: TestClient, db_session: Session, player: dict, restore_system_settings: None
) -> None:
    _seed(db_session)
    _set_setting(db_session, "tap_cooldown_ms", 200)
    user_id = player["user"].id
    assert _tap(client, player["headers"]).status_code == 200
    fast = _tap(client, player["headers"])
    assert fast.status_code == 429, fast.text
    assert "cooldown" in fast.json()["detail"].lower()
    assert _user(db_session, user_id).current_energy == 999  # rejected tap used no energy

    user = _user(db_session, user_id)
    user.last_valid_tap = datetime.now(timezone.utc) - timedelta(milliseconds=250)
    db_session.commit()
    ok = _tap(client, player["headers"])
    assert ok.status_code == 200, ok.text
    assert ok.json()["current_points"] == 2
    assert ok.json()["current_energy"] == 998
    assert ok.json()["remaining_cooldown_ms"] > 0


def test_08_device_clock_manipulation_has_no_effect(
    client: TestClient, db_session: Session, player: dict, restore_system_settings: None
) -> None:
    _seed(db_session)
    _set_setting(db_session, "tap_cooldown_ms", 200)
    user_id = player["user"].id
    _set_energy(db_session, user_id, 5)
    future = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    first = _tap(
        client,
        player["headers"],
        client_timestamp=future,
        timestamp=future,
        current_energy=1000,
        points_awarded=9999,
    )
    assert first.status_code == 200, first.text
    assert first.json()["points_awarded"] == 1
    assert first.json()["current_energy"] == 4
    # A "future" device clock does not skip the server cooldown either.
    second = _tap(client, player["headers"], client_timestamp=future)
    assert second.status_code == 429
    # Status ignores client-sent clock headers.
    status = client.get(
        STATUS_URL, headers={**player["headers"], "Date": "Wed, 01 Jan 2031 00:00:00 GMT"}
    ).json()
    assert status["current_energy"] == 4
    assert _balance(db_session, user_id).current_points == 1


def test_09_duplicate_request_does_not_award_or_consume_twice(
    client: TestClient, db_session: Session, player: dict, restore_system_settings: None
) -> None:
    _seed(db_session)
    user_id = player["user"].id
    batch = _batch()
    first = _tap(client, player["headers"], batch=batch)
    replay = _tap(client, player["headers"], batch=batch)
    assert first.status_code == 200 and replay.status_code == 200
    assert replay.json()["idempotent"] is True
    assert replay.json()["current_points"] == 1
    assert replay.json()["current_energy"] == 999
    assert replay.json()["transaction_id"] == first.json()["transaction_id"]
    assert _user(db_session, user_id).current_energy == 999
    assert _user(db_session, user_id).total_valid_taps == 1


def _concurrent_taps(user_id: int, batch_ids: list[str]) -> list[object]:
    factory = get_sessionmaker()
    barrier = threading.Barrier(len(batch_ids))
    results: list[object] = [None] * len(batch_ids)

    def worker(index: int, batch_id: str) -> None:
        session = factory()
        try:
            user = session.get(User, user_id)
            barrier.wait()
            response = submit_taps(
                TapRequest(tap_count=1, client_batch_id=batch_id), current_user=user, db=session
            )
            session.commit()
            results[index] = response
        except HTTPException as exc:
            session.rollback()
            results[index] = exc
        except Exception as exc:  # pragma: no cover - surfaced by assertions
            session.rollback()
            results[index] = exc
        finally:
            session.close()

    threads = [threading.Thread(target=worker, args=(i, b)) for i, b in enumerate(batch_ids)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return results


def test_10_simultaneous_requests_cannot_create_extra_rewards(
    db_session: Session, player: dict, restore_system_settings: None
) -> None:
    _seed(db_session)
    user_id = player["user"].id
    _set_energy(db_session, user_id, 5)
    results = _concurrent_taps(user_id, [_batch() for _ in range(10)])
    accepted = [r for r in results if not isinstance(r, Exception)]
    rejected = [r for r in results if isinstance(r, HTTPException)]
    assert len(accepted) == 5, results
    assert len(rejected) == 5
    assert all(r.status_code == 429 and r.detail["code"] == "energy_depleted" for r in rejected)
    user = _user(db_session, user_id)
    assert user.current_energy == 0
    assert user.total_valid_taps == 5
    assert _balance(db_session, user_id).current_points == 5

    # Same idempotency key fired concurrently: exactly one credit.
    _set_energy(db_session, user_id, 100)
    same = _batch()
    results = _concurrent_taps(user_id, [same] * 8)
    assert not [r for r in results if isinstance(r, Exception) and not isinstance(r, HTTPException)], results
    assert _balance(db_session, user_id).current_points == 6
    assert _user(db_session, user_id).current_energy == 99

    # With an admin cooldown, a simultaneous burst yields exactly one valid tap.
    _set_setting(db_session, "tap_cooldown_ms", 200)
    user = _user(db_session, user_id)
    user.last_valid_tap = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.commit()
    results = _concurrent_taps(user_id, [_batch() for _ in range(8)])
    assert len([r for r in results if not isinstance(r, Exception)]) == 1, results
    assert _balance(db_session, user_id).current_points == 7


def test_11_existing_balance_and_user_data_remain_intact(
    client: TestClient, db_session: Session, player: dict, restore_system_settings: None
) -> None:
    _seed(db_session)
    user_id = player["user"].id
    balance = _balance(db_session, user_id)
    balance.current_points = 2534
    balance.total_earned = 2534
    db_session.commit()
    me = client.get(ME_URL, headers=player["headers"])
    assert me.status_code == 200, me.text
    assert me.json()["balance"]["current_points"] == 2534
    assert me.json()["energy"]["current_energy"] == 1000
    assert me.json()["energy"]["max_energy"] == 1000
    tapped = _tap(client, player["headers"]).json()
    assert tapped["current_points"] == 2535
    user = _user(db_session, user_id)
    assert user.username == player["user"].username
    assert user.referral_code == player["user"].referral_code
    assert _balance(db_session, user_id).total_earned == 2535


def test_12_energy_regenerates_while_app_is_closed(
    client: TestClient, db_session: Session, player: dict, restore_system_settings: None
) -> None:
    _seed(db_session)
    user_id = player["user"].id
    _set_energy(db_session, user_id, 900, seconds_ago=300)
    me = client.get(ME_URL, headers=player["headers"]).json()
    assert me["energy"]["current_energy"] == 1000
    _set_energy(db_session, user_id, 900, seconds_ago=150)
    status = client.get(STATUS_URL, headers=player["headers"]).json()
    assert status["current_energy"] == 950


def test_tapping_disabled_by_admin_is_rejected(
    client: TestClient, db_session: Session, player: dict, restore_system_settings: None
) -> None:
    _seed(db_session)
    _set_setting(db_session, "tapping_enabled", False)
    response = _tap(client, player["headers"])
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "tapping_disabled"
    assert _balance(db_session, player["user"].id).current_points == 0
    assert _user(db_session, player["user"].id).current_energy == 1000
    assert client.get(STATUS_URL, headers=player["headers"]).json()["tapping_enabled"] is False


# ---------------------------------------------------------------------------
# Admin settings
# ---------------------------------------------------------------------------


def _admin_headers(client: TestClient, db_session: Session) -> dict[str, str]:
    username = f"kryvex_energy_admin_{uuid.uuid4().hex[:6]}"
    password = "AdminTest-Passw0rd!"
    upsert_admin(db_session, username=username, password=password, email=f"{username}@kryvex.test", role="admin")
    db_session.commit()
    response = client.post(ADMIN_LOGIN, json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return auth_header(response.json()["access_token"])


def test_admin_can_view_and_update_energy_settings_with_validation(
    client: TestClient, db_session: Session, player: dict, restore_system_settings: None
) -> None:
    _seed(db_session)
    headers = _admin_headers(client, db_session)
    current = client.get(ADMIN_SETTINGS, headers=headers).json()
    for key, value in {
        "tap_reward": 1,
        "points_per_tap": 1,
        "max_energy": 1000,
        "energy_per_tap": 1,
        "energy_regen_seconds": 3,
        "tap_cooldown_ms": 0,
        "tapping_enabled": True,
        "daily_tap_limit": None,
        "max_taps_per_minute": 1000,
    }.items():
        assert current[key] == value, key

    patched = client.patch(
        ADMIN_SETTINGS,
        headers=headers,
        json={
            "points_per_tap": 2,
            "max_energy": 2000,
            "energy_per_tap": 2,
            "energy_regen_seconds": 5,
            "tap_cooldown_ms": 0,
            "tapping_enabled": True,
        },
    )
    assert patched.status_code == 200, patched.text
    settings = patched.json()["settings"]
    assert settings["tap_reward"] == 2 and settings["max_energy"] == 2000
    assert settings["energy_per_tap"] == 2 and settings["energy_regen_seconds"] == 5

    tapped = _tap(client, player["headers"]).json()
    assert tapped["points_awarded"] == 2
    assert tapped["max_energy"] == 2000
    assert tapped["current_energy"] == 998  # was full at 1000, costs 2
    assert tapped["energy_regen_seconds"] == 5

    for bad in (
        {"max_energy": 0},
        {"energy_per_tap": 0},
        {"energy_regen_seconds": 0},
        {"points_per_tap": 0},
        {"tap_cooldown_ms": -1},
        {"energy_per_tap": 5000},
    ):
        response = client.patch(ADMIN_SETTINGS, headers=headers, json=bad)
        assert response.status_code == 422, (bad, response.text)

    assert client.patch(ADMIN_SETTINGS, json={"max_energy": 10}).status_code in {401, 403}


# ---------------------------------------------------------------------------
# Alembic 0004 migration keeps existing data
# ---------------------------------------------------------------------------


def _alembic(url: str, *args: str) -> None:
    env = {**os.environ, "DATABASE_URL": url}
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args], cwd=ROOT, env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_migration_0004_preserves_existing_users_balances_and_transactions() -> None:
    schema = f"mig_energy_{uuid.uuid4().hex[:8]}"
    base_url = get_database_url()
    sep = "&" if "?" in base_url else "?"
    url = f"{base_url}{sep}options=-csearch_path%3D{schema}"
    admin_engine = create_engine(base_url)
    with admin_engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        _alembic(url, "upgrade", "0003_tap_pace_200ms")
        engine = create_engine(url)
        with engine.begin() as conn:
            user_id = conn.execute(
                text(
                    "INSERT INTO users (telegram_id, username, referral_code) "
                    "VALUES (777000111, 'legacy_player', 'KVLEGACY0001') RETURNING id"
                )
            ).scalar_one()
            conn.execute(
                text(
                    "INSERT INTO balances (user_id, current_points, total_earned, total_taps) "
                    "VALUES (:u, 2534, 2534, 34)"
                ),
                {"u": user_id},
            )
            conn.execute(
                text(
                    "INSERT INTO transactions (user_id, tx_type, amount, balance_after, description, idempotency_key) "
                    "VALUES (:u, 'tap', 34, 2534, 'legacy taps', 'legacy:1')"
                ),
                {"u": user_id},
            )
            conn.execute(
                text(
                    "INSERT INTO taps (user_id, tap_date, tap_count, points_awarded, client_batch_id) "
                    "VALUES (:u, CURRENT_DATE, 34, 34, 'legacy-batch-1')"
                ),
                {"u": user_id},
            )
            conn.execute(
                text(
                    "INSERT INTO system_settings (key, value, description) VALUES "
                    "('tap_cooldown_ms', '200'::jsonb, 'old'), "
                    "('max_taps_per_minute', '300'::jsonb, 'old'), "
                    "('tap_reward_points', '1'::jsonb, 'old')"
                )
            )

        _alembic(url, "upgrade", "head")
        with engine.begin() as conn:
            row = conn.execute(
                text(
                    "SELECT u.username, u.current_energy, u.max_energy, u.last_energy_update, "
                    "u.total_valid_taps, u.total_tap_points, u.last_valid_tap, "
                    "b.current_points, b.total_earned, b.total_taps "
                    "FROM users u JOIN balances b ON b.user_id = u.id WHERE u.id = :u"
                ),
                {"u": user_id},
            ).one()
            assert row.username == "legacy_player"
            assert row.current_energy == 1000 and row.max_energy == 1000
            assert row.last_energy_update is not None
            assert row.total_valid_taps == 34 and row.total_tap_points == 34
            assert row.last_valid_tap is not None
            assert (row.current_points, row.total_earned, row.total_taps) == (2534, 2534, 34)
            assert conn.execute(text("SELECT COUNT(*) FROM transactions")).scalar_one() == 1
            settings = dict(conn.execute(text("SELECT key, value FROM system_settings")).all())
            assert settings["tap_cooldown_ms"] == 0
            assert settings["max_taps_per_minute"] == 1000
            assert settings["max_energy"] == 1000
            assert settings["energy_per_tap"] == 1
            assert settings["energy_regen_seconds"] == 3
            assert settings["tapping_enabled"] is True

        # Downgrade + re-upgrade stays non-destructive for balances / ledger.
        _alembic(url, "downgrade", "0003_tap_pace_200ms")
        _alembic(url, "upgrade", "head")
        with engine.begin() as conn:
            assert conn.execute(text("SELECT current_points FROM balances")).scalar_one() == 2534
            assert conn.execute(text("SELECT COUNT(*) FROM transactions")).scalar_one() == 1
        engine.dispose()
    finally:
        with admin_engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin_engine.dispose()
