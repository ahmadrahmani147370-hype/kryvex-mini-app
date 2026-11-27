"""Tap reliability: the 13 required tap scenarios against real PostgreSQL.

These tests exercise the HTTP API (one tap per request, one idempotency id per
tap, exactly what the Mini App now sends) and verify the database balance,
the immutable ledger and the taps table after every scenario. Concurrency is
tested with real parallel HTTP requests against a live uvicorn server.
"""

from __future__ import annotations

import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.db.models import Balance, SystemSetting, Tap, Transaction, User
from backend.db.seed import seed_defaults
from backend.main import create_app

TAPS_URL = "/api/v1/taps"
STATUS_URL = "/api/v1/taps/status"


def _id() -> str:
    return f"tap_{uuid.uuid4().hex}"


def _seed(db: Session) -> None:
    seed_defaults(db)
    db.commit()


def _set_setting(db: Session, key: str, value) -> None:
    row = db.get(SystemSetting, key)
    assert row is not None, key
    row.value = value
    db.commit()


def _set_energy(db: Session, user_id: int, energy: int, *, seconds_ago: float = 0.0) -> None:
    db.expire_all()
    user = db.get(User, user_id)
    user.current_energy = energy
    user.last_energy_update = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    db.commit()


def _db_state(db: Session, user_id: int) -> dict:
    db.expire_all()
    balance = db.get(Balance, user_id)
    ledger = db.execute(
        select(func.coalesce(func.sum(Transaction.amount), 0)).where(
            Transaction.user_id == user_id, Transaction.tx_type == "tap"
        )
    ).scalar_one()
    rows = db.execute(
        select(func.count(Transaction.id)).where(
            Transaction.user_id == user_id, Transaction.tx_type == "tap"
        )
    ).scalar_one()
    taps = db.execute(
        select(func.coalesce(func.sum(Tap.tap_count), 0)).where(Tap.user_id == user_id)
    ).scalar_one()
    user = db.get(User, user_id)
    return {
        "points": balance.current_points,
        "total_taps": balance.total_taps,
        "ledger_sum": int(ledger),
        "ledger_rows": int(rows),
        "taps_sum": int(taps),
        "energy": user.current_energy,
    }


def _tap(client: TestClient, headers: dict, tap_id: str | None = None):
    return client.post(TAPS_URL, json={"tap_count": 1, "client_batch_id": tap_id or _id()}, headers=headers)


@pytest.fixture
def ready(db_session: Session, player: dict, restore_system_settings: None) -> dict:
    _seed(db_session)
    _set_setting(db_session, "tap_cooldown_ms", 0)
    _set_energy(db_session, player["user"].id, 1000)
    return player


def test_default_cooldown_is_zero_and_rules_are_preserved(client: TestClient, ready: dict) -> None:
    status = client.get(STATUS_URL, headers=ready["headers"]).json()
    assert status["tap_cooldown_ms"] == 0  # Ahmed removed the 0.2s cooldown (admin can restore 200ms)
    assert status["points_per_tap"] == 1
    assert status["max_energy"] == 1000
    assert status["energy_per_tap"] == 1
    assert status["energy_regen_seconds"] == 3
    assert status["daily_tap_limit"] is None


@pytest.mark.parametrize("taps", [1, 2, 5, 10])
def test_n_taps_add_exactly_n_points(client: TestClient, db_session: Session, ready: dict, taps: int) -> None:
    """Scenarios 1-4: each tap request immediately returns the new balance."""
    user_id = ready["user"].id
    for i in range(1, taps + 1):
        res = _tap(client, ready["headers"])
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["points_awarded"] == 1 and body["tap_count"] == 1
        # The very response of tap i already carries the committed balance.
        assert body["current_points"] == i
        assert body["current_energy"] == 1000 - i
        assert _db_state(db_session, user_id)["points"] == i
    state = _db_state(db_session, user_id)
    assert state == {
        "points": taps, "total_taps": taps, "ledger_sum": taps, "ledger_rows": taps,
        "taps_sum": taps, "energy": 1000 - taps,
    }


def test_rapid_taps_do_not_lose_requests(client: TestClient, db_session: Session, ready: dict) -> None:
    """Scenario 5: 60 back-to-back taps with no delay (cooldown 0)."""
    ids = [_id() for _ in range(60)]
    results = [_tap(client, ready["headers"], tap_id) for tap_id in ids]
    assert all(r.status_code == 200 for r in results), [r.text for r in results if r.status_code != 200]
    assert [r.json()["current_points"] for r in results] == list(range(1, 61))
    state = _db_state(db_session, ready["user"].id)
    assert state["points"] == state["ledger_sum"] == state["taps_sum"] == 60


def test_duplicate_request_ids_do_not_award_twice(client: TestClient, db_session: Session, ready: dict) -> None:
    """Scenario 6."""
    tap_id = _id()
    first = _tap(client, ready["headers"], tap_id)
    replays = [_tap(client, ready["headers"], tap_id) for _ in range(4)]
    assert first.status_code == 200 and first.json()["idempotent"] is False
    assert all(r.status_code == 200 and r.json()["idempotent"] is True for r in replays)
    assert all(r.json()["current_points"] == 1 for r in replays)
    state = _db_state(db_session, ready["user"].id)
    assert state["points"] == 1 and state["ledger_rows"] == 1 and state["energy"] == 999


def test_rejected_taps_do_not_award_points(client: TestClient, db_session: Session, ready: dict) -> None:
    """Scenario 7: disabled tapping, invalid payloads and banned users never credit."""
    headers = ready["headers"]
    _set_setting(db_session, "tapping_enabled", False)
    res = _tap(client, headers)
    assert res.status_code == 403 and res.json()["detail"]["code"] == "tapping_disabled"
    _set_setting(db_session, "tapping_enabled", True)
    assert client.post(TAPS_URL, json={"tap_count": 0, "client_batch_id": _id()}, headers=headers).status_code == 422
    assert client.post(TAPS_URL, json={"tap_count": -5, "client_batch_id": _id()}, headers=headers).status_code == 422
    assert client.post(TAPS_URL, json={"tap_count": 1}, headers=headers).status_code == 422
    assert client.post(TAPS_URL, json={"tap_count": 1, "client_batch_id": _id()}).status_code == 401
    # Client-sent balances/points are ignored.
    res = client.post(
        TAPS_URL,
        json={"tap_count": 1, "client_batch_id": _id(), "points": 999999, "current_points": 999999},
        headers=headers,
    )
    assert res.status_code == 200 and res.json()["current_points"] == 1
    state = _db_state(db_session, ready["user"].id)
    assert state["points"] == 1 and state["ledger_rows"] == 1


def test_insufficient_energy_prevents_a_tap(client: TestClient, db_session: Session, ready: dict) -> None:
    """Scenario 8."""
    user_id = ready["user"].id
    _set_energy(db_session, user_id, 2)
    assert _tap(client, ready["headers"]).status_code == 200
    assert _tap(client, ready["headers"]).status_code == 200
    res = _tap(client, ready["headers"])
    assert res.status_code == 429
    assert res.json()["detail"]["code"] == "energy_depleted"
    assert res.json()["detail"]["current_energy"] == 0
    state = _db_state(db_session, user_id)
    assert state["points"] == 2 and state["energy"] == 0 and state["ledger_rows"] == 2


def test_configured_cooldown_is_enforced(client: TestClient, db_session: Session, ready: dict) -> None:
    """Scenario 9: with the admin cooldown set back to 200ms."""
    _set_setting(db_session, "tap_cooldown_ms", 200)
    first = _tap(client, ready["headers"])
    assert first.status_code == 200
    assert 0 < first.json()["remaining_cooldown_ms"] <= 200
    fast = _tap(client, ready["headers"])
    assert fast.status_code == 429
    assert "cooldown" in fast.json()["detail"].lower()
    precise = int(fast.headers["X-Retry-After-Ms"])
    assert 0 < precise <= 200
    assert int(fast.headers["Retry-After"]) >= 1
    time.sleep(precise / 1000 + 0.03)
    ok = _tap(client, ready["headers"])
    assert ok.status_code == 200 and ok.json()["current_points"] == 2
    state = _db_state(db_session, ready["user"].id)
    assert state["points"] == 2 and state["ledger_rows"] == 2


def test_energy_regenerates_after_closing_and_reopening(client: TestClient, db_session: Session, ready: dict) -> None:
    """Scenario 10: energy is computed from server timestamps on reopen."""
    user_id = ready["user"].id
    _set_energy(db_session, user_id, 10, seconds_ago=30.5)
    status = client.get(STATUS_URL, headers=ready["headers"]).json()
    assert status["current_energy"] == 20
    me = client.get("/api/v1/auth/me", headers=ready["headers"]).json()
    assert me["energy"]["current_energy"] == 20
    _set_energy(db_session, user_id, 900, seconds_ago=3600)
    assert client.get(STATUS_URL, headers=ready["headers"]).json()["current_energy"] == 1000
    # Device time sent by the client is ignored.
    res = client.post(
        TAPS_URL,
        json={"tap_count": 1, "client_batch_id": _id(), "client_time": "2099-01-01T00:00:00Z"},
        headers={**ready["headers"], "Date": "Wed, 01 Jan 2099 00:00:00 GMT"},
    )
    assert res.status_code == 200 and res.json()["current_energy"] == 999


@pytest.fixture
def live_server():
    """Run the real app in uvicorn so requests are truly concurrent."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    config = uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


def test_concurrent_taps_do_not_corrupt_balances(db_session: Session, ready: dict, live_server: str) -> None:
    """Scenario 11: 40 parallel tap requests + 10 parallel replays of one id."""
    headers = ready["headers"]
    ids = [_id() for _ in range(40)]
    dup = _id()

    def fire(tap_id: str) -> httpx.Response:
        with httpx.Client(base_url=live_server, timeout=30) as http:
            return http.post(TAPS_URL, json={"tap_count": 1, "client_batch_id": tap_id}, headers=headers)

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(fire, ids + [dup] * 10))
    assert all(r.status_code == 200 for r in results), [r.text for r in results if r.status_code != 200]
    fresh = [r.json() for r in results if not r.json()["idempotent"]]
    assert len(fresh) == 41  # 40 unique + exactly one credit for the duplicated id
    # Every credited response reports a distinct, gap-free balance.
    assert sorted(r["current_points"] for r in fresh) == list(range(1, 42))
    state = _db_state(db_session, ready["user"].id)
    assert state == {
        "points": 41, "total_taps": 41, "ledger_sum": 41, "ledger_rows": 41,
        "taps_sum": 41, "energy": 959,
    }


def test_response_balance_matches_backend_balance(client: TestClient, db_session: Session, ready: dict) -> None:
    """Scenario 12: the balance the UI renders is the committed DB balance."""
    for _ in range(7):
        body = _tap(client, ready["headers"]).json()
        state = _db_state(db_session, ready["user"].id)
        assert body["current_points"] == state["points"] == state["ledger_sum"]
        assert body["total_taps"] == state["total_taps"]
        assert body["current_energy"] == state["energy"]
    status = client.get(STATUS_URL, headers=ready["headers"]).json()
    assert status["current_points"] == _db_state(db_session, ready["user"].id)["points"] == 7


def test_failed_commit_never_reports_points(db_session: Session, ready: dict, monkeypatch) -> None:
    """Scenario 13: if the DB commit fails, the client gets an error, not a balance.

    Regression for the root cause: FastAPI's default dependency scope
    committed the session only AFTER the response was sent, so a failed commit
    still returned 200 with points that were never saved.
    """
    from sqlalchemy.orm import Session as OrmSession

    real_commit = OrmSession.commit
    calls = {"n": 0}

    def flaky_commit(self):
        calls["n"] += 1
        raise RuntimeError("simulated database failure during commit")

    app = create_app()
    with TestClient(app, raise_server_exceptions=False) as client:
        monkeypatch.setattr(OrmSession, "commit", flaky_commit)
        res = _tap(client, ready["headers"])
        monkeypatch.setattr(OrmSession, "commit", real_commit)
        assert calls["n"] >= 1
        assert res.status_code == 500
        assert "current_points" not in res.text
        state = _db_state(db_session, ready["user"].id)
        assert state["points"] == 0 and state["ledger_rows"] == 0 and state["energy"] == 1000
        # The retry of the same tap succeeds exactly once afterwards.
        ok = _tap(client, ready["headers"])
        assert ok.status_code == 200 and ok.json()["current_points"] == 1


def test_db_session_commits_before_the_response_is_sent() -> None:
    """Every route uses the function-scoped DB dependency (commit-before-response)."""
    import re
    from pathlib import Path

    backend = Path(__file__).resolve().parents[2] / "backend"
    offenders = []
    for path in backend.rglob("*.py"):
        for lineno, line in enumerate(path.read_text().splitlines(), 1):
            for match in re.finditer(r"Depends\(get_db([^)]*)\)", line):
                if 'scope="function"' not in match.group(1):
                    offenders.append(f"{path.relative_to(backend)}:{lineno}")
    assert offenders == []


def test_migration_0006_adds_index_without_touching_data() -> None:
    """0005 -> 0006 -> 0005 -> head keeps balances, ledger and taps intact."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    from sqlalchemy import create_engine, text

    from backend.db.session import get_database_url

    root = Path(__file__).resolve().parents[2]

    def alembic(url: str, *args: str) -> None:
        result = subprocess.run(
            [sys.executable, "-m", "alembic", *args], cwd=root,
            env={**os.environ, "DATABASE_URL": url}, capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr

    schema = f"mig_taps_{uuid.uuid4().hex[:8]}"
    base_url = get_database_url()
    sep = "&" if "?" in base_url else "?"
    url = f"{base_url}{sep}options=-csearch_path%3D{schema}"
    admin_engine = create_engine(base_url)
    with admin_engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        alembic(url, "upgrade", "0005_boss_battle_system")
        engine = create_engine(url)
        with engine.begin() as conn:
            user_id = conn.execute(text(
                "INSERT INTO users (telegram_id, username, referral_code) "
                "VALUES (777000333, 'legacy_taps', 'KVLEGACYT001') RETURNING id")).scalar_one()
            conn.execute(text("INSERT INTO balances (user_id, current_points, total_earned, total_taps) "
                              "VALUES (:u, 4321, 4321, 7)"), {"u": user_id})
            conn.execute(text("INSERT INTO transactions (user_id, tx_type, amount, balance_after, description, idempotency_key) "
                              "VALUES (:u, 'tap', 7, 7, 'legacy', 'legacy:taps:1')"), {"u": user_id})
            conn.execute(text("INSERT INTO taps (user_id, tap_date, tap_count, points_awarded, client_batch_id) "
                              "VALUES (:u, CURRENT_DATE, 7, 7, 'legacy-batch-1')"), {"u": user_id})

        def snapshot():
            with engine.begin() as conn:
                return (
                    conn.execute(text("SELECT current_points, total_taps FROM balances WHERE user_id = :u"), {"u": user_id}).one(),
                    conn.execute(text("SELECT COUNT(*), SUM(amount) FROM transactions")).one(),
                    conn.execute(text("SELECT COUNT(*), SUM(tap_count) FROM taps")).one(),
                )

        def indexes():
            with engine.begin() as conn:
                return {r[0] for r in conn.execute(text(
                    "SELECT indexname FROM pg_indexes WHERE schemaname = current_schema() AND tablename = 'taps'"))}

        before = snapshot()
        alembic(url, "upgrade", "0006_taps_user_created_index")
        assert "ix_taps_user_id_created_at" in indexes()
        assert snapshot() == before
        alembic(url, "downgrade", "0005_boss_battle_system")
        assert "ix_taps_user_id_created_at" not in indexes()
        assert snapshot() == before
        alembic(url, "upgrade", "head")
        assert "ix_taps_user_id_created_at" in indexes()
        assert snapshot() == before
        engine.dispose()
    finally:
        with admin_engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin_engine.dispose()


def test_app_code_and_api_are_not_served_stale(client: TestClient) -> None:
    """Deploys must reach Telegram's WebView: app code revalidates, API never caches."""
    index = client.get("/")
    script = client.get("/js/tapEngine.js")
    assert index.status_code == 200 and index.headers["cache-control"] == "no-cache"
    assert script.status_code == 200 and script.headers["cache-control"] == "no-cache"
    assert client.get("/api/v1/health").headers["cache-control"] == "no-store"
    etag = script.headers.get("etag")
    if etag:
        assert client.get("/js/tapEngine.js", headers={"If-None-Match": etag}).status_code == 304
