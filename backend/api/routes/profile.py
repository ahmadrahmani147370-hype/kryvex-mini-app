"""Authenticated user profile with referral, check-in, and task history."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.api.deps import get_current_user, get_db, get_user_balance
from backend.api.schemas import (
    CheckinHistoryItem,
    ProfileReferralStats,
    ProfileResponse,
    ProfileStats,
    ProfileTaskHistoryItem,
)
from backend.db.models import (
    DailyCheckin,
    SocialAccount,
    SocialTaskVerification,
    Task,
    TaskClaim,
    User,
)
from backend.api.routes.leaderboard import user_rank
from backend.services.energy import is_pro_active
from backend.services.achievements import ACHIEVEMENTS, claimed_codes, user_metrics
from backend.services.referrals import referrer_stats

router = APIRouter(prefix="/profile", tags=["profile"])


@router.get("", response_model=ProfileResponse)
def get_profile(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> ProfileResponse:
    balance = get_user_balance(db, current_user)
    stats = referrer_stats(db, current_user.id)

    checkins = (
        db.execute(
            select(DailyCheckin)
            .where(DailyCheckin.user_id == current_user.id)
            .order_by(DailyCheckin.checkin_date.desc())
            .limit(30)
        )
        .scalars()
        .all()
    )
    checkin_history = [
        CheckinHistoryItem(
            checkin_date=row.checkin_date,
            streak_day=row.streak_day,
            points_awarded=row.points_awarded,
            claimed_at=row.claimed_at,
        )
        for row in checkins
    ]

    claims = (
        db.execute(
            select(TaskClaim, Task)
            .join(Task, Task.id == TaskClaim.task_id)
            .where(TaskClaim.user_id == current_user.id)
            .order_by(TaskClaim.claimed_at.desc())
            .limit(30)
        )
        .all()
    )
    social = (
        db.execute(
            select(SocialTaskVerification, SocialAccount)
            .join(SocialAccount, SocialAccount.id == SocialTaskVerification.social_account_id)
            .where(SocialTaskVerification.user_id == current_user.id)
            .order_by(SocialTaskVerification.updated_at.desc())
            .limit(30)
        )
        .all()
    )

    history: list[ProfileTaskHistoryItem] = []
    for claim, task in claims:
        history.append(
            ProfileTaskHistoryItem(
                kind="task",
                title=task.title,
                points_awarded=claim.points_awarded,
                status="claimed",
                at=claim.claimed_at,
            )
        )
    for verification, account in social:
        history.append(
            ProfileTaskHistoryItem(
                kind="social",
                title=f"{account.account_name} on {account.platform}",
                points_awarded=account.reward_points if verification.reward_transaction_id else 0,
                status=verification.status,
                at=verification.updated_at or verification.created_at,
            )
        )
    history.sort(key=lambda item: item.at, reverse=True)
    history = history[:30]

    now = datetime.now(timezone.utc)
    metrics = user_metrics(db, current_user.id)
    rank, _points = user_rank(db, "all_time", now, current_user.id)
    joined = current_user.created_at
    if joined is not None and joined.tzinfo is None:
        joined = joined.replace(tzinfo=timezone.utc)
    profile_stats = ProfileStats(
        all_time_rank=rank,
        best_streak=metrics["best_streak"],
        achievements_claimed=len(claimed_codes(db, current_user.id)),
        achievements_total=len(ACHIEVEMENTS),
        days_since_joined=max(0, (now - joined).days) if joined else 0,
        boss_battles=metrics["boss_battles"],
        earning_sessions_collected=metrics["sessions"],
    )

    return ProfileResponse(
        stats=profile_stats,
        telegram_id=current_user.telegram_id,
        username=current_user.username,
        first_name=current_user.first_name,
        last_name=current_user.last_name,
        referral_code=current_user.referral_code,
        current_points=balance.current_points,
        total_earned=balance.total_earned,
        total_taps=balance.total_taps,
        referral_stats=ProfileReferralStats(
            invited=stats["invited_count"],
            qualified=stats["qualified_count"],
            total_rewards=stats["total_referral_rewards"],
        ),
        checkin_history=checkin_history,
        task_history=history,
        created_at=current_user.created_at,
        is_pro=is_pro_active(current_user, now),
        pro_until=current_user.pro_until if is_pro_active(current_user, now) else None,
    )
