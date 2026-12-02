"""TON in-app purchases: orders, on-chain verification (toncenter mocked), grants.

The database is real PostgreSQL. Only the toncenter HTTP call is replaced by
canned transactions shaped like real toncenter v3 responses.
"""

from __future__ import annotations

import base64
import subprocess
import sys
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.core.config import clear_settings_cache
from backend.db.models import DailyCheckin, EarningSession, TonOrder, User
from backend.db.seed import seed_defaults
from backend.db.session import get_sessionmaker
from backend.services import ton_shop
from backend.services.energy import effective_regen_seconds, is_pro_active
from tests.backend.conftest import auth_header

ROOT = Path(__file__).resolve().parents[2]
# Ahmed's public receiving address (user-friendly) and its raw form.
RECEIVER = "UQASR0UT6sFX07uaMB6emcPflVVC7W4WM53aMzaoSrGdBYoE"
RECEIVER_RAW = "0:12474513EAC157D3BB9A301E9E99C3DF955542ED6E16339DDA3336A84AB19D05"
RECEIVER_EQ = "EQASR0UT6sFX07uaMB6emcPflVVC7W4WM53aMzaoSrGdBdfB"
OTHER = "0:" + "ab" * 32

CONFIG = "/api/v1/ton/config"
ORDERS = "/api/v1/ton/orders"


def _tx(
    comment: str,
    value: int,
    *,
    destination: str = RECEIVER_RAW,
    tx_hash: str | None = None,
    aborted: bool = False,
    bounced: bool = False,
    source: str | None = "0:" + "cd" * 32,
    now: int | None = None,
    comment_in_body_only: bool = False,
) -> dict:
    content: dict = {"body": ton_shop.comment_payload_boc(comment)}
    if not comment_in_body_only:
        content["decoded"] = {"@type": "text_comment", "type": "text_comment", "comment": comment}
    return {
        "hash": tx_hash or base64.b64encode(uuid.uuid4().bytes + uuid.uuid4().bytes).decode(),
        "lt": "120019371000013",
        "now": now if now is not None else int(datetime.now(timezone.utc).timestamp()),
        "emulated": False,
        "description": {"type": "ord", "aborted": aborted, "compute_ph": {"success": not aborted}},
        "in_msg": {
            "source": source,
            "destination": destination,
            "value": str(value),
            "bounced": bounced,
            "message_content": content,
        },
    }


@pytest.fixture
def shop_on(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TON_RECEIVER_ADDRESS", RECEIVER)
    monkeypatch.setenv("TON_NETWORK", "mainnet")
    clear_settings_cache()
    ton_shop.reset_verify_throttle()
    yield
    clear_settings_cache()


@pytest.fixture
def chain(monkeypatch: pytest.MonkeyPatch):
    """Replace the toncenter lookup. ``chain.txs`` is what the 'blockchain' contains."""

    class Chain:
        txs: list[dict] = []
        calls = 0
        fail = False

    state = Chain()

    def fake_fetch(settings, receiver, *, start_utime, client=None):
        state.calls += 1
        if state.fail:
            raise ton_shop.ToncenterError("down")
        return list(state.txs)

    monkeypatch.setattr(ton_shop, "fetch_incoming_transactions", fake_fetch)
    return state


@pytest.fixture(autouse=True)
def _cleanup_orders(created_telegram_ids: list[int]):
    yield
    if not created_telegram_ids:
        return
    session = get_sessionmaker()()
    try:
        ids = select(User.id).where(User.telegram_id.in_(created_telegram_ids))
        session.execute(delete(TonOrder).where(TonOrder.user_id.in_(ids)))
        session.commit()
    finally:
        session.close()


def _seed(db: Session) -> None:
    seed_defaults(db)
    db.commit()


def _buy(client: TestClient, headers: dict, code: str) -> dict:
    res = client.post(ORDERS, json={"product_code": code}, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def _pay_and_verify(client: TestClient, chain, headers: dict, order: dict, **tx_kwargs) -> dict:
    chain.txs = [_tx(order["comment"], order["amount_nano"], **tx_kwargs)]
    ton_shop.reset_verify_throttle()
    res = client.post(f"{ORDERS}/{order['order_id']}/verify", headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def test_address_forms_all_match() -> None:
    assert ton_shop.addresses_equal(RECEIVER, RECEIVER_RAW)
    assert ton_shop.addresses_equal(RECEIVER, RECEIVER_RAW.lower())
    assert ton_shop.addresses_equal(RECEIVER, RECEIVER_EQ)
    assert not ton_shop.addresses_equal(RECEIVER, OTHER)
    assert ton_shop.parse_ton_address("not an address") is None
    # Corrupt checksum is rejected.
    assert ton_shop.parse_ton_address(RECEIVER[:-1] + "A") is None


def test_comment_payload_roundtrip() -> None:
    comment = ton_shop.new_comment()
    boc = ton_shop.comment_payload_boc(comment)
    assert ton_shop.decode_comment_from_body(boc) == comment
    assert comment.startswith("kvx-") and len(comment) == 24


def test_prices_are_small_constants() -> None:
    assert ton_shop.PRODUCTS["energy_refill"].price_ton == "0.1"
    assert ton_shop.PRODUCTS["double_earn"].price_ton == "0.3"
    assert ton_shop.PRODUCTS["streak_shield"].price_ton == "0.2"
    assert ton_shop.PRODUCTS["pro_monthly"].price_ton == "1"


def test_find_payment_rules() -> None:
    kw = dict(receiver=RECEIVER, min_amount_nano=100, comment="kvx-a", not_before_utime=0)
    assert ton_shop.find_payment([_tx("kvx-a", 100)], **kw) is not None
    assert ton_shop.find_payment([_tx("kvx-a", 500)], **kw) is not None  # overpay accepted
    assert ton_shop.find_payment([_tx("kvx-a", 99)], **kw) is None  # too little
    assert ton_shop.find_payment([_tx("kvx-b", 100)], **kw) is None  # other comment
    assert ton_shop.find_payment([_tx("kvx-a", 100, destination=OTHER)], **kw) is None
    assert ton_shop.find_payment([_tx("kvx-a", 100, aborted=True)], **kw) is None
    assert ton_shop.find_payment([_tx("kvx-a", 100, bounced=True)], **kw) is None
    assert ton_shop.find_payment([_tx("kvx-a", 100, source=None)], **kw) is None
    assert ton_shop.find_payment([_tx("kvx-a", 100, now=10)], **{**kw, "not_before_utime": 20}) is None
    # Receiver given in friendly or raw form, comment only present in the raw body.
    assert ton_shop.find_payment([_tx("kvx-a", 100, destination=RECEIVER)], **kw) is not None
    assert ton_shop.find_payment([_tx("kvx-a", 100, comment_in_body_only=True)], **kw) is not None
    assert ton_shop.find_payment([_tx("kvx-a", 100)], **{**kw, "receiver": RECEIVER_RAW}) is not None


# ---------------------------------------------------------------------------
# Config / disabled shop
# ---------------------------------------------------------------------------


def test_shop_disabled_without_receiver(
    client: TestClient, player: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TON_RECEIVER_ADDRESS", raising=False)
    monkeypatch.setenv("TON_RECEIVER_ADDRESS", "")
    clear_settings_cache()
    cfg = client.get(CONFIG)
    assert cfg.status_code == 200
    assert cfg.json()["enabled"] is False
    assert "receiver" not in str(cfg.json()).lower().replace("twa_return_url", "")
    res = client.post(ORDERS, json={"product_code": "energy_refill"}, headers=player["headers"])
    assert res.status_code == 503
    assert res.json()["detail"]["code"] == "shop_disabled"
    # Listing orders still works and nothing breaks.
    assert client.get(ORDERS, headers=player["headers"]).status_code == 200


def test_invalid_receiver_counts_as_disabled(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TON_RECEIVER_ADDRESS", "garbage")
    clear_settings_cache()
    assert client.get(CONFIG).json()["enabled"] is False


def test_config_enabled_lists_products(client: TestClient, shop_on) -> None:
    body = client.get(CONFIG).json()
    assert body["enabled"] is True
    assert body["network"] == "mainnet"
    assert {p["code"] for p in body["products"]} == {
        "energy_refill",
        "double_earn",
        "streak_shield",
        "pro_monthly",
    }
    assert RECEIVER not in str(body)  # the receiver is only given with an order


def test_manifest_served_with_cors(client: TestClient) -> None:
    res = client.get("/tonconnect-manifest.json")
    assert res.status_code == 200
    body = res.json()
    assert body["name"] == "KRYVEX"
    assert body["url"].startswith("http") and body["iconUrl"].endswith("/assets/tonconnect-icon.png")
    assert res.headers["access-control-allow-origin"] == "*"
    assert client.get("/assets/tonconnect-icon.png").status_code == 200


# ---------------------------------------------------------------------------
# Orders
# ---------------------------------------------------------------------------


def test_orders_require_auth(client: TestClient, shop_on) -> None:
    assert client.post(ORDERS, json={"product_code": "energy_refill"}).status_code == 401
    assert client.get(ORDERS).status_code == 401
    assert client.post(f"{ORDERS}/1/verify").status_code == 401


def test_create_order_fields_and_reuse(client: TestClient, player: dict, shop_on) -> None:
    first = _buy(client, player["headers"], "energy_refill")
    assert first["receiver_address"] == RECEIVER
    assert first["amount_nano"] == 100_000_000
    assert first["network"] == "-239"
    assert first["comment"].startswith("kvx-")
    assert ton_shop.decode_comment_from_body(first["payload"]) == first["comment"]
    assert first["valid_until"] > int(datetime.now(timezone.utc).timestamp())
    again = _buy(client, player["headers"], "energy_refill")
    assert again["order_id"] == first["order_id"]  # unpaid duplicate is reused
    other = _buy(client, player["headers"], "double_earn")
    assert other["order_id"] != first["order_id"] and other["comment"] != first["comment"]
    assert other["amount_nano"] == 300_000_000
    assert (
        client.post(ORDERS, json={"product_code": "nope"}, headers=player["headers"]).status_code
        == 404
    )


def test_testnet_network_id(client: TestClient, player: dict, shop_on, monkeypatch) -> None:
    monkeypatch.setenv("TON_NETWORK", "testnet")
    clear_settings_cache()
    assert _buy(client, player["headers"], "energy_refill")["network"] == "-3"


def test_cannot_verify_someone_elses_order(
    client: TestClient, player: dict, shop_on, chain, db_session, created_telegram_ids
) -> None:
    order = _buy(client, player["headers"], "energy_refill")
    from backend.core.security import create_access_token

    stranger = User(
        telegram_id=950_000_000 + uuid.uuid4().int % 10_000_000,
        referral_code="KVX" + uuid.uuid4().hex[:9].upper(),
    )
    db_session.add(stranger)
    db_session.commit()
    created_telegram_ids.append(stranger.telegram_id)
    headers = auth_header(create_access_token(stranger.id, stranger.telegram_id))
    assert client.post(f"{ORDERS}/{order['order_id']}/verify", headers=headers).status_code == 404


# ---------------------------------------------------------------------------
# Verification + grants
# ---------------------------------------------------------------------------


def test_unpaid_stays_pending_and_chain_down_is_safe(
    client: TestClient, player: dict, shop_on, chain
) -> None:
    order = _buy(client, player["headers"], "energy_refill")
    chain.txs = [_tx(order["comment"], order["amount_nano"] - 1)]  # underpaid
    res = client.post(f"{ORDERS}/{order['order_id']}/verify", headers=player["headers"]).json()
    assert res["status"] == "pending" and res["granted"] is False
    chain.fail = True
    ton_shop.reset_verify_throttle()
    res = client.post(f"{ORDERS}/{order['order_id']}/verify", headers=player["headers"]).json()
    assert res["status"] == "pending" and res["note"] == "chain_unavailable"


def test_verify_is_throttled(client: TestClient, player: dict, shop_on, chain) -> None:
    order = _buy(client, player["headers"], "energy_refill")
    url = f"{ORDERS}/{order['order_id']}/verify"
    client.post(url, headers=player["headers"])
    res = client.post(url, headers=player["headers"]).json()
    assert res["note"] == "throttled"
    assert chain.calls == 1


def test_energy_refill_granted_once(
    client: TestClient, player: dict, shop_on, chain, db_session: Session
) -> None:
    _seed(db_session)
    user = db_session.get(User, player["user"].id)
    user.current_energy = 3
    user.last_energy_update = datetime.now(timezone.utc)
    db_session.commit()

    order = _buy(client, player["headers"], "energy_refill")
    res = _pay_and_verify(client, chain, player["headers"], order)
    assert res["status"] == "paid" and res["granted"] is True
    again = _pay_and_verify(client, chain, player["headers"], order)
    assert again["status"] == "paid" and again["granted"] is False

    db_session.expire_all()
    row = db_session.get(TonOrder, order["order_id"])
    assert row.tx_hash and row.paid_amount_nano == 100_000_000 and row.consumed_at is not None
    status = client.get("/api/v1/taps/status", headers=player["headers"]).json()
    assert status["current_energy"] == status["max_energy"] == 1000


def test_same_transaction_cannot_fund_two_orders(
    client: TestClient, player: dict, shop_on, chain, db_session: Session
) -> None:
    _seed(db_session)
    first = _buy(client, player["headers"], "energy_refill")
    shared_hash = "SHAREDHASH" + uuid.uuid4().hex
    _pay_and_verify(client, chain, player["headers"], first, tx_hash=shared_hash)
    second = _buy(client, player["headers"], "double_earn")
    chain.txs = [_tx(second["comment"], second["amount_nano"], tx_hash=shared_hash)]
    ton_shop.reset_verify_throttle()
    res = client.post(f"{ORDERS}/{second['order_id']}/verify", headers=player["headers"])
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "payment_already_used"
    db_session.expire_all()
    assert db_session.get(TonOrder, second["order_id"]).status == "pending"


def test_concurrent_verifications_grant_once(
    client: TestClient, player: dict, shop_on, chain, db_session: Session
) -> None:
    _seed(db_session)
    order = _buy(client, player["headers"], "pro_monthly")
    chain.txs = [_tx(order["comment"], order["amount_nano"])]
    results: list[dict] = []

    def go() -> None:
        ton_shop.reset_verify_throttle()
        res = client.post(f"{ORDERS}/{order['order_id']}/verify", headers=player["headers"])
        results.append(res.json())

    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r["granted"] for r in results) == [False, False, False, True]
    db_session.expire_all()
    user = db_session.get(User, player["user"].id)
    # One 30-day extension only, not four.
    assert timedelta(days=29, hours=23) < user.pro_until - datetime.now(timezone.utc) <= timedelta(days=30)


def test_double_earn_applies_to_running_session(
    client: TestClient, player: dict, shop_on, chain, db_session: Session
) -> None:
    _seed(db_session)
    assert client.post("/api/v1/earning/start", headers=player["headers"]).json()["hourly_rate"] == 100
    order = _buy(client, player["headers"], "double_earn")
    res = _pay_and_verify(client, chain, player["headers"], order)
    assert res["boost_active"] is True
    status = client.get("/api/v1/earning/status", headers=player["headers"]).json()
    assert status["hourly_rate"] == 200 and status["max_session_points"] == 1600


def test_double_earn_queues_for_next_session_and_never_stacks(
    client: TestClient, player: dict, shop_on, chain, db_session: Session
) -> None:
    _seed(db_session)
    headers = player["headers"]
    one = _buy(client, headers, "double_earn")
    res = _pay_and_verify(client, chain, headers, one)
    assert res["double_earn_queued"] == 1
    started = client.post("/api/v1/earning/start", headers=headers).json()
    assert started["hourly_rate"] == 200  # used the queued boost

    # A second boost bought mid-session must not stack: it waits for the next session.
    two = _buy(client, headers, "double_earn")
    res = _pay_and_verify(client, chain, headers, two, tx_hash="h" + uuid.uuid4().hex)
    assert client.get("/api/v1/earning/status", headers=headers).json()["hourly_rate"] == 200
    assert res["double_earn_queued"] == 1

    session = db_session.execute(
        select(EarningSession).where(EarningSession.user_id == player["user"].id)
    ).scalar_one()
    session.started_at = datetime.now(timezone.utc) - timedelta(hours=1)
    db_session.commit()
    assert client.post("/api/v1/earning/collect", headers=headers).status_code == 200
    next_session = client.post("/api/v1/earning/start", headers=headers).json()
    assert next_session["hourly_rate"] == 200  # the queued boost
    third = client.post("/api/v1/earning/collect", headers=headers)  # too early: 400, no change
    assert third.status_code == 400


def test_pro_subscription_effects(
    client: TestClient, player: dict, shop_on, chain, db_session: Session
) -> None:
    _seed(db_session)
    headers = player["headers"]
    base_regen = client.get("/api/v1/taps/status", headers=headers).json()["energy_regen_seconds"]
    assert base_regen == 3
    assert client.get("/api/v1/profile", headers=headers).json()["is_pro"] is False

    # Running session is doubled when Pro is bought.
    client.post("/api/v1/earning/start", headers=headers)
    order = _buy(client, headers, "pro_monthly")
    assert order["amount_nano"] == 1_000_000_000
    res = _pay_and_verify(client, chain, headers, order)
    assert res["is_pro"] is True
    assert client.get("/api/v1/earning/status", headers=headers).json()["hourly_rate"] == 200

    profile = client.get("/api/v1/profile", headers=headers).json()
    assert profile["is_pro"] is True and profile["pro_until"]
    assert client.get("/api/v1/taps/status", headers=headers).json()["energy_regen_seconds"] == 1.5

    # Pro badge on the leaderboard (needs points to be listed).
    board = client.get("/api/v1/leaderboard?period=all_time", headers=headers).json()
    assert board["current_user_rank"]["is_pro"] is True

    # A new session starts doubled while Pro, and a queued boost is kept.
    session = db_session.execute(
        select(EarningSession).where(EarningSession.user_id == player["user"].id)
    ).scalar_one()
    session.started_at = datetime.now(timezone.utc) - timedelta(hours=1)
    db_session.commit()
    client.post("/api/v1/earning/collect", headers=headers)
    assert client.post("/api/v1/earning/start", headers=headers).json()["hourly_rate"] == 200

    # Renewal extends from the current expiry (no auto-charge, manual buy).
    db_session.expire_all()
    before = db_session.get(User, player["user"].id).pro_until
    again = _buy(client, headers, "pro_monthly")
    assert again["order_id"] != order["order_id"]
    _pay_and_verify(client, chain, headers, again, tx_hash="r" + uuid.uuid4().hex)
    db_session.expire_all()
    after = db_session.get(User, player["user"].id).pro_until
    assert after - before == timedelta(days=30)


def test_pro_expiry_restores_normal_rates(
    client: TestClient, player: dict, db_session: Session
) -> None:
    _seed(db_session)
    user = db_session.get(User, player["user"].id)
    user.pro_until = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()
    now = datetime.now(timezone.utc)
    assert is_pro_active(user, now) is False
    assert effective_regen_seconds(user, 3, now) == 3
    assert client.get("/api/v1/profile", headers=player["headers"]).json()["is_pro"] is False
    assert client.post("/api/v1/earning/start", headers=player["headers"]).json()["hourly_rate"] == 100


def test_pro_energy_regenerates_twice_as_fast(db_session: Session, player: dict) -> None:
    from backend.services.energy import energy_for_user

    user = db_session.get(User, player["user"].id)
    now = datetime.now(timezone.utc)
    user.current_energy = 0
    user.last_energy_update = now - timedelta(seconds=30)
    normal = energy_for_user(user, now=now, max_energy=1000, regen_seconds=3)
    user.pro_until = now + timedelta(days=1)
    pro = energy_for_user(user, now=now, max_energy=1000, regen_seconds=3)
    assert normal.current_energy == 10
    assert pro.current_energy == 20
    db_session.rollback()


def test_streak_shield_protects_up_to_three_missed_days(
    client: TestClient, player: dict, shop_on, chain, db_session: Session
) -> None:
    _seed(db_session)
    headers = player["headers"]
    uid = player["user"].id
    today = datetime.now(timezone.utc).date()

    def set_last_checkin(days_ago: int, streak_day: int) -> None:
        db_session.execute(delete(DailyCheckin).where(DailyCheckin.user_id == uid))
        db_session.add(
            DailyCheckin(
                user_id=uid,
                checkin_date=today - timedelta(days=days_ago),
                streak_day=streak_day,
                points_awarded=500,
                claimed_at=datetime.now(timezone.utc),
            )
        )
        db_session.commit()

    # Without a shield, a 2-day gap resets the streak.
    set_last_checkin(3, 4)
    assert client.get("/api/v1/checkin/status", headers=headers).json()["current_streak"] == 0
    claim = client.post("/api/v1/checkin", headers=headers).json()
    assert claim["current_streak"] == 1 and claim["streak_protected"] is False

    # Buy a shield; 3 missed days (last check-in 4 days ago) are covered.
    set_last_checkin(4, 4)
    order = _buy(client, headers, "streak_shield")
    assert order["amount_nano"] == 200_000_000
    res = _pay_and_verify(client, chain, headers, order)
    assert res["streak_shield_queued"] == 1
    status = client.get("/api/v1/checkin/status", headers=headers).json()
    assert status["streak_shield_ready"] == 1 and status["current_streak"] == 4
    claim = client.post("/api/v1/checkin", headers=headers).json()
    assert claim["streak_protected"] is True and claim["current_streak"] == 5
    assert client.get(ORDERS, headers=headers).json()["streak_shield_queued"] == 0

    # Shield is used up: the next big gap resets.
    set_last_checkin(2, 5)
    assert client.post("/api/v1/checkin", headers=headers).json()["current_streak"] == 1


def test_streak_shield_does_not_cover_four_missed_days(
    client: TestClient, player: dict, shop_on, chain, db_session: Session
) -> None:
    _seed(db_session)
    headers = player["headers"]
    today = datetime.now(timezone.utc).date()
    db_session.add(
        DailyCheckin(
            user_id=player["user"].id,
            checkin_date=today - timedelta(days=5),  # 4 missed days
            streak_day=6,
            points_awarded=500,
            claimed_at=datetime.now(timezone.utc),
        )
    )
    db_session.commit()
    order = _buy(client, headers, "streak_shield")
    _pay_and_verify(client, chain, headers, order)
    claim = client.post("/api/v1/checkin", headers=headers).json()
    assert claim["current_streak"] == 1 and claim["streak_protected"] is False
    # The shield was not wasted.
    assert client.get(ORDERS, headers=headers).json()["streak_shield_queued"] == 1


def test_leaderboard_pro_flag_for_other_players(
    client: TestClient, player: dict, db_session: Session
) -> None:
    _seed(db_session)
    from backend.db.ledger import credit_user_points

    user = db_session.get(User, player["user"].id)
    credit_user_points(
        db_session,
        user_id=user.id,
        amount=10,
        tx_type="test",
        description="t",
        idempotency_key=f"ton-test-{uuid.uuid4().hex}",
    )
    user.pro_until = datetime.now(timezone.utc) + timedelta(days=2)
    db_session.commit()
    board = client.get("/api/v1/leaderboard?period=all_time&limit=100", headers=player["headers"]).json()
    mine = [e for e in board["entries"] if e["user_id"] == user.id]
    assert mine and mine[0]["is_pro"] is True
    assert all(isinstance(e["is_pro"], bool) for e in board["entries"])


# ---------------------------------------------------------------------------
# Migration
# ---------------------------------------------------------------------------


def test_migration_0007_roundtrip() -> None:
    def alembic(*args: str) -> None:
        subprocess.run([sys.executable, "-m", "alembic", *args], cwd=ROOT, check=True, capture_output=True)

    alembic("downgrade", "0006_taps_user_created_index")
    try:
        alembic("upgrade", "head")
    finally:
        alembic("upgrade", "head")
