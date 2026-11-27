"""Referral link, invited list, and qualification evaluation endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.api.deps import get_current_user, get_db
from backend.api.schemas import (
    ReferralCriteria,
    ReferralEvaluateResponse,
    ReferralInviteItem,
    ReferralSummary,
)
from backend.core.config import get_settings
from backend.db.models import Referral, User
from backend.services.referrals import (
    collect_qualification_stats,
    evaluate_referrals_for_referrer,
    load_referral_settings,
    public_display_name,
    referrer_stats,
)

router = APIRouter(prefix="/referrals", tags=["referrals"])

_UNCONFIGURED_LINK_MESSAGE = (
    "Referral link activates once the official Telegram bot username is configured. "
    "A bot username will not be invented."
)


def build_referral_link(referral_code: str) -> tuple[str | None, str]:
    username = get_settings().telegram_bot_username()
    if not username:
        return None, _UNCONFIGURED_LINK_MESSAGE
    link = f"https://t.me/{username}?start=ref_{referral_code}"
    return link, "Share this official Telegram start link with friends."


def build_referral_summary(db: Session, user: User) -> ReferralSummary:
    settings = load_referral_settings(db)
    stats = referrer_stats(db, user.id)
    link, message = build_referral_link(user.referral_code)
    rows = (
        db.execute(
            select(Referral)
            .where(Referral.referrer_user_id == user.id)
            .order_by(Referral.created_at.asc())
        )
        .scalars()
        .all()
    )
    invites: list[ReferralInviteItem] = []
    for row in rows:
        referred = db.get(User, row.referred_user_id)
        display = "Player" if referred is None else public_display_name(referred)
        invites.append(
            ReferralInviteItem(
                id=row.id,
                display_name=display,
                status=row.status,
                active_days=int(row.active_days_count or 0),
                created_at=row.created_at,
            )
        )
    return ReferralSummary(
        referral_code=user.referral_code,
        referral_link=link,
        referral_link_message=message,
        invited_count=stats["invited_count"],
        qualified_count=stats["qualified_count"],
        total_referral_rewards=stats["total_referral_rewards"],
        criteria=ReferralCriteria(
            min_active_days=settings["referral_min_active_days"],
            min_taps=settings["referral_min_taps"],
            reward_points=settings["referral_reward"],
        ),
        invites=invites,
    )


@router.get("", response_model=ReferralSummary)
def get_referrals(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> ReferralSummary:
    # Refresh pending snapshots so the Friends tab shows current active days.
    pending = db.execute(
        select(Referral).where(
            Referral.referrer_user_id == current_user.id,
            Referral.status == "pending",
        )
    ).scalars().all()
    for row in pending:
        stats = collect_qualification_stats(db, row.referred_user_id)
        row.active_days_count = stats["active_days"]
    db.flush()
    return build_referral_summary(db, current_user)


@router.post("/evaluate", response_model=ReferralEvaluateResponse)
def evaluate_my_referrals(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> ReferralEvaluateResponse:
    before = referrer_stats(db, current_user.id)
    results = evaluate_referrals_for_referrer(db, current_user.id)
    after = referrer_stats(db, current_user.id)
    newly_rewarded = after["qualified_count"] - before["qualified_count"]
    return ReferralEvaluateResponse(
        invited_count=after["invited_count"],
        qualified_count=after["qualified_count"],
        total_referral_rewards=after["total_referral_rewards"],
        evaluated=len(results),
        newly_rewarded=max(0, newly_rewarded),
    )
