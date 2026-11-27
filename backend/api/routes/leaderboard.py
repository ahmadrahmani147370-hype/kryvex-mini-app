"""Daily, weekly, and all-time leaderboards computed in PostgreSQL."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.api.deps import get_current_user, get_db
from backend.api.schemas import CurrentUserRank, LeaderboardEntry, LeaderboardResponse
from backend.db.models import Balance, Transaction, User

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


def _ranked_rows(db: Session, period: str, now: datetime) -> list[tuple[int, int, str | None, str | None, int]]:
    """Return (user_id, points, username, first_name) ordered by points desc, id asc."""
    if period == "all_time":
        stmt = (
            select(
                User.id,
                Balance.total_earned,
                User.username,
                User.first_name,
            )
            .join(Balance, Balance.user_id == User.id)
            .where(User.status == "active")
            .order_by(Balance.total_earned.desc(), User.id.asc())
        )
        return [
            (int(row[0]), int(row[1] or 0), row[2], row[3], int(row[1] or 0))
            for row in db.execute(stmt).all()
        ]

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
    stmt = (
        select(User.id, func.coalesce(earned.c.points, 0), User.username, User.first_name)
        .outerjoin(earned, earned.c.user_id == User.id)
        .where(User.status == "active")
        .order_by(func.coalesce(earned.c.points, 0).desc(), User.id.asc())
    )
    return [
        (int(row[0]), int(row[1] or 0), row[2], row[3], int(row[1] or 0))
        for row in db.execute(stmt).all()
    ]


def _rank_for(rows: list[tuple], user_id: int) -> tuple[int | None, int]:
    for index, row in enumerate(rows, start=1):
        if row[0] == user_id:
            return index, row[1]
    return None, 0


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

    rows = _ranked_rows(db, period, now)
    # Hide zero-point users from the published board, but still rank the current user
    # against the full ordered set of active users (including zeros).
    published = [row for row in rows if row[1] > 0]
    entries = [
        LeaderboardEntry(
            rank=index,
            user_id=row[0],
            username=row[2],
            first_name=row[3],
            points=row[1],
        )
        for index, row in enumerate(published[:limit], start=1)
    ]
    rank, points = _rank_for(rows, current_user.id)
    if rank is None:
        rank = len(rows) + 1
        points = 0
    return LeaderboardResponse(
        period=period,
        current_user_rank=CurrentUserRank(
            rank=rank,
            points=points,
            username=current_user.username,
        ),
        entries=entries,
    )
