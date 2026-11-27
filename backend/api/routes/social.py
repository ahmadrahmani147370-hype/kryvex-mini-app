"""Social media task cards and honest verification.

Opening a link or submitting a follow/subscribe request never awards points
and never self-verifies YouTube, X, or TikTok tasks.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.api.deps import get_current_user, get_db, get_user_balance
from backend.api.schemas import (
    SocialClaimResponse,
    SocialPlatform,
    SocialSubmitRequest,
    SocialSubmitResponse,
    SocialTaskItem,
    SocialTaskListResponse,
)
from backend.db.ledger import credit_user_points
from backend.services.referrals import maybe_evaluate_referral_for_user
from backend.db.models import SocialAccount, SocialTaskVerification, User
from backend.services.telegram_verify import TelegramVerificationOutcome, verify_telegram_membership

router = APIRouter(prefix="/social-tasks", tags=["social-tasks"])

VALID_PLATFORMS = frozenset({"youtube", "x", "tiktok", "telegram"})


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _enabled_account(db: Session, platform: str) -> SocialAccount:
    account = db.execute(
        select(SocialAccount).where(
            SocialAccount.platform == platform,
            SocialAccount.is_enabled.is_(True),
        )
    ).scalar_one_or_none()
    if account is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Social task not found.",
        )
    return account


def _verification_for(
    db: Session, user_id: int, social_account_id: int
) -> SocialTaskVerification | None:
    return db.execute(
        select(SocialTaskVerification).where(
            SocialTaskVerification.user_id == user_id,
            SocialTaskVerification.social_account_id == social_account_id,
        )
    ).scalar_one_or_none()


def _item(account: SocialAccount, verification: SocialTaskVerification | None) -> SocialTaskItem:
    if verification is None:
        return SocialTaskItem(
            platform=account.platform,
            account_name=account.account_name,
            account_url=account.account_url,
            reward_points=account.reward_points,
            verification_mode=account.verification_mode,
            status="not_started",
            claimed=False,
        )
    return SocialTaskItem(
        platform=account.platform,
        account_name=account.account_name,
        account_url=account.account_url,
        reward_points=account.reward_points,
        verification_mode=account.verification_mode,
        status=verification.status,
        claimed=verification.reward_transaction_id is not None,
        submitted_at=verification.submitted_at,
        verified_at=verification.verified_at,
        rejection_reason=verification.rejection_reason,
    )


def _get_or_create_verification(
    db: Session, user_id: int, social_account_id: int
) -> SocialTaskVerification:
    existing = _verification_for(db, user_id, social_account_id)
    if existing is not None:
        return existing
    row = SocialTaskVerification(
        user_id=user_id,
        social_account_id=social_account_id,
        status="not_started",
        evidence={},
    )
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
            return row
    except IntegrityError:
        existing = _verification_for(db, user_id, social_account_id)
        if existing is None:
            raise
        return existing


def _manual_submit_status(verification_mode: str) -> str:
    if verification_mode == "unavailable_for_auto_verification":
        return "unavailable_for_auto_verification"
    return "pending_verification"


@router.get("", response_model=SocialTaskListResponse)
def list_social_tasks(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> SocialTaskListResponse:
    accounts = (
        db.execute(
            select(SocialAccount)
            .where(SocialAccount.is_enabled.is_(True))
            .order_by(SocialAccount.id.asc())
        )
        .scalars()
        .all()
    )
    items = [
        _item(account, _verification_for(db, current_user.id, account.id))
        for account in accounts
    ]
    return SocialTaskListResponse(items=items)


@router.post("/{platform}/submit", response_model=SocialSubmitResponse)
def submit_social_task(
    platform: SocialPlatform,
    payload: SocialSubmitRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> SocialSubmitResponse:
    if platform not in VALID_PLATFORMS:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Social task not found.")

    account = _enabled_account(db, platform)
    now = _utcnow()
    verification = _get_or_create_verification(db, current_user.id, account.id)

    evidence: dict[str, Any] = dict(verification.evidence or {})
    evidence["submitted"] = {
        "at": now.isoformat(),
        "proof_handle": payload.proof_handle,
        "note": payload.note,
    }

    # Already verified (and maybe claimed) rows must not be downgraded, and
    # submit must still never award points.
    if verification.status == "verified":
        verification.evidence = evidence
        verification.submitted_at = verification.submitted_at or now
        verification.updated_at = now
        db.flush()
    elif platform in {"youtube", "x", "tiktok"}:
        # Opening a link / submitting proof NEVER self-verifies these platforms.
        verification.status = _manual_submit_status(account.verification_mode)
        verification.submitted_at = now
        verification.verified_at = None
        verification.evidence = evidence
        verification.updated_at = now
        db.flush()
    else:
        outcome: TelegramVerificationOutcome = verify_telegram_membership(
            db,
            telegram_id=current_user.telegram_id,
            user_id=current_user.id,
        )
        evidence["verification"] = outcome.evidence
        verification.submitted_at = now
        verification.evidence = evidence
        verification.updated_at = now
        if outcome.verified and outcome.status == "verified":
            verification.status = "verified"
            verification.verified_at = now
            verification.rejection_reason = None
        else:
            # Failed or unconfigured checks never mark verified and never award points.
            verification.status = outcome.status
            verification.verified_at = None
            verification.rejection_reason = outcome.reason
        db.flush()

    maybe_evaluate_referral_for_user(db, current_user.id)
    balance = get_user_balance(db, current_user)
    return SocialSubmitResponse(
        platform=account.platform,
        status=verification.status,
        claimed=verification.reward_transaction_id is not None,
        submitted_at=verification.submitted_at,
        verified_at=verification.verified_at,
        rejection_reason=verification.rejection_reason,
        current_points=balance.current_points,
    )


@router.post("/{platform}/claim", response_model=SocialClaimResponse)
def claim_social_task(
    platform: SocialPlatform,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> SocialClaimResponse:
    account = _enabled_account(db, platform)
    verification = db.execute(
        select(SocialTaskVerification)
        .where(
            SocialTaskVerification.user_id == current_user.id,
            SocialTaskVerification.social_account_id == account.id,
        )
        .with_for_update()
    ).scalar_one_or_none()

    if verification is None or verification.status != "verified":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This social task has not been verified yet.",
        )
    if verification.reward_transaction_id is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This social task reward has already been claimed.",
        )
    if account.reward_points <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This social task has no reward configured.",
        )

    idempotency_key = f"social_task:{current_user.id}:{account.id}"
    try:
        with db.begin_nested():
            transaction, _created = credit_user_points(
                db,
                user_id=current_user.id,
                amount=account.reward_points,
                tx_type="social_task",
                description=f"Social task reward: {account.account_name} on {account.platform}",
                idempotency_key=idempotency_key,
                metadata={"platform": account.platform, "social_account_id": account.id},
            )
            verification.reward_transaction_id = transaction.id
            verification.updated_at = _utcnow()
            db.flush()
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This social task reward has already been claimed.",
        ) from exc

    maybe_evaluate_referral_for_user(db, current_user.id)
    balance = get_user_balance(db, current_user)
    return SocialClaimResponse(
        platform=account.platform,
        status=verification.status,
        claimed=True,
        points_awarded=account.reward_points,
        current_points=balance.current_points,
        transaction_id=transaction.id,
        verified_at=verification.verified_at,
    )
