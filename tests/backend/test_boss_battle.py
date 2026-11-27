"""Real PostgreSQL tests for the Global Multiplayer Boss Battle system.

Covers all 15 required edge cases plus authentication, admin permissions,
audit logging, image handling, leaderboard ordering and the Alembic
0004 -> 0005 -> 0004 -> 0005 migration. No mocks of the database, row locks,
unique indexes or check constraints.
"""

from __future__ import annotations

import base64
import os
import secrets
import string
import subprocess
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from backend.core.security import create_access_token
from backend.db.create_admin import upsert_admin
from backend.db.models import (
    AdminAuditLog,
    Balance,
    Boss,
    BossAttack,
    BossEventHistory,
    BossParticipant,
    BossRewardDistribution,
    FraudScore,
    Transaction,
    User,
)
from backend.db.session import get_database_url, get_sessionmaker
from backend.services import boss as boss_service
from backend.services.boss import BossError, perform_attack
from tests.backend.conftest import auth_header

ROOT = Path(__file__).resolve().parents[2]
CURRENT = "/api/v1/boss/current"
ATTACK = "/api/v1/boss/attack"
ADMIN_LOGIN = "/api/v1/admin/login"
ADMIN_BOSSES = "/api/v1/admin/bosses"
PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


# ---------------------------------------------------------------------------
# Fixtures & helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _key() -> str:
    return f"atk-{uuid.uuid4().hex}"


def _retire_open_bosses() -> None:
    session = get_sessionmaker()()
    try:
        session.execute(
            update(Boss)
            .where(Boss.status.in_(("active", "upcoming")))
            .values(status="stopped", stopped_at=func.now())
        )
        session.commit()
    finally:
        session.close()


@pytest.fixture(autouse=True)
def isolated_boss_state():
    """Only one Boss may be active at a time, so retire leftovers around each test."""
    _retire_open_bosses()
    boss_service._attack_fault_hook = None
    boss_service._reward_fault_hook = None
    yield
    boss_service._attack_fault_hook = None
    boss_service._reward_fault_hook = None
    _retire_open_bosses()


@pytest.fixture
def make_player(db_session: Session, created_telegram_ids: list[int]):
    def factory(username: str | None = "auto", first_name: str | None = "Boss") -> dict:
        telegram_id = secrets.randbelow(1_000_000_000) + 900_000_000
        created_telegram_ids.append(telegram_id)
        alphabet = string.ascii_uppercase + string.digits
        user = User(
            telegram_id=telegram_id,
            username=(f"boss_{telegram_id}" if username == "auto" else username),
            first_name=first_name,
            referral_code="KB" + "".join(secrets.choice(alphabet) for _ in range(10)),
        )
        db_session.add(user)
        db_session.flush()
        db_session.add(Balance(user_id=user.id, current_points=0, total_earned=0, total_taps=0))
        db_session.add(FraudScore(user_id=user.id, score=0, risk_level="low", signals={}))
        db_session.commit()
        token = create_access_token(user.id, user.telegram_id)
        return {"id": user.id, "user": user, "headers": auth_header(token)}

    return factory


def _make_boss(db: Session, **overrides) -> Boss:
    now = _now()
    values = {
        "name": "Test Titan",
        "total_hp": 1_000_000,
        "status": "active",
        "start_time": now - timedelta(minutes=1),
        "end_time": now + timedelta(hours=24),
        "attack_damage_min": 10,
        "attack_damage_max": 10,
        "attack_cooldown_seconds": 0,
    }
    values.update(overrides)
    values.setdefault("current_hp", values["total_hp"])
    boss = Boss(**values)
    db.add(boss)
    db.commit()
    db.refresh(boss)
    return boss


def _boss(db: Session, boss_id: int) -> Boss:
    db.expire_all()
    return db.get(Boss, boss_id)


def _participant(db: Session, boss_id: int, user_id: int) -> BossParticipant | None:
    db.expire_all()
    return db.execute(
        select(BossParticipant).where(BossParticipant.boss_id == boss_id, BossParticipant.user_id == user_id)
    ).scalar_one_or_none()


def _balance(db: Session, user_id: int) -> int:
    db.expire_all()
    return int(db.get(Balance, user_id).current_points)


def _attack_count(db: Session, boss_id: int) -> int:
    return int(db.execute(select(func.count(BossAttack.id)).where(BossAttack.boss_id == boss_id)).scalar_one())


def _attack(client: TestClient, headers: dict, key: str | None = None, **extra):
    return client.post(ATTACK, headers=headers, json={"idempotency_key": key or _key(), **extra})


def _service_attack(user_id: int, key: str | None = None, boss_id: int | None = None):
    session = get_sessionmaker()()
    try:
        result = perform_attack(session, user_id=user_id, idempotency_key=key or _key(), boss_id=boss_id)
        out = {
            "damage": int(result.attack.damage_dealt),
            "killing_blow": bool(result.attack.is_killing_blow),
            "idempotent": result.idempotent,
            "attack_id": result.attack.id,
        }
        session.commit()
        return out
    except BossError as exc:
        if exc.persist:
            session.commit()
        else:
            session.rollback()
        return exc
    except Exception as exc:  # pragma: no cover - surfaced by assertions
        session.rollback()
        return exc
    finally:
        session.close()


def _concurrent(calls: list[tuple[int, str | None]]) -> list[object]:
    barrier = threading.Barrier(len(calls))
    results: list[object] = [None] * len(calls)

    def worker(index: int, user_id: int, key: str | None) -> None:
        barrier.wait()
        results[index] = _service_attack(user_id, key)

    threads = [threading.Thread(target=worker, args=(i, u, k)) for i, (u, k) in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return results


def _admin_headers(client: TestClient, db: Session) -> tuple[dict[str, str], int]:
    username = f"boss_admin_{secrets.token_hex(3)}"
    password = "AdminTest-Passw0rd!"
    admin, _ = upsert_admin(db, username=username, password=password, email=f"{username}@kryvex.test")
    db.commit()
    response = client.post(ADMIN_LOGIN, json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return auth_header(response.json()["access_token"]), admin.id


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------


def test_boss_endpoints_require_authentication(client: TestClient, db_session: Session, make_player) -> None:
    boss = _make_boss(db_session)
    assert client.get(CURRENT).status_code == 401
    assert client.post(ATTACK, json={"idempotency_key": _key()}).status_code == 401
    assert client.get(CURRENT, headers=auth_header("not-a-jwt")).status_code == 401
    assert client.get(f"/api/v1/boss/{boss.id}/leaderboard").status_code == 401
    assert client.post(f"/api/v1/boss/{boss.id}/rewards/claim").status_code == 401

    player = make_player()
    # A player JWT is never accepted by admin Boss endpoints.
    assert client.get(ADMIN_BOSSES, headers=player["headers"]).status_code in {401, 403}
    assert client.post(ADMIN_BOSSES, headers=player["headers"], json={"name": "x", "total_hp": 1}).status_code in {401, 403}
    assert client.post(f"{ADMIN_BOSSES}/{boss.id}/stop", headers=player["headers"]).status_code in {401, 403}
    assert client.post(f"{ADMIN_BOSSES}/{boss.id}/rewards/retry").status_code == 401
    # Banned players cannot attack.
    db_session.expire_all()
    user = db_session.get(User, player["id"])
    user.status = "banned"
    db_session.commit()
    assert _attack(client, player["headers"]).status_code == 403


def test_current_battle_view_and_valid_attack(client: TestClient, db_session: Session, make_player) -> None:
    boss = _make_boss(db_session, attack_damage_min=10, attack_damage_max=25)
    player = make_player()
    view = client.get(CURRENT, headers=player["headers"]).json()
    assert view["boss"]["id"] == boss.id and view["boss"]["status"] == "active"
    assert view["player"]["current_energy"] == 100 and view["player"]["max_attack_energy"] == 100
    assert view["player"]["rank"] is None and view["leaderboard"] == []
    assert view["reward_rules"]["participation_reward"] == 500
    assert view["reward_rules"]["rank_1_reward"] == 10_000
    assert "not cryptocurrency" in view["reward_rules"]["disclaimer"]

    response = _attack(client, player["headers"])
    assert response.status_code == 200, response.text
    body = response.json()
    damage = body["attack"]["damage_dealt"]
    assert 10 <= damage <= 25
    assert body["boss"]["current_hp"] == 1_000_000 - damage
    assert body["player"]["current_energy"] == 99
    assert body["player"]["total_damage"] == damage and body["player"]["attack_count"] == 1
    assert body["player"]["rank"] == 1
    assert body["leaderboard"][0]["user_id"] == player["id"]
    assert body["boss"]["total_participants"] == 1
    stored = _boss(db_session, boss.id)
    assert stored.current_hp == 1_000_000 - damage and stored.total_damage == damage and stored.total_attacks == 1


# ---------------------------------------------------------------------------
# Edge case 1: two players attack simultaneously
# ---------------------------------------------------------------------------


def test_01_two_players_attack_simultaneously(db_session: Session, make_player) -> None:
    boss = _make_boss(db_session, attack_damage_min=10, attack_damage_max=25)
    a, b = make_player(), make_player()
    results = _concurrent([(a["id"], None), (b["id"], None)])
    assert all(isinstance(r, dict) for r in results), results
    dealt = sum(r["damage"] for r in results)
    stored = _boss(db_session, boss.id)
    assert stored.current_hp == 1_000_000 - dealt
    assert stored.total_damage == dealt
    assert stored.total_attacks == 2 and stored.total_participants == 2

    # Larger burst: 10 players at once, counters stay exactly consistent.
    players = [make_player() for _ in range(10)]
    results = _concurrent([(p["id"], None) for p in players])
    assert all(isinstance(r, dict) for r in results), results
    dealt += sum(r["damage"] for r in results)
    stored = _boss(db_session, boss.id)
    assert stored.current_hp == 1_000_000 - dealt == stored.total_hp - stored.total_damage
    assert stored.total_attacks == 12 == _attack_count(db_session, boss.id)
    assert stored.total_participants == 12
    logged = db_session.execute(
        select(func.sum(BossAttack.damage_dealt)).where(BossAttack.boss_id == boss.id)
    ).scalar_one()
    assert int(logged) == dealt


# ---------------------------------------------------------------------------
# Edge cases 2-4: final attacks, exact zero, HP already zero
# ---------------------------------------------------------------------------


def test_02_multiple_players_deliver_final_attacks(db_session: Session, make_player) -> None:
    boss = _make_boss(db_session, total_hp=25, participation_reward=0, rank_1_reward=0,
                      rank_2_reward=0, rank_3_reward=0, rank_4_to_10_reward=0)
    players = [make_player() for _ in range(6)]
    results = _concurrent([(p["id"], None) for p in players])
    accepted = [r for r in results if isinstance(r, dict)]
    rejected = [r for r in results if isinstance(r, BossError)]
    assert len(accepted) == 3, results
    assert sorted(r["damage"] for r in accepted) == [5, 10, 10]  # last hit clamped to remaining HP
    assert sum(1 for r in accepted if r["killing_blow"]) == 1
    assert len(rejected) == 3 and all(r.code == "boss_defeated" and r.status_code == 409 for r in rejected)
    stored = _boss(db_session, boss.id)
    assert stored.current_hp == 0 and stored.status == "defeated"
    assert stored.total_damage == 25 and stored.total_attacks == 3
    killing = db_session.execute(
        select(func.count(BossAttack.id)).where(BossAttack.boss_id == boss.id, BossAttack.is_killing_blow)
    ).scalar_one()
    assert killing == 1


def test_03_hp_reaches_exactly_zero_defeats_and_pays_rewards(
    client: TestClient, db_session: Session, make_player
) -> None:
    boss = _make_boss(db_session, total_hp=30)
    top, second = make_player(), make_player()
    assert _attack(client, top["headers"]).status_code == 200
    assert _attack(client, top["headers"]).status_code == 200
    final = _attack(client, second["headers"])
    assert final.status_code == 200, final.text
    body = final.json()
    assert body["attack"]["is_killing_blow"] is True and body["attack"]["boss_hp_after"] == 0
    assert body["boss"]["status"] == "defeated" and body["boss"]["current_hp"] == 0
    assert body["reward_distribution"]["credited"] == 4 and body["reward_distribution"]["failed"] == 0

    stored = _boss(db_session, boss.id)
    assert stored.status == "defeated" and stored.defeated_at is not None
    assert stored.rewards_distributed_at is not None
    # Rank 1 (20 dmg): 500 participation + 10,000; rank 2 (10 dmg): 500 + 5,000.
    assert _balance(db_session, top["id"]) == 10_500
    assert _balance(db_session, second["id"]) == 5_500
    txs = db_session.execute(
        select(Transaction).where(Transaction.idempotency_key.like(f"boss:{boss.id}:reward:%"))
    ).scalars().all()
    assert sorted(t.idempotency_key for t in txs) == sorted([
        f"boss:{boss.id}:reward:participation:{top['id']}",
        f"boss:{boss.id}:reward:leaderboard_rank:{top['id']}",
        f"boss:{boss.id}:reward:participation:{second['id']}",
        f"boss:{boss.id}:reward:leaderboard_rank:{second['id']}",
    ])
    assert all(t.tx_type == "boss_reward" and t.status == "completed" for t in txs)
    events = {e.event_type for e in db_session.execute(
        select(BossEventHistory).where(BossEventHistory.boss_id == boss.id)).scalars()}
    assert {"defeated", "rewards_distributed"} <= events
    view = client.get(CURRENT, headers=top["headers"]).json()
    assert {r["status"] for r in view["my_rewards"]} == {"credited"}
    assert sum(r["amount"] for r in view["my_rewards"]) == 10_500


def test_04_attack_when_hp_already_zero_is_rejected(client: TestClient, db_session: Session, make_player) -> None:
    boss = _make_boss(db_session, total_hp=10, participation_reward=0, rank_1_reward=0)
    killer, late = make_player(), make_player()
    assert _attack(client, killer["headers"]).json()["boss"]["status"] == "defeated"
    attacks_before = _attack_count(db_session, boss.id)
    for _ in range(2):
        response = client.post(f"/api/v1/boss/{boss.id}/attack", headers=late["headers"],
                               json={"idempotency_key": _key()})
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "boss_defeated"
    assert _attack(client, late["headers"]).json()["detail"]["code"] == "boss_not_active"
    stored = _boss(db_session, boss.id)
    assert stored.current_hp == 0 and stored.total_damage == 10
    assert _attack_count(db_session, boss.id) == attacks_before
    assert _participant(db_session, boss.id, late["id"]) is None


# ---------------------------------------------------------------------------
# Edge case 5: battle timer expires during an attack
# ---------------------------------------------------------------------------


def test_05_timer_expiry_rejects_attack_and_pays_no_rewards(
    client: TestClient, db_session: Session, make_player
) -> None:
    boss = _make_boss(db_session)
    player = make_player()
    assert _attack(client, player["headers"]).status_code == 200
    # The timer runs out (server time) while the player is still attacking.
    db_session.expire_all()
    stored = db_session.get(Boss, boss.id)
    stored.start_time = _now() - timedelta(hours=2)
    stored.end_time = _now() - timedelta(milliseconds=1)
    db_session.commit()

    response = client.post(f"/api/v1/boss/{boss.id}/attack", headers=player["headers"],
                           json={"idempotency_key": _key()})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "boss_expired"
    stored = _boss(db_session, boss.id)
    assert stored.status == "expired" and stored.expired_at is not None
    assert stored.current_hp == 1_000_000 - 10 and stored.total_attacks == 1
    assert db_session.execute(
        select(func.count(BossRewardDistribution.id)).where(BossRewardDistribution.boss_id == boss.id)
    ).scalar_one() == 0
    assert _balance(db_session, player["id"]) == 0
    # Defeat rewards cannot be forced for an expired Boss.
    claim = client.post(f"/api/v1/boss/{boss.id}/rewards/claim", headers=player["headers"])
    assert claim.status_code == 409 and claim.json()["detail"]["code"] == "boss_not_defeated"
    assert "expired" in {e.event_type for e in db_session.execute(
        select(BossEventHistory).where(BossEventHistory.boss_id == boss.id)).scalars()}

    # Reads also auto-expire a Boss using server time.
    boss2 = _make_boss(db_session)
    db_session.execute(text("UPDATE bosses SET start_time = NOW() - interval '2 hour', end_time = NOW() - interval '1 second' WHERE id = :i"), {"i": boss2.id})
    db_session.commit()
    view = client.get(CURRENT, headers=player["headers"]).json()
    assert _boss(db_session, boss2.id).status == "expired"
    assert view["boss"] is None or view["boss"]["status"] != "active"


# ---------------------------------------------------------------------------
# Edge case 6: zero energy
# ---------------------------------------------------------------------------


def test_06_zero_energy_is_rejected_and_never_negative(client: TestClient, db_session: Session, make_player) -> None:
    boss = _make_boss(db_session, max_attack_energy=3, energy_regen_seconds=60)
    player = make_player()
    for expected in (2, 1, 0):
        body = _attack(client, player["headers"]).json()
        assert body["player"]["current_energy"] == expected
    response = _attack(client, player["headers"])
    assert response.status_code == 429
    detail = response.json()["detail"]
    assert detail["code"] == "attack_energy_depleted"
    assert detail["current_energy"] == 0
    assert 0 < detail["seconds_to_next_energy"] <= 60
    assert int(response.headers["Retry-After"]) >= 1
    participant = _participant(db_session, boss.id, player["id"])
    assert participant.current_energy == 0 and participant.attack_count == 3
    assert _boss(db_session, boss.id).total_attacks == 3
    view = client.get(CURRENT, headers=player["headers"]).json()
    assert view["player"]["can_attack"] is False and view["player"]["current_energy"] == 0
    # The database itself refuses negative energy.
    with pytest.raises(IntegrityError):
        db_session.execute(text("UPDATE boss_participants SET current_energy = -1 WHERE id = :i"), {"i": participant.id})
        db_session.flush()
    db_session.rollback()


# ---------------------------------------------------------------------------
# Edge case 7: duplicate requests / replay
# ---------------------------------------------------------------------------


def test_07_duplicate_requests_do_not_double_damage_or_energy(
    client: TestClient, db_session: Session, make_player
) -> None:
    boss = _make_boss(db_session)
    player = make_player()
    key = _key()
    first = _attack(client, player["headers"], key).json()
    second = _attack(client, player["headers"], key).json()
    assert second["attack"]["idempotent"] is True and first["attack"]["idempotent"] is False
    assert second["attack"]["id"] == first["attack"]["id"]
    assert second["attack"]["damage_dealt"] == first["attack"]["damage_dealt"]
    assert second["player"]["current_energy"] == 99
    stored = _boss(db_session, boss.id)
    assert stored.total_attacks == 1 and stored.current_hp == 1_000_000 - 10

    # The same key fired concurrently: exactly one attack row.
    key = _key()
    results = _concurrent([(player["id"], key)] * 8)
    assert all(isinstance(r, dict) for r in results), results
    assert len({r["attack_id"] for r in results}) == 1
    assert sum(1 for r in results if not r["idempotent"]) == 1
    assert _boss(db_session, boss.id).total_attacks == 2
    assert _participant(db_session, boss.id, player["id"]).current_energy == 98
    # Invalid keys are rejected before touching the battle.
    assert _attack(client, player["headers"], "bad key!").status_code == 422
    assert client.post(ATTACK, headers=player["headers"], json={}).status_code == 422


# ---------------------------------------------------------------------------
# Edge case 8: device time manipulation & forged client fields
# ---------------------------------------------------------------------------


def test_08_device_time_and_forged_fields_are_ignored(client: TestClient, db_session: Session, make_player) -> None:
    boss = _make_boss(db_session, attack_cooldown_seconds=2, attack_damage_min=10, attack_damage_max=25)
    player, victim = make_player(), make_player()
    future = (_now() + timedelta(days=3)).isoformat()
    past = (_now() - timedelta(days=3)).isoformat()
    forged = {
        "damage": 999_999,
        "damage_dealt": 999_999,
        "energy": 100_000,
        "current_energy": 100_000,
        "user_id": victim["id"],
        "client_time": future,
        "timestamp": future,
        "reward": 10_000_000,
    }
    first = _attack(client, player["headers"], **forged)
    assert first.status_code == 200
    damage = first.json()["attack"]["damage_dealt"]
    assert 10 <= damage <= 25
    assert first.json()["player"]["current_energy"] == 99
    # Cooldown is enforced from the server clock even with a "past" device time.
    second = _attack(client, player["headers"], client_time=past, last_attack_at=past)
    assert second.status_code == 429
    detail = second.json()["detail"]
    assert detail["code"] == "attack_cooldown" and 0 < detail["retry_after_ms"] <= 2000
    assert _participant(db_session, victim["id"], boss.id) is None
    assert _participant(db_session, boss.id, victim["id"]) is None
    assert _participant(db_session, boss.id, player["id"]).attack_count == 1
    assert _boss(db_session, boss.id).total_damage == damage
    assert _balance(db_session, player["id"]) == 0
    db_session.expire_all()
    fraud = db_session.execute(select(FraudScore).where(FraudScore.user_id == player["id"])).scalar_one()
    assert fraud.signals.get("boss_attack_cooldown_violation_count") == 1
    db_session.expire_all()
    assert db_session.get(User, player["id"]).status == "active"  # never auto-banned

    # After the real server-side cooldown passes the next attack is accepted.
    participant = _participant(db_session, boss.id, player["id"])
    participant.last_attack_at = _now() - timedelta(seconds=2, milliseconds=50)
    db_session.commit()
    assert _attack(client, player["headers"]).status_code == 200


# ---------------------------------------------------------------------------
# Edge case 9: close and reopen Telegram (offline regeneration)
# ---------------------------------------------------------------------------


def test_09_energy_regenerates_while_app_closed_and_progress_persists(
    client: TestClient, db_session: Session, make_player
) -> None:
    boss = _make_boss(db_session, energy_regen_seconds=60, max_attack_energy=100)
    player = make_player()
    damage = _attack(client, player["headers"]).json()["attack"]["damage_dealt"]
    participant = _participant(db_session, boss.id, player["id"])
    participant.current_energy = 10
    participant.last_energy_update = _now() - timedelta(seconds=330)  # 5.5 regen periods
    db_session.commit()

    # "Reopen": a fresh request sees 5 regenerated energy with the 30s remainder kept.
    view = client.get(CURRENT, headers=player["headers"]).json()
    assert view["player"]["current_energy"] == 15
    assert 25 <= view["player"]["seconds_to_next_energy"] <= 31
    assert view["player"]["total_damage"] == damage and view["player"]["attack_count"] == 1
    assert view["player"]["rank"] == 1

    after = _attack(client, player["headers"]).json()
    assert after["player"]["current_energy"] == 14
    # Closed for 10 hours: capped at max, never above.
    participant = _participant(db_session, boss.id, player["id"])
    participant.current_energy = 3
    participant.last_energy_update = _now() - timedelta(hours=10)
    db_session.commit()
    assert client.get(CURRENT, headers=player["headers"]).json()["player"]["current_energy"] == 100


# ---------------------------------------------------------------------------
# Edge case 10: database failure during an attack
# ---------------------------------------------------------------------------


def test_10_database_failure_mid_attack_rolls_back_atomically(
    client: TestClient, db_session: Session, make_player
) -> None:
    boss = _make_boss(db_session)
    player = make_player()
    assert _attack(client, player["headers"]).status_code == 200
    before = _boss(db_session, boss.id)
    hp, total_damage, attacks = before.current_hp, before.total_damage, before.total_attacks
    energy_before = _participant(db_session, boss.id, player["id"]).current_energy

    def fail(*_args):
        raise OperationalError("INSERT INTO boss_attacks", {}, Exception("server closed the connection unexpectedly"))

    boss_service._attack_fault_hook = fail
    response = _attack(client, player["headers"])
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "database_unavailable"
    boss_service._attack_fault_hook = None

    after = _boss(db_session, boss.id)
    assert (after.current_hp, after.total_damage, after.total_attacks) == (hp, total_damage, attacks)
    participant = _participant(db_session, boss.id, player["id"])
    assert participant.current_energy == energy_before and participant.attack_count == 1
    assert _attack_count(db_session, boss.id) == 1
    # The service recovers on the next request.
    assert _attack(client, player["headers"]).status_code == 200
    assert _boss(db_session, boss.id).total_attacks == 2


# ---------------------------------------------------------------------------
# Edge case 11: reward distribution interrupted
# ---------------------------------------------------------------------------


def test_11_interrupted_reward_distribution_retries_without_double_pay(
    client: TestClient, db_session: Session, make_player
) -> None:
    boss = _make_boss(db_session, total_hp=40)
    a, b, c = make_player(), make_player(), make_player()
    assert _attack(client, a["headers"]).status_code == 200
    assert _attack(client, a["headers"]).status_code == 200
    assert _attack(client, b["headers"]).status_code == 200

    def flaky(row):
        if row.user_id == b["id"]:
            raise RuntimeError("ledger write interrupted")

    boss_service._reward_fault_hook = flaky
    final = _attack(client, c["headers"])  # killing blow
    assert final.status_code == 200, final.text
    dist = final.json()["reward_distribution"]
    assert dist["failed"] == 2 and dist["credited"] == 4
    boss_service._reward_fault_hook = None

    stored = _boss(db_session, boss.id)
    assert stored.status == "defeated" and stored.rewards_distributed_at is None
    assert _balance(db_session, a["id"]) == 10_500  # rank 1
    assert _balance(db_session, b["id"]) == 0
    assert _balance(db_session, c["id"]) == 3_000  # rank 3 (tie on damage, later first attack)

    # Simulate a crash AFTER the ledger write but BEFORE the row was marked:
    # the ledger already has b's participation credit; retry must link it, not pay again.
    b_part_key = boss_service.reward_idempotency_key(boss.id, "participation", b["id"])
    from backend.db.ledger import credit_user_points
    credit_user_points(db_session, user_id=b["id"], amount=500, tx_type="boss_reward",
                       description="crash-simulated credit", idempotency_key=b_part_key)
    db_session.commit()

    headers, admin_id = _admin_headers(client, db_session)
    retry = client.post(f"{ADMIN_BOSSES}/{boss.id}/rewards/retry", headers=headers)
    assert retry.status_code == 200, retry.text
    assert retry.json()["failed"] == 0 and retry.json()["pending"] == 0 and retry.json()["credited"] == 6
    assert _balance(db_session, b["id"]) == 5_500  # 500 (linked, not re-paid) + 5,000 rank 2
    again = client.post(f"{ADMIN_BOSSES}/{boss.id}/rewards/retry", headers=headers).json()
    assert again["credited_now"] == 0
    for user, expected in ((a, 10_500), (b, 5_500), (c, 3_000)):
        assert _balance(db_session, user["id"]) == expected
        count = db_session.execute(
            select(func.count(Transaction.id)).where(
                Transaction.user_id == user["id"], Transaction.tx_type == "boss_reward")
        ).scalar_one()
        assert count == 2
    assert _boss(db_session, boss.id).rewards_distributed_at is not None
    rewards = client.get(f"{ADMIN_BOSSES}/{boss.id}/rewards", headers=headers).json()
    assert rewards["summary"]["credited"] == 6
    assert all(item["transaction_id"] for item in rewards["items"])
    assert db_session.execute(select(AdminAuditLog).where(
        AdminAuditLog.admin_user_id == admin_id, AdminAuditLog.action == "boss.rewards_retry")).first()


# ---------------------------------------------------------------------------
# Edge case 12: admin edits settings during an active battle
# ---------------------------------------------------------------------------


def test_12_admin_edits_active_battle_safely_with_audit_log(
    client: TestClient, db_session: Session, make_player
) -> None:
    headers, admin_id = _admin_headers(client, db_session)
    created = client.post(ADMIN_BOSSES, headers=headers, json={
        "name": "Shadow Hydra", "total_hp": 1000, "start_now": True, "duration_hours": 24,
        "attack_damage_min": 10, "attack_damage_max": 10, "attack_cooldown_seconds": 0,
        "image_url": "/assets/bosses/shadow-hydra.svg",
    })
    assert created.status_code == 201, created.text
    boss_id = created.json()["id"]
    player = make_player()
    for _ in range(3):
        assert _attack(client, player["headers"]).status_code == 200
    assert _participant(db_session, boss_id, player["id"]).current_energy == 97

    patched = client.patch(f"{ADMIN_BOSSES}/{boss_id}", headers=headers, json={
        "max_attack_energy": 50, "attack_damage_min": 20, "attack_damage_max": 30,
        "attack_cooldown_seconds": 1, "participation_reward": 750, "total_hp": 5000,
        "name": "Shadow Hydra Prime",
    })
    assert patched.status_code == 200, patched.text
    data = patched.json()
    assert data["max_attack_energy"] == 50 and data["attack_damage_min"] == 20
    assert data["total_hp"] == 5000 and data["current_hp"] == 5000 - 30  # damage already dealt kept
    assert data["participation_reward"] == 750 and data["status"] == "active"
    participant = _participant(db_session, boss_id, player["id"])
    assert participant.current_energy == 50  # clamped safely
    participant.last_attack_at = _now() - timedelta(seconds=2)  # let the new 1s cooldown pass
    db_session.commit()
    body = _attack(client, player["headers"]).json()
    assert 20 <= body["attack"]["damage_dealt"] <= 30 and body["player"]["current_energy"] == 49

    for bad in (
        {"attack_damage_min": 50, "attack_damage_max": 40},
        {"energy_per_attack": 60},
        {"total_hp": 10},
        {"max_attack_energy": 0},
        {"attack_cooldown_seconds": -1},
        {"end_time": (_now() - timedelta(minutes=1)).isoformat()},
        {"image_url": "javascript:alert(1)"},
        {"start_time": _now().isoformat()},
        {"current_hp": 1},
    ):
        response = client.patch(f"{ADMIN_BOSSES}/{boss_id}", headers=headers, json=bad)
        assert response.status_code in {409, 422}, (bad, response.text)
    stored = _boss(db_session, boss_id)
    assert stored.attack_damage_min == 20 and stored.max_attack_energy == 50 and stored.current_hp > 0

    logs = db_session.execute(select(AdminAuditLog).where(
        AdminAuditLog.admin_user_id == admin_id, AdminAuditLog.target_type == "boss")).scalars().all()
    actions = [log.action for log in logs]
    assert "boss.create" in actions and "boss.update" in actions
    update_log = next(log for log in logs if log.action == "boss.update")
    assert update_log.details["changes"]["max_attack_energy"] == {"from": 100, "to": 50}
    assert client.patch(f"{ADMIN_BOSSES}/{boss_id}", json={"name": "x"}).status_code == 401

    # Admin views
    assert client.get(f"{ADMIN_BOSSES}/{boss_id}/participants", headers=headers).json()["items"][0]["user_id"] == player["id"]
    assert len(client.get(f"{ADMIN_BOSSES}/{boss_id}/attacks", headers=headers).json()["items"]) == 4
    detail = client.get(f"{ADMIN_BOSSES}/{boss_id}", headers=headers).json()
    assert {"created", "started", "edited"} <= {e["event_type"] for e in detail["events"]}
    listing = client.get(ADMIN_BOSSES, headers=headers).json()
    assert listing["active_boss_id"] == boss_id and len(listing["presets"]) >= 4

    stop = client.post(f"{ADMIN_BOSSES}/{boss_id}/stop", headers=headers)
    assert stop.status_code == 200 and stop.json()["status"] == "stopped"
    assert _attack(client, player["headers"]).json()["detail"]["code"] == "boss_not_active"
    assert client.patch(f"{ADMIN_BOSSES}/{boss_id}", headers=headers, json={"total_hp": 9000}).status_code == 409
    assert db_session.execute(select(func.count(BossRewardDistribution.id)).where(
        BossRewardDistribution.boss_id == boss_id)).scalar_one() == 0


# ---------------------------------------------------------------------------
# Edge case 13: claiming the same reward twice
# ---------------------------------------------------------------------------


def test_13_claiming_same_reward_twice_pays_once(client: TestClient, db_session: Session, make_player) -> None:
    boss = _make_boss(db_session, total_hp=10)
    player = make_player()
    active_claim = client.post(f"/api/v1/boss/{boss.id}/rewards/claim", headers=player["headers"])
    assert active_claim.status_code == 409
    assert _attack(client, player["headers"]).json()["boss"]["status"] == "defeated"
    assert _balance(db_session, player["id"]) == 10_500
    for _ in range(3):
        claim = client.post(f"/api/v1/boss/{boss.id}/rewards/claim", headers=player["headers"])
        assert claim.status_code == 200
        assert claim.json()["credited_now"] == 0 and claim.json()["total_credited"] == 10_500
    # Direct service retries are also no-ops.
    session = get_sessionmaker()()
    try:
        assert boss_service.distribute_rewards(session, boss.id)["credited_now"] == 0
        session.commit()
    finally:
        session.close()
    assert _balance(db_session, player["id"]) == 10_500
    assert db_session.execute(select(func.count(Transaction.id)).where(
        Transaction.user_id == player["id"], Transaction.tx_type == "boss_reward")).scalar_one() == 2
    # The database itself refuses a second distribution row for the same reward.
    with pytest.raises(IntegrityError):
        db_session.add(BossRewardDistribution(boss_id=boss.id, user_id=player["id"],
                                              reward_type="participation", amount=500))
        db_session.flush()
    db_session.rollback()


# ---------------------------------------------------------------------------
# Edge case 14: players without a Telegram username
# ---------------------------------------------------------------------------


def test_14_players_without_username_display_safely(client: TestClient, db_session: Session, make_player) -> None:
    boss = _make_boss(db_session)
    nameless = make_player(username=None, first_name=None)
    first_only = make_player(username=None, first_name="Ayesha")
    named = make_player()
    for p in (nameless, first_only, named):
        assert _attack(client, p["headers"]).status_code == 200
    board = client.get(f"/api/v1/boss/{boss.id}/leaderboard", headers=nameless["headers"]).json()
    labels = {e["user_id"]: e["display_name"] for e in board["entries"]}
    assert labels[nameless["id"]] == f"Player #{nameless['id']}"
    assert labels[first_only["id"]] == "Ayesha"
    assert labels[named["id"]] == f"@{named['user'].username}"
    for label in labels.values():
        assert label and all(bad not in label for bad in ("None", "null", "undefined", "@undefined"))
    assert board["me"]["display_name"] == f"Player #{nameless['id']}"
    assert board["total_participants"] == 3 and len(board["entries"]) == 3


# ---------------------------------------------------------------------------
# Edge case 15: a new Boss while another is active
# ---------------------------------------------------------------------------


def test_15_only_one_active_boss_at_a_time(client: TestClient, db_session: Session) -> None:
    headers, _ = _admin_headers(client, db_session)
    first = client.post(ADMIN_BOSSES, headers=headers, json={"name": "Void Titan", "total_hp": 100000, "start_now": True})
    assert first.status_code == 201 and first.json()["status"] == "active"
    second_active = client.post(ADMIN_BOSSES, headers=headers, json={"name": "Clone", "total_hp": 5000, "start_now": True})
    assert second_active.status_code == 409
    assert second_active.json()["detail"]["code"] == "boss_already_active"
    upcoming = client.post(ADMIN_BOSSES, headers=headers, json={
        "name": "Cyber Golem", "total_hp": 50000,
        "start_time": (_now() + timedelta(hours=1)).isoformat(), "duration_hours": 12,
    })
    assert upcoming.status_code == 201 and upcoming.json()["status"] == "upcoming"
    start = client.post(f"{ADMIN_BOSSES}/{upcoming.json()['id']}/start", headers=headers)
    assert start.status_code == 409 and start.json()["detail"]["code"] == "boss_already_active"

    # A scheduled Boss whose start time arrives waits while another is active.
    due = client.post(ADMIN_BOSSES, headers=headers, json={
        "name": "Due Golem", "total_hp": 50000, "start_time": (_now() - timedelta(minutes=1)).isoformat(),
    })
    assert due.status_code == 201 and due.json()["status"] == "upcoming"

    # Database-level guarantee (partial unique index), independent of the service.
    with pytest.raises(IntegrityError):
        now = _now()
        db_session.add(Boss(name="Rogue", total_hp=1, current_hp=1, status="active",
                            start_time=now, end_time=now + timedelta(hours=1)))
        db_session.flush()
    db_session.rollback()
    assert db_session.execute(select(func.count(Boss.id)).where(Boss.status == "active")).scalar_one() == 1

    assert client.post(f"{ADMIN_BOSSES}/{first.json()['id']}/stop", headers=headers).status_code == 200
    # With the slot free, the overdue scheduled Boss activates automatically (server time).
    listing = client.get(ADMIN_BOSSES, headers=headers).json()
    assert listing["active_boss_id"] == due.json()["id"]
    assert client.post(f"{ADMIN_BOSSES}/{due.json()['id']}/stop", headers=headers).status_code == 200
    started = client.post(f"{ADMIN_BOSSES}/{upcoming.json()['id']}/start", headers=headers)
    assert started.status_code == 200 and started.json()["status"] == "active"
    assert client.post(f"{ADMIN_BOSSES}/{first.json()['id']}/start", headers=headers).status_code == 409


# ---------------------------------------------------------------------------
# Leaderboard, history, images, validation
# ---------------------------------------------------------------------------


def test_leaderboard_ranking_is_deterministic(client: TestClient, db_session: Session, make_player) -> None:
    boss = _make_boss(db_session)
    players = [make_player() for _ in range(12)]
    for index, p in enumerate(players):
        for _ in range(1 + index % 4):
            assert _attack(client, p["headers"]).status_code == 200
    view = client.get(CURRENT, headers=players[0]["headers"]).json()
    board = view["leaderboard"]
    assert len(board) == 10 and [e["rank"] for e in board] == list(range(1, 11))
    damages = [e["total_damage"] for e in board]
    assert damages == sorted(damages, reverse=True)
    # Ties are broken by who attacked first.
    assert board[0]["user_id"] == players[3]["id"] and board[0]["attack_count"] == 4
    assert view["player"]["rank"] in (10, 11, 12)  # 1-attack players, first attacker ranks highest of them
    assert view["player"]["rank"] == 10
    assert view["boss"]["total_participants"] == 12
    assert view["boss"]["total_damage"] == sum((1 + i % 4) * 10 for i in range(12))


def test_admin_image_upload_and_presets(client: TestClient, db_session: Session) -> None:
    boss = _make_boss(db_session)
    headers, admin_id = _admin_headers(client, db_session)
    preset = client.post(f"{ADMIN_BOSSES}/{boss.id}/image", headers=headers, json={"preset": "void-titan"})
    assert preset.status_code == 200 and preset.json()["image_url"] == "/assets/bosses/void-titan.svg"
    upload = client.post(f"{ADMIN_BOSSES}/{boss.id}/image", headers=headers,
                         json={"data_base64": base64.b64encode(PNG_1PX).decode(), "filename": "boss.png"})
    assert upload.status_code == 200, upload.text
    url = upload.json()["image_url"]
    served = client.get(url)
    assert served.status_code == 200 and served.headers["content-type"] == "image/png"
    assert served.content == PNG_1PX
    svg = base64.b64encode(b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>").decode()
    assert client.post(f"{ADMIN_BOSSES}/{boss.id}/image", headers=headers, json={"data_base64": svg}).status_code == 415
    big = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 1_000_001).decode()
    assert client.post(f"{ADMIN_BOSSES}/{boss.id}/image", headers=headers, json={"data_base64": big}).status_code == 413
    assert client.post(f"{ADMIN_BOSSES}/{boss.id}/image", headers=headers, json={"preset": "nope"}).status_code == 422
    assert client.post(f"{ADMIN_BOSSES}/{boss.id}/image", json={"preset": "void-titan"}).status_code == 401
    assert _boss(db_session, boss.id).image_url == url
    assert client.get("/assets/kryvex-boss.svg").status_code == 200
    for item in client.get(f"{ADMIN_BOSSES}/presets", headers=headers).json()["items"]:
        assert client.get(item["url"]).status_code == 200, item


def test_admin_create_validation(client: TestClient, db_session: Session) -> None:
    headers, _ = _admin_headers(client, db_session)
    for bad in (
        {"name": "", "total_hp": 100},
        {"name": "x", "total_hp": 0},
        {"name": "x", "total_hp": -5},
        {"name": "x", "total_hp": 100, "attack_damage_min": 30, "attack_damage_max": 10},
        {"name": "x", "total_hp": 100, "energy_per_attack": 200, "max_attack_energy": 100},
        {"name": "x", "total_hp": 100, "end_time": (_now() - timedelta(hours=1)).isoformat()},
        {"name": "x", "total_hp": 100, "image_url": "https://evil.example/x.png"},
        {"name": "x", "total_hp": 100, "participation_reward": -1},
        {"name": "x", "total_hp": 100, "current_hp": 5},
    ):
        response = client.post(ADMIN_BOSSES, headers=headers, json=bad)
        assert response.status_code == 422, (bad, response.text)


def test_history_and_stopped_boss_pays_nothing(client: TestClient, db_session: Session, make_player) -> None:
    boss = _make_boss(db_session)
    player = make_player()
    assert _attack(client, player["headers"]).status_code == 200
    headers, _ = _admin_headers(client, db_session)
    assert client.post(f"{ADMIN_BOSSES}/{boss.id}/stop", headers=headers).status_code == 200
    retry = client.post(f"{ADMIN_BOSSES}/{boss.id}/rewards/retry", headers=headers)
    assert retry.status_code == 409
    history = client.get("/api/v1/boss/history", headers=player["headers"]).json()["items"]
    entry = next(item for item in history if item["id"] == boss.id)
    assert entry["status"] == "stopped" and entry["top_players"][0]["user_id"] == player["id"]
    assert entry["my_rewards"] == []
    assert _balance(db_session, player["id"]) == 0


def test_no_boss_scheduled_returns_clean_empty_state(client: TestClient, make_player) -> None:
    player = make_player()
    body = client.get(CURRENT, headers=player["headers"]).json()
    if body["boss"] is not None:  # an ended Boss from earlier tests may still be shown
        assert body["boss"]["status"] in ("defeated", "expired", "stopped")
        assert body["player"]["can_attack"] is False
    else:
        assert body["leaderboard"] == [] and body["message"]
    assert _attack(client, player["headers"]).json()["detail"]["code"] == "boss_not_active"


# ---------------------------------------------------------------------------
# Alembic 0004 -> 0005 -> 0004 -> 0005 keeps existing data
# ---------------------------------------------------------------------------


def _alembic(url: str, *args: str) -> None:
    env = {**os.environ, "DATABASE_URL": url}
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args], cwd=ROOT, env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_migration_0005_is_non_destructive_and_reversible() -> None:
    schema = f"mig_boss_{uuid.uuid4().hex[:8]}"
    base_url = get_database_url()
    sep = "&" if "?" in base_url else "?"
    url = f"{base_url}{sep}options=-csearch_path%3D{schema}"
    admin_engine = create_engine(base_url)
    with admin_engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        _alembic(url, "upgrade", "0004_energy_tap_system")
        engine = create_engine(url)
        with engine.begin() as conn:
            user_id = conn.execute(text(
                "INSERT INTO users (telegram_id, username, referral_code) "
                "VALUES (777000222, 'legacy_boss', 'KVLEGACYB001') RETURNING id")).scalar_one()
            conn.execute(text("INSERT INTO balances (user_id, current_points, total_earned, total_taps) "
                              "VALUES (:u, 9876, 9876, 50)"), {"u": user_id})
            conn.execute(text("INSERT INTO transactions (user_id, tx_type, amount, balance_after, description, idempotency_key) "
                              "VALUES (:u, 'tap', 9876, 9876, 'legacy', 'legacy:boss:1')"), {"u": user_id})
            conn.execute(text("INSERT INTO tasks (slug, title, description, category, reward_points) "
                              "VALUES ('legacy_task', 'Legacy', 'kept', 'custom', 100)"))

        def assert_legacy_intact() -> None:
            with engine.begin() as conn:
                assert conn.execute(text("SELECT current_points FROM balances WHERE user_id = :u"), {"u": user_id}).scalar_one() == 9876
                assert conn.execute(text("SELECT COUNT(*) FROM transactions")).scalar_one() == 1
                assert conn.execute(text("SELECT username FROM users WHERE id = :u"), {"u": user_id}).scalar_one() == "legacy_boss"
                assert conn.execute(text("SELECT COUNT(*) FROM tasks WHERE slug = 'legacy_task'")).scalar_one() == 1

        _alembic(url, "upgrade", "0005_boss_battle_system")
        assert_legacy_intact()
        with engine.begin() as conn:
            tables = {r[0] for r in conn.execute(text(
                "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"))}
            assert {"bosses", "boss_participants", "boss_attacks", "boss_reward_distributions",
                    "boss_event_history", "boss_images"} <= tables
            indexes = {r[0] for r in conn.execute(text(
                "SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()"))}
            assert {"uq_bosses_single_active", "uq_boss_attacks_single_killing_blow",
                    "ix_boss_participants_leaderboard"} <= indexes
            boss_id = conn.execute(text(
                "INSERT INTO bosses (name, total_hp, current_hp, status, start_time, end_time) "
                "VALUES ('M', 100, 100, 'active', NOW(), NOW() + interval '1 hour') RETURNING id")).scalar_one()
            assert conn.execute(text("SELECT attack_damage_min, max_attack_energy, energy_regen_seconds, "
                                     "attack_cooldown_seconds, participation_reward, rank_1_reward, image_url "
                                     "FROM bosses WHERE id = :b"), {"b": boss_id}).one() == (
                10, 100, 60, 2, 500, 10000, "/assets/kryvex-boss.svg")
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(text("INSERT INTO bosses (name, total_hp, current_hp, status, start_time, end_time) "
                                  "VALUES ('M2', 100, 100, 'active', NOW(), NOW() + interval '1 hour')"))
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(text("UPDATE bosses SET current_hp = -1"))

        _alembic(url, "downgrade", "0004_energy_tap_system")
        assert_legacy_intact()
        with engine.begin() as conn:
            assert conn.execute(text("SELECT to_regclass('bosses')")).scalar_one() is None
        _alembic(url, "upgrade", "head")
        assert_legacy_intact()
        engine.dispose()
    finally:
        with admin_engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin_engine.dispose()


def test_seed_first_boss_runs_only_when_no_boss_exists(db_session: Session, monkeypatch) -> None:
    from backend.db.seed import seed_first_boss

    # The test database already has Bosses, so the launch seed is a no-op.
    _make_boss(db_session, status="stopped", stopped_at=_now() - timedelta(days=1))
    before = db_session.execute(select(func.count(Boss.id))).scalar_one()
    assert seed_first_boss(db_session) is None
    monkeypatch.setenv("KRYVEX_SEED_FIRST_BOSS", "false")
    assert seed_first_boss(db_session) is None
    db_session.commit()
    assert db_session.execute(select(func.count(Boss.id))).scalar_one() == before
