"""Real PostgreSQL tests for Phase 10 leaderboard and profile APIs."""

from __future__ import annotations

import secrets
import string
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.core.security import create_access_token
from backend.db.ledger import credit_user_points
from backend.db.models import Balance, DailyCheckin, FraudScore, Task, TaskClaim, Transaction, User
from tests.backend.conftest import auth_header

LEADERBOARD_URL = "/api/v1/leaderboard"
PROFILE_URL = "/api/v1/profile"


def _make_user(db: Session, created_telegram_ids: list[int], *, username: str, first_name: str) -> User:
    telegram_id = secrets.randbelow(1_000_000_000) + 700_000_000
    created_telegram_ids.append(telegram_id)
    alphabet = string.ascii_uppercase + string.digits
    user = User(
        telegram_id=telegram_id,
        username=username,
        first_name=first_name,
        last_name="Tester",
        referral_code="KV" + "".join(secrets.choice(alphabet) for _ in range(10)),
        status="active",
    )
    db.add(user)
    db.flush()
    db.add(Balance(user_id=user.id, current_points=0, total_earned=0, total_taps=0))
    db.add(FraudScore(user_id=user.id, score=0, risk_level="low", signals={}))
    db.flush()
    return user


def _credit(db: Session, user_id: int, amount: int, key: str, created_at: datetime | None = None) -> None:
    """Insert an immutable ledger credit with an explicit created_at (no UPDATE)."""
    moment = created_at or datetime.now(timezone.utc)
    balance = db.get(Balance, user_id)
    assert balance is not None
    new_points = int(balance.current_points) + amount
    balance.current_points = new_points
    balance.total_earned = int(balance.total_earned) + amount
    balance.updated_at = moment
    db.add(
        Transaction(
            user_id=user_id,
            tx_type="test_credit",
            amount=amount,
            balance_after=new_points,
            status="completed",
            description="Test leaderboard credit",
            idempotency_key=key,
            metadata_json={},
            created_at=moment,
        )
    )
    db.flush()


def test_leaderboard_requires_auth(client: TestClient) -> None:
    assert client.get(LEADERBOARD_URL).status_code == 401
    assert client.get(PROFILE_URL).status_code == 401


def test_all_time_and_period_rankings(
    client: TestClient,
    db_session: Session,
    created_telegram_ids: list[int],
) -> None:
    now = datetime.now(timezone.utc)
    today_start = now.replace(hour=1, minute=0, second=0, microsecond=0)
    two_days_ago = now - timedelta(days=2)
    eight_days_ago = now - timedelta(days=8)

    alpha = _make_user(db_session, created_telegram_ids, username="alpha_board", first_name="Alpha")
    bravo = _make_user(db_session, created_telegram_ids, username="bravo_board", first_name="Bravo")
    charlie = _make_user(db_session, created_telegram_ids, username="charlie_board", first_name="Charlie")
    # All-time: alpha 300, bravo 200, charlie 100
    # Daily: bravo 150 (today), alpha 50 (today), charlie 0 today (historical only)
    # Weekly: alpha 200 (today 50 + 2d ago 150), bravo 150, charlie 0 this week (8d ago 100)
    _credit(db_session, alpha.id, 50, f"lb-alpha-today-{alpha.id}", today_start)
    _credit(db_session, alpha.id, 150, f"lb-alpha-week-{alpha.id}", two_days_ago)
    _credit(db_session, alpha.id, 100, f"lb-alpha-old-{alpha.id}", eight_days_ago)
    _credit(db_session, bravo.id, 150, f"lb-bravo-today-{bravo.id}", today_start)
    _credit(db_session, bravo.id, 50, f"lb-bravo-old-{bravo.id}", eight_days_ago)
    _credit(db_session, charlie.id, 100, f"lb-charlie-old-{charlie.id}", eight_days_ago)
    db_session.commit()

    # Sanity: all-time totals
    db_session.expire_all()
    assert db_session.get(Balance, alpha.id).total_earned == 300
    assert db_session.get(Balance, bravo.id).total_earned == 200
    assert db_session.get(Balance, charlie.id).total_earned == 100

    headers = auth_header(create_access_token(bravo.id, bravo.telegram_id))

    all_time = client.get(f"{LEADERBOARD_URL}?period=all_time", headers=headers)
    assert all_time.status_code == 200, all_time.text
    all_body = all_time.json()
    assert all_body["period"] == "all_time"
    board = [row for row in all_body["entries"] if row["username"] in {"alpha_board", "bravo_board", "charlie_board"}]
    usernames = [row["username"] for row in board]
    assert usernames[:3] == ["alpha_board", "bravo_board", "charlie_board"]
    by_name = {row["username"]: row for row in board}
    assert by_name["alpha_board"]["points"] == 300
    assert by_name["bravo_board"]["points"] == 200
    assert by_name["charlie_board"]["points"] == 100
    assert by_name["alpha_board"]["rank"] < by_name["bravo_board"]["rank"] < by_name["charlie_board"]["rank"]
    assert all_body["current_user_rank"]["username"] == "bravo_board"
    assert all_body["current_user_rank"]["points"] == 200
    assert all_body["current_user_rank"]["rank"] == by_name["bravo_board"]["rank"]

    daily = client.get(f"{LEADERBOARD_URL}?period=daily", headers=headers)
    assert daily.status_code == 200, daily.text
    daily_body = daily.json()
    daily_board = [row for row in daily_body["entries"] if row["username"] in {"alpha_board", "bravo_board", "charlie_board"}]
    daily_names = [row["username"] for row in daily_board]
    assert daily_names[0] == "bravo_board"
    assert daily_board[0]["points"] == 150
    assert "charlie_board" not in daily_names  # no points today
    assert daily_body["current_user_rank"]["points"] == 150
    assert daily_body["current_user_rank"]["rank"] is not None

    weekly = client.get(f"{LEADERBOARD_URL}?period=weekly", headers=headers)
    assert weekly.status_code == 200, weekly.text
    weekly_body = weekly.json()
    weekly_board = [row for row in weekly_body["entries"] if row["username"] in {"alpha_board", "bravo_board", "charlie_board"}]
    weekly_by = {row["username"]: row for row in weekly_board}
    assert weekly_by["alpha_board"]["points"] == 200
    assert weekly_by["bravo_board"]["points"] == 150
    assert "charlie_board" not in weekly_by
    assert weekly_by["alpha_board"]["rank"] < weekly_by["bravo_board"]["rank"]


def test_profile_includes_checkin_and_task_history(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    user: User = player["user"]
    now = datetime.now(timezone.utc)
    credit_user_points(
        db_session,
        user_id=user.id,
        amount=500,
        tx_type="daily_checkin",
        description="Daily check-in reward",
        idempotency_key=f"profile-checkin-{user.id}",
    )
    db_session.add(
        DailyCheckin(
            user_id=user.id,
            checkin_date=now.date(),
            streak_day=1,
            points_awarded=500,
            claimed_at=now,
        )
    )
    task = db_session.execute(select(Task).where(Task.slug == "daily-login")).scalar_one()
    credit_user_points(
        db_session,
        user_id=user.id,
        amount=task.reward_points,
        tx_type="task",
        description=f"Task reward: {task.title}",
        idempotency_key=f"profile-task-{user.id}",
    )
    db_session.add(
        TaskClaim(
            user_id=user.id,
            task_id=task.id,
            claim_period_key=now.date().isoformat(),
            points_awarded=task.reward_points,
            claimed_at=now,
        )
    )
    db_session.commit()

    response = client.get(PROFILE_URL, headers=player["headers"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["telegram_id"] == user.telegram_id
    assert body["username"] == user.username
    assert body["first_name"] == user.first_name
    assert body["referral_code"] == user.referral_code
    assert body["current_points"] == 500 + task.reward_points
    assert body["total_earned"] == 500 + task.reward_points
    assert body["referral_stats"] == {"invited": 0, "qualified": 0, "total_rewards": 0}
    assert len(body["checkin_history"]) == 1
    assert body["checkin_history"][0]["points_awarded"] == 500
    assert body["checkin_history"][0]["streak_day"] == 1
    titles = [item["title"] for item in body["task_history"]]
    assert any("Daily Login" in title for title in titles)
