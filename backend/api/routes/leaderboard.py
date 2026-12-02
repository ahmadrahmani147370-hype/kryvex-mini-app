"""Daily, weekly, and all-time leaderboards computed in PostgreSQL."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import false, func, select
from sqlalchemy.orm import Session

from backend.api.deps import get_current_user, get_db
from backend.api.schemas import CurrentUserRank, LeaderboardEntry, LeaderboardResponse
from backend.db.models import Balance, Transaction, User
from backend.services.energy import is_pro_active

router = APIRouter(prefix="/leaderboard", tags=["leaderboard"])

Period = Literal["daily", "weekly", "all_time"]
VALID_PERIODS = frozenset({"daily", "weekly", "all_time"})


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _period_start(period: str, now: datetime) -> datetime | None:
    if period == "all_time":
        return None
    if period == "daily":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    return now - timedelta(days=7)


def _points_subquery(period: str, now: datetime):
    """One row per active user: (user_id, points, username, first_name).

    Ranking is done in PostgreSQL. The old version loaded every user into
    Python on each request, which gets slow (and memory hungry on the free
    tier) as soon as the player count grows.
    """
    if period == "all_time":
        return (
            select(
                User.id.label("user_id"),
                func.coalesce(Balance.total_earned, 0).label("points"),
                User.username.label("username"),
                User.first_name.label("first_name"),
                func.coalesce(User.pro_until > now, false()).label("is_pro"),
            )
            .join(Balance, Balance.user_id == User.id)
            .where(User.status == "active")
            .subquery()
        )

    start = _period_start(period, now)
    earned = (
        select(
            Transaction.user_id.label("user_id"),
            func.coalesce(func.sum(Transaction.amount), 0).label("points"),
        )
        .where(
            Transaction.amount > 0,
            Transaction.status == "completed",
            Transaction.created_at >= start,
        )
        .group_by(Transaction.user_id)
        .subquery()
    )
    return (
        select(
            User.id.label("user_id"),
            func.coalesce(earned.c.points, 0).label("points"),
            User.username.label("username"),
            User.first_name.label("first_name"),
            func.coalesce(User.pro_until > now, false()).label("is_pro"),
        )
        .outerjoin(earned, earned.c.user_id == User.id)
        .where(User.status == "active")
        .subquery()
    )


def leaderboard_top(
    db: Session, period: str, now: datetime, limit: int
) -> list[tuple[int, int, str | None, str | None, bool]]:
    board = _points_subquery(period, now)
    stmt = (
        select(
            board.c.user_id,
            board.c.points,
            board.c.username,
            board.c.first_name,
            board.c.is_pro,
        )
        .where(board.c.points > 0)
        .order_by(board.c.points.desc(), board.c.user_id.asc())
        .limit(limit)
    )
    return [(int(r[0]), int(r[1] or 0), r[2], r[3], bool(r[4])) for r in db.execute(stmt).all()]


def user_rank(db: Session, period: str, now: datetime, user_id: int) -> tuple[int, int]:
    """Return (rank, points) of one user among all active users (zeros included)."""
    board = _points_subquery(period, now)
    mine = db.execute(select(board.c.points).where(board.c.user_id == user_id)).scalar_one_or_none()
    if mine is None:
        total = db.execute(select(func.count()).select_from(board)).scalar_one()
        return int(total) + 1, 0
    mine = int(mine or 0)
    ahead = db.execute(
        select(func.count())
        .select_from(board)
        .where(
            (board.c.points > mine)
            | ((board.c.points == mine) & (board.c.user_id < user_id))
        )
    ).scalar_one()
    return int(ahead) + 1, mine


@router.get("", response_model=LeaderboardResponse)
def get_leaderboard(
    period: Period = Query(default="all_time"),
    limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> LeaderboardResponse:
    if period not in VALID_PERIODS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="period must be daily, weekly, or all_time.",
        )
    now = _utcnow()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)

    # Zero-point users are hidden from the published board, but the current
    # user is still ranked against every active user (including zeros).
    top = leaderboard_top(db, period, now, limit)
    entries = [
        LeaderboardEntry(
            rank=index,
            user_id=row[0],
            username=row[2],
            first_name=row[3],
            points=row[1],
            is_pro=row[4],
        )
        for index, row in enumerate(top, start=1)
    ]
    rank, points = user_rank(db, period, now, current_user.id)
    return LeaderboardResponse(
        period=period,
        current_user_rank=CurrentUserRank(
            rank=rank,
            points=points,
            username=current_user.username,
            is_pro=is_pro_active(current_user, now),
        ),
        entries=entries,
    )
