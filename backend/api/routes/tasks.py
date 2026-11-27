"""Daily and mission task claims with server-side requirement checks."""

from __future__ import annotations

from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.api.deps import get_current_user, get_db, get_user_balance
from backend.api.schemas import TaskClaimResponse, TaskItem, TaskListResponse
from backend.db.ledger import credit_user_points
from backend.services.referrals import maybe_evaluate_referral_for_user
from backend.db.models import Tap, Task, TaskClaim, User

router = APIRouter(prefix="/tasks", tags=["tasks"])

LISTABLE_CATEGORIES = frozenset({"daily", "mission", "custom"})
PLAY_GAME_SLUGS = frozenset({"play-the-game", "play-game"})


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _today() -> date:
    return _utcnow().date()


def _period_key(task: Task, today: date) -> str:
    return today.isoformat() if task.is_repeatable_daily else "once"


def _claim_for_period(db: Session, user_id: int, task_id: int, period_key: str) -> TaskClaim | None:
    return db.execute(
        select(TaskClaim).where(
            TaskClaim.user_id == user_id,
            TaskClaim.task_id == task_id,
            TaskClaim.claim_period_key == period_key,
        )
    ).scalar_one_or_none()


def _taps_today(db: Session, user_id: int, today: date) -> int:
    total = db.execute(
        select(func.coalesce(func.sum(Tap.tap_count), 0)).where(
            Tap.user_id == user_id,
            Tap.tap_date == today,
        )
    ).scalar_one()
    return int(total)


def _ensure_requirements(db: Session, user: User, task: Task, today: date) -> None:
    if task.slug in PLAY_GAME_SLUGS:
        if _taps_today(db, user.id, today) < 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Play the Game requires at least one valid tap today.",
            )


@router.get("", response_model=TaskListResponse)
def list_tasks(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> TaskListResponse:
    today = _today()
    tasks = (
        db.execute(
            select(Task)
            .where(Task.is_active.is_(True), Task.category.in_(LISTABLE_CATEGORIES))
            .order_by(Task.sort_order.asc(), Task.id.asc())
        )
        .scalars()
        .all()
    )
    items: list[TaskItem] = []
    for task in tasks:
        period_key = _period_key(task, today)
        claim = _claim_for_period(db, current_user.id, task.id, period_key)
        claimed = claim is not None
        items.append(
            TaskItem(
                id=task.id,
                slug=task.slug,
                title=task.title,
                description=task.description,
                category=task.category,
                reward_points=task.reward_points,
                is_repeatable_daily=task.is_repeatable_daily,
                claimed=claimed,
                claimed_today=claimed if task.is_repeatable_daily else claimed,
                claim_period_key=period_key,
            )
        )
    return TaskListResponse(items=items)


@router.post("/{task_id}/claim", response_model=TaskClaimResponse)
def claim_task(
    task_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> TaskClaimResponse:
    task = db.get(Task, task_id)
    if task is None or not task.is_active or task.category not in LISTABLE_CATEGORIES:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Task not found.",
        )
    if task.reward_points <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This task has no reward configured.",
        )

    today = _today()
    period_key = _period_key(task, today)
    existing = _claim_for_period(db, current_user.id, task.id, period_key)
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This task has already been claimed for the current period.",
        )

    _ensure_requirements(db, current_user, task, today)

    try:
        with db.begin_nested():
            claim = TaskClaim(
                user_id=current_user.id,
                task_id=task.id,
                claim_period_key=period_key,
                points_awarded=task.reward_points,
                claimed_at=_utcnow(),
            )
            db.add(claim)
            db.flush()
            transaction, _created = credit_user_points(
                db,
                user_id=current_user.id,
                amount=task.reward_points,
                tx_type="task",
                description=f"Task reward: {task.title}",
                idempotency_key=f"task_claim:{current_user.id}:{task.id}:{period_key}",
                metadata={"task_id": task.id, "slug": task.slug, "claim_period_key": period_key},
            )
            claim.transaction_id = transaction.id
            db.flush()
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This task has already been claimed for the current period.",
        ) from exc

    maybe_evaluate_referral_for_user(db, current_user.id)
    balance = get_user_balance(db, current_user)
    return TaskClaimResponse(
        task_id=task.id,
        slug=task.slug,
        points_awarded=task.reward_points,
        current_points=balance.current_points,
        claim_period_key=period_key,
        transaction_id=transaction.id,
    )
