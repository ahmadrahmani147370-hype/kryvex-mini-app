"""Real PostgreSQL tests for the KRYVEX Phase 9 referral system."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.core.security import create_access_token
from backend.db.ledger import credit_user_points
from backend.db.models import Balance, FraudScore, Referral, Tap, Transaction, User
from backend.services.referrals import attribute_referral, evaluate_referral_qualification
from tests.backend.conftest import auth_header
from tests.backend.telegram_helpers import AUTH_URL, build_init_data, next_telegram_id, sample_user

REFERRALS_URL = "/api/v1/referrals"
EVALUATE_URL = "/api/v1/referrals/evaluate"


def _auth_new_user(
    client: TestClient,
    created_telegram_ids: list[int],
    *,
    start_param: str | None = None,
    username: str | None = None,
) -> dict:
    telegram_id = next_telegram_id()
    created_telegram_ids.append(telegram_id)
    extra = {"start_param": start_param} if start_param else None
    body: dict = {"init_data": build_init_data(sample_user(telegram_id, username=username or f"u{telegram_id}"), extra=extra)}
    if start_param and extra is None:
        body["start_param"] = start_param
    response = client.post(AUTH_URL, json=body)
    assert response.status_code == 200, response.text
    payload = response.json()
    return {
        "telegram_id": telegram_id,
        "token": payload["access_token"],
        "headers": auth_header(payload["access_token"]),
        "user": payload["user"],
        "body": payload,
    }


def test_deep_link_attribution_creates_pending_referral(
    client: TestClient,
    db_session: Session,
    player: dict,
    created_telegram_ids: list[int],
) -> None:
    referrer: User = player["user"]
    invited = _auth_new_user(
        client,
        created_telegram_ids,
        start_param=f"ref_{referrer.referral_code}",
        username="invited_one",
    )
    db_session.expire_all()
    referred = db_session.execute(
        select(User).where(User.telegram_id == invited["telegram_id"])
    ).scalar_one()
    assert referred.referred_by_user_id == referrer.id
    referral = db_session.execute(
        select(Referral).where(Referral.referred_user_id == referred.id)
    ).scalar_one()
    assert referral.referrer_user_id == referrer.id
    assert referral.status == "pending"

    listing = client.get(REFERRALS_URL, headers=player["headers"])
    assert listing.status_code == 200, listing.text
    body = listing.json()
    assert body["referral_code"] == referrer.referral_code
    assert body["referral_link"] is None
    assert "bot username" in body["referral_link_message"].lower()
    assert body["invited_count"] == 1
    assert body["qualified_count"] == 0
    assert body["criteria"]["min_active_days"] == 3
    assert body["criteria"]["min_taps"] == 100
    assert body["criteria"]["reward_points"] == 2000
    assert body["invites"][0]["status"] == "pending"
    assert body["invites"][0]["display_name"] == "@invited_one"


def test_self_referral_is_ignored(
    db_session: Session,
    player: dict,
) -> None:
    user: User = player["user"]
    result = attribute_referral(db_session, user, f"ref_{user.referral_code}")
    db_session.commit()
    assert result is None
    count = db_session.execute(
        select(func.count()).select_from(Referral).where(Referral.referred_user_id == user.id)
    ).scalar_one()
    assert count == 0
    db_session.refresh(user)
    assert user.referred_by_user_id is None


def test_unknown_or_existing_user_start_param_is_ignored(
    client: TestClient,
    db_session: Session,
    player: dict,
    created_telegram_ids: list[int],
) -> None:
    first = _auth_new_user(client, created_telegram_ids, start_param="ref_DOESNOTEXIST")
    db_session.expire_all()
    user = db_session.execute(select(User).where(User.telegram_id == first["telegram_id"])).scalar_one()
    assert user.referred_by_user_id is None

    # Repeating auth for an existing user must not attach a later referral.
    referrer: User = player["user"]
    again = client.post(
        AUTH_URL,
        json={
            "init_data": build_init_data(
                sample_user(first["telegram_id"], username="still_here"),
                extra={"start_param": f"ref_{referrer.referral_code}"},
            )
        },
    )
    assert again.status_code == 200, again.text
    db_session.expire_all()
    db_session.refresh(user)
    assert user.referred_by_user_id is None
    assert (
        db_session.execute(
            select(func.count()).select_from(Referral).where(Referral.referred_user_id == user.id)
        ).scalar_one()
        == 0
    )


def _add_taps_on_days(db: Session, user_id: int, day_counts: list[tuple[date, int]]) -> None:
    now = datetime.now(timezone.utc)
    total = 0
    for day, count in day_counts:
        db.add(
            Tap(
                user_id=user_id,
                tap_date=day,
                tap_count=count,
                points_awarded=count,
                client_batch_id=f"ref-test-{user_id}-{day.isoformat()}-{count}",
                created_at=now,
            )
        )
        total += count
    balance = db.get(Balance, user_id)
    assert balance is not None
    balance.total_taps = int(balance.total_taps) + total
    db.flush()


def test_incomplete_qualification_stays_pending(
    client: TestClient,
    db_session: Session,
    player: dict,
    created_telegram_ids: list[int],
) -> None:
    referrer: User = player["user"]
    invited = _auth_new_user(
        client, created_telegram_ids, start_param=referrer.referral_code, username="almost"
    )
    referred_id = invited["user"]["id"]
    today = date.today()
    # 3 active days but only 20 taps and no verified mission — stays pending.
    _add_taps_on_days(
        db_session,
        referred_id,
        [(today, 10), (today - timedelta(days=1), 5), (today - timedelta(days=2), 5)],
    )
    db_session.commit()

    result = evaluate_referral_qualification(db_session, referred_id)
    db_session.commit()
    assert result is not None
    assert result.status == "pending"
    assert result.active_days_count == 3
    db_session.expire_all()
    balance = db_session.get(Balance, referrer.id)
    assert balance is not None
    assert balance.current_points == 0


def test_full_qualification_rewards_2000_points_once(
    client: TestClient,
    db_session: Session,
    player: dict,
    created_telegram_ids: list[int],
) -> None:
    referrer: User = player["user"]
    invited = _auth_new_user(
        client, created_telegram_ids, start_param=f"ref_{referrer.referral_code}", username="qualified"
    )
    referred_id = invited["user"]["id"]
    today = date.today()
    _add_taps_on_days(
        db_session,
        referred_id,
        [
            (today, 40),
            (today - timedelta(days=1), 40),
            (today - timedelta(days=2), 20),
        ],
    )
    db_session.commit()

    first = client.post(EVALUATE_URL, headers=player["headers"])
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["qualified_count"] == 1
    assert body["total_referral_rewards"] == 2000
    assert body["newly_rewarded"] == 1

    db_session.expire_all()
    referral = db_session.execute(
        select(Referral).where(Referral.referred_user_id == referred_id)
    ).scalar_one()
    assert referral.status == "rewarded"
    assert referral.qualified_at is not None
    assert referral.reward_transaction_id is not None
    balance = db_session.get(Balance, referrer.id)
    assert balance is not None
    assert balance.current_points == 2000
    assert balance.total_earned == 2000
    txs = db_session.execute(
        select(Transaction).where(
            Transaction.user_id == referrer.id, Transaction.tx_type == "referral_bonus"
        )
    ).scalars().all()
    assert len(txs) == 1
    assert txs[0].idempotency_key == f"referral_bonus:{referral.id}"

    second = client.post(EVALUATE_URL, headers=player["headers"])
    assert second.status_code == 200, second.text
    assert second.json()["qualified_count"] == 1
    assert second.json()["newly_rewarded"] == 0
    db_session.expire_all()
    balance = db_session.get(Balance, referrer.id)
    assert balance is not None
    assert balance.current_points == 2000
    assert (
        db_session.execute(
            select(func.count()).select_from(Transaction).where(
                Transaction.user_id == referrer.id, Transaction.tx_type == "referral_bonus"
            )
        ).scalar_one()
        == 1
    )


def test_verified_mission_can_qualify_without_100_taps(
    client: TestClient,
    db_session: Session,
    player: dict,
    created_telegram_ids: list[int],
) -> None:
    from backend.db.models import SocialAccount, SocialTaskVerification

    referrer: User = player["user"]
    invited = _auth_new_user(
        client, created_telegram_ids, start_param=f"ref_{referrer.referral_code}", username="mission"
    )
    referred_id = invited["user"]["id"]
    today = date.today()
    _add_taps_on_days(
        db_session,
        referred_id,
        [(today, 1), (today - timedelta(days=1), 1), (today - timedelta(days=2), 1)],
    )
    account = db_session.execute(select(SocialAccount).limit(1)).scalar_one()
    db_session.add(
        SocialTaskVerification(
            user_id=referred_id,
            social_account_id=account.id,
            status="verified",
            verified_at=datetime.now(timezone.utc),
        )
    )
    db_session.commit()

    result = evaluate_referral_qualification(db_session, referred_id)
    db_session.commit()
    assert result is not None
    assert result.status == "rewarded"
    db_session.expire_all()
    balance = db_session.get(Balance, referrer.id)
    assert balance is not None
    assert balance.current_points == 2000


def test_flagged_abuse_blocks_referral_reward(
    client: TestClient,
    db_session: Session,
    player: dict,
    created_telegram_ids: list[int],
) -> None:
    referrer: User = player["user"]
    invited = _auth_new_user(
        client, created_telegram_ids, start_param=f"ref_{referrer.referral_code}", username="flagged"
    )
    referred_id = invited["user"]["id"]
    today = date.today()
    _add_taps_on_days(
        db_session,
        referred_id,
        [(today, 50), (today - timedelta(days=1), 50), (today - timedelta(days=2), 50)],
    )
    fraud = db_session.execute(
        select(FraudScore).where(FraudScore.user_id == referred_id)
    ).scalar_one()
    fraud.score = 80
    fraud.risk_level = "critical"
    db_session.commit()

    result = evaluate_referral_qualification(db_session, referred_id)
    db_session.commit()
    assert result is not None
    assert result.status == "flagged_abuse"
    db_session.expire_all()
    balance = db_session.get(Balance, referrer.id)
    assert balance is not None
    assert balance.current_points == 0
    assert (
        db_session.execute(
            select(func.count()).select_from(Transaction).where(
                Transaction.user_id == referrer.id, Transaction.tx_type == "referral_bonus"
            )
        ).scalar_one()
        == 0
    )


def test_referral_burst_increments_fraud_score_without_autoban(
    db_session: Session,
    player: dict,
    created_telegram_ids: list[int],
) -> None:
    referrer: User = player["user"]
    created_ids = []
    for index in range(11):
        telegram_id = next_telegram_id()
        created_telegram_ids.append(telegram_id)
        user = User(
            telegram_id=telegram_id,
            username=f"burst_{index}",
            first_name="Burst",
            referral_code=f"KVBRST{index:04d}X",
        )
        db_session.add(user)
        db_session.flush()
        db_session.add(Balance(user_id=user.id))
        db_session.add(FraudScore(user_id=user.id))
        db_session.flush()
        result = attribute_referral(db_session, user, referrer.referral_code)
        assert result is not None
        created_ids.append(user.id)
    db_session.commit()
    db_session.expire_all()
    fraud = db_session.execute(
        select(FraudScore).where(FraudScore.user_id == referrer.id)
    ).scalar_one()
    assert fraud.score > 0
    assert "referral_burst" in str(fraud.signals)
    db_session.refresh(referrer)
    assert referrer.status == "active"
    assert (
        db_session.execute(
            select(func.count()).select_from(Referral).where(Referral.referrer_user_id == referrer.id)
        ).scalar_one()
        == 11
    )


def test_referrals_require_auth(client: TestClient, player: dict) -> None:
    assert client.get(REFERRALS_URL).status_code == 401
    assert client.post(EVALUATE_URL).status_code == 401
    user_token = create_access_token(player["user"].id, player["user"].telegram_id)
    # Valid user token is accepted for the player-facing referral API.
    ok = client.get(REFERRALS_URL, headers=auth_header(user_token))
    assert ok.status_code == 200, ok.text
