"""Check-in streak tiers, achievements, profile stats and SQL leaderboard ranks."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.core.rate_limit import SlidingWindowRateLimiter
from backend.db.models import Balance, DailyCheckin, Transaction
from backend.db.seed import seed_defaults
from backend.services.game_settings import GameSettings

CHECKIN_STATUS = "/api/v1/checkin/status"
CHECKIN_CLAIM = "/api/v1/checkin"
ACHIEVEMENTS = "/api/v1/achievements"


def _settings() -> GameSettings:
    return GameSettings(
        tap_reward=1,
        daily_tap_limit=None,
        tap_cooldown_ms=0,
        max_taps_per_minute=1000,
        hourly_earn_rate=100,
        max_earn_hours=8,
        daily_checkin_reward=500,
    )


def test_checkin_reward_tiers_defaults() -> None:
    settings = _settings()
    rewards = [settings.checkin_reward_for(day) for day in range(1, 16)]
    assert rewards == [
        500, 600, 700, 800, 900, 1000, 2000,
        1000, 1000, 1000, 1000, 1000, 1000, 2000, 1000,
    ]


def test_day_seven_checkin_pays_weekly_bonus(
    client: TestClient, db_session: Session, player: dict, restore_system_settings: None
) -> None:
    seed_defaults(db_session)
    db_session.commit()
    user_id = player["user"].id
    today = datetime.now(timezone.utc).date()
    for offset in range(6, 0, -1):
        db_session.add(
            DailyCheckin(
                user_id=user_id,
                checkin_date=today - timedelta(days=offset),
                streak_day=7 - offset,
                points_awarded=500,
                claimed_at=datetime.now(timezone.utc) - timedelta(days=offset),
            )
        )
    db_session.commit()

    status = client.get(CHECKIN_STATUS, headers=player["headers"]).json()
    assert status["current_streak"] == 6
    assert status["next_streak_day"] == 7
    assert status["next_reward"] == 2000
    assert [t["reward"] for t in status["streak_tiers"]] == [500, 600, 700, 800, 900, 1000, 2000]

    claimed = client.post(CHECKIN_CLAIM, headers=player["headers"])
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["current_streak"] == 7
    assert claimed.json()["points_awarded"] == 2000

    after = client.get(CHECKIN_STATUS, headers=player["headers"]).json()
    assert after["claimed_today"] is True
    assert after["next_streak_day"] == 8
    assert after["next_reward"] == 1000


def test_achievements_locked_unlock_and_claim_once(
    client: TestClient, db_session: Session, player: dict
) -> None:
    headers = player["headers"]
    listing = client.get(ACHIEVEMENTS, headers=headers)
    assert listing.status_code == 200, listing.text
    body = listing.json()
    assert body["total_count"] == len(body["items"]) >= 10
    first_tap = next(item for item in body["items"] if item["code"] == "first_tap")
    assert first_tap["unlocked"] is False and first_tap["reward"] == 100

    locked = client.post(f"{ACHIEVEMENTS}/first_tap/claim", headers=headers)
    assert locked.status_code == 409

    unknown = client.post(f"{ACHIEVEMENTS}/not_real/claim", headers=headers)
    assert unknown.status_code == 404

    balance = db_session.get(Balance, player["user"].id)
    balance.total_taps = 1500
    db_session.commit()

    body = client.get(ACHIEVEMENTS, headers=headers).json()
    claimable = {item["code"] for item in body["items"] if item["claimable"]}
    assert claimable == {"first_tap", "taps_1k"}
    assert body["claimable_points"] == 600

    ok = client.post(f"{ACHIEVEMENTS}/taps_1k/claim", headers=headers)
    assert ok.status_code == 200, ok.text
    assert ok.json()["points_awarded"] == 500
    assert ok.json()["current_points"] == 500

    again = client.post(f"{ACHIEVEMENTS}/taps_1k/claim", headers=headers)
    assert again.status_code == 409

    rows = db_session.execute(
        select(Transaction).where(
            Transaction.user_id == player["user"].id, Transaction.tx_type == "achievement"
        )
    ).scalars().all()
    assert len(rows) == 1

    body = client.get(ACHIEVEMENTS, headers=headers).json()
    taps_1k = next(item for item in body["items"] if item["code"] == "taps_1k")
    assert taps_1k["claimed"] is True and taps_1k["claimable"] is False
    assert body["claimed_count"] == 1

    profile = client.get("/api/v1/profile", headers=headers).json()
    assert profile["stats"]["achievements_claimed"] == 1
    assert profile["stats"]["achievements_total"] == body["total_count"]
    assert profile["stats"]["all_time_rank"] >= 1


def test_leaderboard_rank_matches_sql_order(
    client: TestClient, db_session: Session, player: dict
) -> None:
    balance = db_session.get(Balance, player["user"].id)
    balance.total_earned = 10**12
    db_session.commit()
    board = client.get("/api/v1/leaderboard?period=all_time&limit=5", headers=player["headers"])
    assert board.status_code == 200, board.text
    body = board.json()
    assert body["current_user_rank"]["rank"] == 1
    assert body["current_user_rank"]["points"] == 10**12
    assert body["entries"][0]["user_id"] == player["user"].id
    assert len(body["entries"]) <= 5
    points = [entry["points"] for entry in body["entries"]]
    assert points == sorted(points, reverse=True)
    balance.total_earned = 0
    db_session.commit()


def test_rate_limiter_prunes_idle_keys() -> None:
    limiter = SlidingWindowRateLimiter()
    limiter._PRUNE_EVERY = 5
    for index in range(4):
        assert limiter.check(f"ip-{index}", limit=10, window_seconds=0) is None
    limiter.check("final", limit=10, window_seconds=0)
    assert len(limiter._hits) <= 2
