"""Achievement list and one-time reward claims."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from backend.api.deps import get_current_user, get_db, get_user_balance
from backend.api.schemas import (
    AchievementClaimResponse,
    AchievementItem,
    AchievementsResponse,
)
from backend.db.ledger import credit_user_points
from backend.db.models import User
from backend.services.achievements import (
    ACHIEVEMENT_TX_TYPE,
    ACHIEVEMENTS_BY_CODE,
    achievement_key,
    achievement_rows,
    user_metrics,
)

router = APIRouter(prefix="/achievements", tags=["achievements"])


@router.get("", response_model=AchievementsResponse)
def list_achievements(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> AchievementsResponse:
    rows = achievement_rows(db, current_user.id)
    return AchievementsResponse(
        items=[AchievementItem(**row) for row in rows],
        unlocked_count=sum(1 for row in rows if row["unlocked"]),
        claimed_count=sum(1 for row in rows if row["claimed"]),
        total_count=len(rows),
        claimable_points=sum(row["reward"] for row in rows if row["claimable"]),
    )


@router.post("/{code}/claim", response_model=AchievementClaimResponse)
def claim_achievement(
    code: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> AchievementClaimResponse:
    item = ACHIEVEMENTS_BY_CODE.get(code)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown achievement.")
    progress = user_metrics(db, current_user.id).get(item.metric, 0)
    if progress < item.target:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Achievement not unlocked yet ({progress:,}/{item.target:,}).",
        )
    transaction, created = credit_user_points(
        db,
        user_id=current_user.id,
        amount=item.reward,
        tx_type=ACHIEVEMENT_TX_TYPE,
        description=f"Achievement unlocked: {item.title}",
        idempotency_key=achievement_key(current_user.id, item.code),
        metadata={"code": item.code, "target": item.target, "metric": item.metric},
    )
    if not created:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Achievement reward has already been claimed.",
        )
    balance = get_user_balance(db, current_user)
    return AchievementClaimResponse(
        code=item.code,
        points_awarded=item.reward,
        current_points=balance.current_points,
        transaction_id=transaction.id,
        idempotent=False,
    )
