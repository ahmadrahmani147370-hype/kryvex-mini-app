"""Secure admin REST API for the mobile-friendly KRYVEX dashboard."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from backend.api.schemas import (
    AdminLoginRequest,
    AdminLoginResponse,
    AdminSettingsPatchRequest,
    AdminSocialAccountUpsertRequest,
    AdminSocialReviewRequest,
    AdminTaskCreateRequest,
    AdminTaskPatchRequest,
    AdminUserStatusRequest,
)
from backend.core.admin_auth import (
    client_ip,
    create_admin_token,
    get_current_admin,
    log_admin_action,
    verify_password,
)
from backend.core.config import get_settings
from backend.core.rate_limit import rate_limit_admin_login
from backend.db.models import (
    AdminAuditLog,
    AdminUser,
    Balance,
    DailyCheckin,
    FraudScore,
    Referral,
    SocialAccount,
    SocialTaskVerification,
    SystemSetting,
    Task,
    Transaction,
    User,
)
from backend.db.session import get_sessionmaker  # noqa: F401
from backend.api.deps import get_db

router = APIRouter(prefix="/admin", tags=["admin"])

SETTING_API_TO_KEY = {
    "tap_reward": "tap_reward_points",
    "daily_tap_limit": "daily_tap_limit",
    "tap_cooldown_ms": "tap_cooldown_ms",
    "max_taps_per_minute": "max_taps_per_minute",
    "hourly_earn_rate": "hourly_earning_rate",
    "max_earn_hours": "hourly_earning_max_hours",
    "daily_checkin_reward": "daily_checkin_points",
    "referral_reward": "referral_reward_points",
    "referral_min_active_days": "referral_min_active_days",
    "referral_min_taps": "referral_min_taps",
    "max_energy": "max_energy",
    "energy_per_tap": "energy_per_tap",
    "energy_regen_seconds": "energy_regen_seconds",
    "tapping_enabled": "tapping_enabled",
}
SETTING_KEY_TO_API = {value: key for key, value in SETTING_API_TO_KEY.items()}

INTEGER_SETTINGS = {
    "tap_reward_points",
    "tap_cooldown_ms",
    "max_taps_per_minute",
    "hourly_earning_rate",
    "hourly_earning_max_hours",
    "daily_checkin_points",
    "referral_reward_points",
    "referral_min_active_days",
    "referral_min_taps",
    "max_energy",
    "energy_per_tap",
    "energy_regen_seconds",
}

# Inclusive (min, max) bounds validated before any admin change is saved.
SETTING_BOUNDS: dict[str, tuple[int, int]] = {
    "tap_reward_points": (1, 1_000_000),
    "tap_cooldown_ms": (0, 60_000),
    "max_taps_per_minute": (1, 100_000),
    "daily_tap_limit": (1, 100_000_000),
    "hourly_earning_rate": (1, 1_000_000),
    "hourly_earning_max_hours": (1, 168),
    "daily_checkin_points": (1, 1_000_000),
    "referral_reward_points": (0, 10_000_000),
    "referral_min_active_days": (0, 365),
    "referral_min_taps": (0, 10_000_000),
    "max_energy": (1, 1_000_000),
    "energy_per_tap": (1, 1_000_000),
    "energy_regen_seconds": (1, 86_400),
}


def _validate_setting(key: str, value: Any) -> None:
    if key == "tapping_enabled":
        if not isinstance(value, bool):
            raise HTTPException(status_code=422, detail="tapping_enabled must be true or false.")
        return
    if value is None:
        if key == "daily_tap_limit":
            return
        raise HTTPException(status_code=422, detail=f"{key} cannot be empty.")
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=422, detail=f"{key} must be a whole number.")
    low, high = SETTING_BOUNDS.get(key, (0, 10**12))
    if value < low or value > high:
        raise HTTPException(
            status_code=422,
            detail=f"{key} must be between {low:,} and {high:,}.",
        )


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _forbidden() -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin authentication required.")


@router.post("/login", response_model=AdminLoginResponse, dependencies=[Depends(rate_limit_admin_login)])
def admin_login(
    payload: AdminLoginRequest,
    request: Request,
    db: Session = Depends(get_db, scope="function"),
) -> AdminLoginResponse:
    settings = get_settings()
    admin = db.execute(
        select(AdminUser).where(AdminUser.username == payload.username.strip())
    ).scalar_one_or_none()
    if (
        admin is None
        or not admin.is_active
        or not verify_password(payload.password, admin.password_hash)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid admin username or password.",
        )
    now = _utcnow()
    admin.last_login_at = now
    admin.updated_at = now
    log_admin_action(
        db,
        admin.id,
        action="login",
        target_type="admin_user",
        target_id=admin.id,
        details={"username": admin.username},
        ip_address=client_ip(request),
    )
    token = create_admin_token(admin.id, admin.role, settings=settings)
    return AdminLoginResponse(
        access_token=token,
        token_type="bearer",
        expires_in=settings.admin_jwt_expire_seconds,
        role=admin.role,
        username=admin.username,
    )


def _count(db: Session, stmt) -> int:
    return int(db.execute(stmt).scalar_one() or 0)


@router.get("/analytics")
def admin_analytics(
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    now = _utcnow()
    day_ago = now - timedelta(hours=24)
    week_ago = now - timedelta(days=7)

    total_users = _count(db, select(func.count()).select_from(User))
    dau = _count(
        db,
        select(func.count(func.distinct(User.id))).where(
            or_(
                User.last_active_at >= day_ago,
                User.id.in_(
                    select(Transaction.user_id).where(Transaction.created_at >= day_ago)
                ),
            )
        ),
    )
    wau = _count(
        db,
        select(func.count(func.distinct(User.id))).where(
            or_(
                User.last_active_at >= week_ago,
                User.id.in_(
                    select(Transaction.user_id).where(Transaction.created_at >= week_ago)
                ),
            )
        ),
    )
    total_points = _count(
        db,
        select(func.coalesce(func.sum(Transaction.amount), 0)).where(
            Transaction.amount > 0, Transaction.status == "completed"
        ),
    )
    total_taps = _count(db, select(func.coalesce(func.sum(Balance.total_taps), 0)))
    referral_total = _count(db, select(func.count()).select_from(Referral))
    referral_qualified = _count(
        db, select(func.count()).select_from(Referral).where(Referral.status == "rewarded")
    )
    referral_flagged = _count(
        db,
        select(func.count()).select_from(Referral).where(Referral.status == "flagged_abuse"),
    )
    social_rows = db.execute(
        select(
            SocialAccount.platform,
            func.count(SocialTaskVerification.id),
        )
        .outerjoin(
            SocialTaskVerification,
            and_(
                SocialTaskVerification.social_account_id == SocialAccount.id,
                SocialTaskVerification.status == "verified",
            ),
        )
        .group_by(SocialAccount.platform)
        .order_by(SocialAccount.platform.asc())
    ).all()
    social_stats = {platform: int(count or 0) for platform, count in social_rows}
    suspicious = _count(
        db,
        select(func.count()).select_from(FraudScore).where(
            or_(FraudScore.score > 0, FraudScore.requires_manual_review.is_(True))
        ),
    )
    return {
        "total_users": total_users,
        "dau": dau,
        "wau": wau,
        "total_points_distributed": total_points,
        "total_taps": total_taps,
        "referrals": {
            "total": referral_total,
            "qualified": referral_qualified,
            "flagged": referral_flagged,
        },
        "social_task_completions": social_stats,
        "suspicious_accounts": suspicious,
    }


@router.get("/users")
def list_users(
    search: str = "",
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    stmt = select(User, Balance, FraudScore).outerjoin(
        Balance, Balance.user_id == User.id
    ).outerjoin(FraudScore, FraudScore.user_id == User.id)
    if search.strip():
        term = f"%{search.strip()}%"
        filters = [
            User.username.ilike(term),
            User.first_name.ilike(term),
            User.last_name.ilike(term),
            User.referral_code.ilike(term),
        ]
        if search.strip().isdigit():
            filters.append(User.telegram_id == int(search.strip()))
            filters.append(User.id == int(search.strip()))
        stmt = stmt.where(or_(*filters))
    if status_filter:
        stmt = stmt.where(User.status == status_filter)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(
        stmt.order_by(User.id.desc()).limit(limit).offset(offset)
    ).all()
    items = []
    for user, balance, fraud in rows:
        items.append(
            {
                "id": user.id,
                "telegram_id": user.telegram_id,
                "username": user.username,
                "first_name": user.first_name,
                "last_name": user.last_name,
                "referral_code": user.referral_code,
                "status": user.status,
                "current_points": 0 if balance is None else balance.current_points,
                "total_earned": 0 if balance is None else balance.total_earned,
                "total_taps": 0 if balance is None else balance.total_taps,
                "fraud_score": 0 if fraud is None else fraud.score,
                "created_at": user.created_at.isoformat() if user.created_at else None,
            }
        )
    return {"items": items, "total": int(total), "limit": limit, "offset": offset}


@router.get("/users/{user_id}")
def get_user_detail(
    user_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found.")
    balance = db.get(Balance, user_id)
    fraud = db.execute(select(FraudScore).where(FraudScore.user_id == user_id)).scalar_one_or_none()
    txs = (
        db.execute(
            select(Transaction)
            .where(Transaction.user_id == user_id)
            .order_by(Transaction.created_at.desc())
            .limit(50)
        )
        .scalars()
        .all()
    )
    referred = db.execute(select(Referral).where(Referral.referrer_user_id == user_id)).scalars().all()
    as_referred = db.execute(
        select(Referral).where(Referral.referred_user_id == user_id)
    ).scalar_one_or_none()
    return {
        "user": {
            "id": user.id,
            "telegram_id": user.telegram_id,
            "username": user.username,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "referral_code": user.referral_code,
            "status": user.status,
            "referred_by_user_id": user.referred_by_user_id,
            "created_at": user.created_at.isoformat() if user.created_at else None,
            "last_active_at": user.last_active_at.isoformat() if user.last_active_at else None,
        },
        "balance": None
        if balance is None
        else {
            "current_points": balance.current_points,
            "total_earned": balance.total_earned,
            "total_taps": balance.total_taps,
        },
        "fraud_score": None
        if fraud is None
        else {
            "score": fraud.score,
            "risk_level": fraud.risk_level,
            "signals": fraud.signals,
            "requires_manual_review": fraud.requires_manual_review,
        },
        "recent_transactions": [
            {
                "id": tx.id,
                "tx_type": tx.tx_type,
                "amount": tx.amount,
                "balance_after": tx.balance_after,
                "status": tx.status,
                "description": tx.description,
                "created_at": tx.created_at.isoformat() if tx.created_at else None,
            }
            for tx in txs
        ],
        "referrals": {
            "invited": [
                {
                    "id": row.id,
                    "referred_user_id": row.referred_user_id,
                    "status": row.status,
                    "reward_points": row.reward_points,
                    "created_at": row.created_at.isoformat() if row.created_at else None,
                }
                for row in referred
            ],
            "as_referred": None
            if as_referred is None
            else {
                "id": as_referred.id,
                "referrer_user_id": as_referred.referrer_user_id,
                "status": as_referred.status,
            },
        },
    }


@router.post("/users/{user_id}/status")
def update_user_status(
    user_id: int,
    payload: AdminUserStatusRequest,
    request: Request,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found.")
    previous = user.status
    user.status = payload.status
    user.updated_at = _utcnow()
    log_admin_action(
        db,
        admin.id,
        action=f"user_status_{payload.status}",
        target_type="user",
        target_id=user.id,
        details={"from": previous, "to": payload.status, "reason": payload.reason},
        ip_address=client_ip(request),
    )
    db.flush()
    return {"user_id": user.id, "status": user.status, "reason": payload.reason}


def _settings_payload(db: Session) -> dict[str, Any]:
    rows = {row.key: row for row in db.execute(select(SystemSetting)).scalars().all()}
    payload: dict[str, Any] = {}
    for api_name, key in SETTING_API_TO_KEY.items():
        row = rows.get(key)
        payload[api_name] = None if row is None else row.value
    payload["points_per_tap"] = payload.get("tap_reward")
    payload["raw"] = {
        key: {"value": row.value, "description": row.description}
        for key, row in rows.items()
    }
    return payload


@router.get("/settings")
def get_settings_admin(
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    return _settings_payload(db)


@router.patch("/settings")
def patch_settings(
    payload: AdminSettingsPatchRequest,
    request: Request,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    for api_name, key in SETTING_API_TO_KEY.items():
        if api_name not in payload.model_fields_set:
            continue
        updates[key] = getattr(payload, api_name)
    if "points_per_tap" in payload.model_fields_set and payload.points_per_tap is not None:
        updates["tap_reward_points"] = payload.points_per_tap
    if payload.clear_daily_tap_limit:
        updates["daily_tap_limit"] = None
    for key, value in updates.items():
        _validate_setting(key, value)
    if (
        "energy_per_tap" in updates or "max_energy" in updates
    ):
        current = {row.key: row.value for row in db.execute(select(SystemSetting)).scalars().all()}
        max_energy = updates.get("max_energy", current.get("max_energy", 1000))
        per_tap = updates.get("energy_per_tap", current.get("energy_per_tap", 1))
        if isinstance(max_energy, int) and isinstance(per_tap, int) and per_tap > max_energy:
            raise HTTPException(
                status_code=422,
                detail="energy_per_tap cannot be greater than max_energy.",
            )

    if not updates:
        raise HTTPException(status_code=400, detail="No settings were provided.")

    changed: list[dict[str, Any]] = []
    now = _utcnow()
    for key, value in updates.items():
        row = db.get(SystemSetting, key)
        if row is None:
            row = SystemSetting(
                key=key,
                value=value,
                description=f"Updated by admin for {key}.",
                updated_by_admin_id=admin.id,
                updated_at=now,
            )
            db.add(row)
            changed.append({"key": key, "from": None, "to": value})
            continue
        previous = row.value
        row.value = value
        row.updated_by_admin_id = admin.id
        row.updated_at = now
        changed.append({"key": key, "from": previous, "to": value})
    log_admin_action(
        db,
        admin.id,
        action="update_settings",
        target_type="system_settings",
        target_id="batch",
        details={"changes": changed},
        ip_address=client_ip(request),
    )
    db.flush()
    return {"updated": changed, "settings": _settings_payload(db)}


def _task_payload(task: Task) -> dict[str, Any]:
    return {
        "id": task.id,
        "slug": task.slug,
        "title": task.title,
        "description": task.description,
        "category": task.category,
        "reward_points": task.reward_points,
        "is_repeatable_daily": task.is_repeatable_daily,
        "is_active": task.is_active,
        "sort_order": task.sort_order,
    }


@router.get("/tasks")
def list_admin_tasks(
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    tasks = db.execute(select(Task).order_by(Task.sort_order.asc(), Task.id.asc())).scalars().all()
    return {"items": [_task_payload(task) for task in tasks]}


@router.post("/tasks", status_code=201)
def create_admin_task(
    payload: AdminTaskCreateRequest,
    request: Request,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    existing = db.execute(select(Task).where(Task.slug == payload.slug)).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail="A task with this slug already exists.")
    now = _utcnow()
    task = Task(
        slug=payload.slug,
        title=payload.title,
        description=payload.description,
        category=payload.category,
        reward_points=payload.reward_points,
        is_repeatable_daily=payload.is_repeatable_daily,
        is_active=payload.is_active,
        sort_order=payload.sort_order,
        created_at=now,
        updated_at=now,
    )
    db.add(task)
    db.flush()
    log_admin_action(
        db,
        admin.id,
        action="create_task",
        target_type="task",
        target_id=task.id,
        details=_task_payload(task),
        ip_address=client_ip(request),
    )
    return _task_payload(task)


@router.patch("/tasks/{task_id}")
def patch_admin_task(
    task_id: int,
    payload: AdminTaskPatchRequest,
    request: Request,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found.")
    changes: dict[str, Any] = {}
    for field in payload.model_fields_set:
        previous = getattr(task, field)
        value = getattr(payload, field)
        setattr(task, field, value)
        changes[field] = {"from": previous, "to": value}
    task.updated_at = _utcnow()
    log_admin_action(
        db,
        admin.id,
        action="update_task",
        target_type="task",
        target_id=task.id,
        details=changes,
        ip_address=client_ip(request),
    )
    db.flush()
    return _task_payload(task)


def _social_payload(account: SocialAccount) -> dict[str, Any]:
    return {
        "id": account.id,
        "platform": account.platform,
        "account_name": account.account_name,
        "account_url": account.account_url,
        "reward_points": account.reward_points,
        "verification_mode": account.verification_mode,
        "is_enabled": account.is_enabled,
    }


@router.get("/social-accounts")
def list_social_accounts(
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    accounts = db.execute(select(SocialAccount).order_by(SocialAccount.id.asc())).scalars().all()
    return {"items": [_social_payload(account) for account in accounts]}


@router.post("/social-accounts", status_code=201)
def create_social_account(
    payload: AdminSocialAccountUpsertRequest,
    request: Request,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    if not payload.platform:
        raise HTTPException(status_code=400, detail="platform is required.")
    existing = db.execute(
        select(SocialAccount).where(SocialAccount.platform == payload.platform)
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail="This platform already exists.")
    now = _utcnow()
    account = SocialAccount(
        platform=payload.platform,
        account_name=payload.account_name or "KRYVEX Bot",
        account_url=payload.account_url,
        reward_points=1000 if payload.reward_points is None else payload.reward_points,
        verification_mode=payload.verification_mode or "manual_review",
        is_enabled=True if payload.is_enabled is None else payload.is_enabled,
        created_at=now,
        updated_at=now,
    )
    db.add(account)
    db.flush()
    log_admin_action(
        db,
        admin.id,
        action="create_social_account",
        target_type="social_account",
        target_id=account.id,
        details=_social_payload(account),
        ip_address=client_ip(request),
    )
    return _social_payload(account)


@router.patch("/social-accounts/{account_id}")
def patch_social_account(
    account_id: int,
    payload: AdminSocialAccountUpsertRequest,
    request: Request,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    account = db.get(SocialAccount, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="Social account not found.")
    changes: dict[str, Any] = {}
    mapping = {
        "account_name": payload.account_name,
        "account_url": payload.account_url,
        "reward_points": payload.reward_points,
        "verification_mode": payload.verification_mode,
        "is_enabled": payload.is_enabled,
    }
    for field, value in mapping.items():
        if field not in payload.model_fields_set:
            continue
        previous = getattr(account, field)
        setattr(account, field, value)
        changes[field] = {"from": previous, "to": value}
    account.updated_at = _utcnow()
    log_admin_action(
        db,
        admin.id,
        action="update_social_account",
        target_type="social_account",
        target_id=account.id,
        details=changes,
        ip_address=client_ip(request),
    )
    db.flush()
    return _social_payload(account)


@router.get("/social-verifications")
def list_social_verifications(
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    stmt = (
        select(SocialTaskVerification, SocialAccount, User)
        .join(SocialAccount, SocialAccount.id == SocialTaskVerification.social_account_id)
        .join(User, User.id == SocialTaskVerification.user_id)
    )
    if status_filter:
        stmt = stmt.where(SocialTaskVerification.status == status_filter)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(
        stmt.order_by(SocialTaskVerification.submitted_at.desc().nullslast(), SocialTaskVerification.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    items = []
    for verification, account, user in rows:
        items.append(
            {
                "id": verification.id,
                "user_id": user.id,
                "username": user.username,
                "telegram_id": user.telegram_id,
                "platform": account.platform,
                "account_name": account.account_name,
                "status": verification.status,
                "evidence": verification.evidence,
                "submitted_at": verification.submitted_at.isoformat() if verification.submitted_at else None,
                "verified_at": verification.verified_at.isoformat() if verification.verified_at else None,
                "rejection_reason": verification.rejection_reason,
            }
        )
    return {"items": items, "total": int(total), "limit": limit, "offset": offset}


@router.post("/social-verifications/{verification_id}/review")
def review_social_verification(
    verification_id: int,
    payload: AdminSocialReviewRequest,
    request: Request,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    verification = db.get(SocialTaskVerification, verification_id)
    if verification is None:
        raise HTTPException(status_code=404, detail="Verification not found.")
    now = _utcnow()
    previous = verification.status
    if payload.decision == "approve":
        verification.status = "verified"
        verification.verified_at = now
        verification.rejection_reason = None
    else:
        verification.status = "rejected"
        verification.verified_at = None
        verification.rejection_reason = payload.reason or "Rejected by admin."
    verification.reviewed_by_admin_id = admin.id
    verification.reviewed_at = now
    verification.updated_at = now
    log_admin_action(
        db,
        admin.id,
        action=f"social_verification_{payload.decision}",
        target_type="social_task_verification",
        target_id=verification.id,
        details={
            "from": previous,
            "to": verification.status,
            "reason": payload.reason,
            "user_id": verification.user_id,
        },
        ip_address=client_ip(request),
    )
    db.flush()
    return {
        "id": verification.id,
        "status": verification.status,
        "reviewed_by_admin_id": admin.id,
        "reviewed_at": now.isoformat(),
        "verified_at": verification.verified_at.isoformat() if verification.verified_at else None,
        "rejection_reason": verification.rejection_reason,
    }


@router.get("/transactions")
def list_transactions(
    search: str = "",
    tx_type: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    stmt = select(Transaction, User).join(User, User.id == Transaction.user_id)
    if tx_type:
        stmt = stmt.where(Transaction.tx_type == tx_type)
    if search.strip():
        term = f"%{search.strip()}%"
        filters = [
            Transaction.description.ilike(term),
            Transaction.idempotency_key.ilike(term),
            User.username.ilike(term),
        ]
        if search.strip().isdigit():
            filters.append(Transaction.user_id == int(search.strip()))
            filters.append(User.telegram_id == int(search.strip()))
        stmt = stmt.where(or_(*filters))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(
        stmt.order_by(Transaction.created_at.desc()).limit(limit).offset(offset)
    ).all()
    items = [
        {
            "id": tx.id,
            "user_id": tx.user_id,
            "username": user.username,
            "tx_type": tx.tx_type,
            "amount": tx.amount,
            "balance_after": tx.balance_after,
            "status": tx.status,
            "description": tx.description,
            "created_at": tx.created_at.isoformat() if tx.created_at else None,
        }
        for tx, user in rows
    ]
    return {"items": items, "total": int(total), "limit": limit, "offset": offset}


@router.get("/transactions/export")
def export_transactions(
    search: str = "",
    tx_type: str | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> Response:
    stmt = select(Transaction, User).join(User, User.id == Transaction.user_id)
    if tx_type:
        stmt = stmt.where(Transaction.tx_type == tx_type)
    if search.strip():
        term = f"%{search.strip()}%"
        filters = [
            Transaction.description.ilike(term),
            Transaction.idempotency_key.ilike(term),
            User.username.ilike(term),
        ]
        if search.strip().isdigit():
            filters.append(Transaction.user_id == int(search.strip()))
        stmt = stmt.where(or_(*filters))
    rows = db.execute(stmt.order_by(Transaction.id.asc())).all()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "id",
            "user_id",
            "telegram_id",
            "username",
            "tx_type",
            "amount",
            "balance_after",
            "status",
            "description",
            "idempotency_key",
            "created_at",
        ]
    )
    for tx, user in rows:
        writer.writerow(
            [
                tx.id,
                tx.user_id,
                user.telegram_id,
                user.username or "",
                tx.tx_type,
                tx.amount,
                tx.balance_after,
                tx.status,
                tx.description,
                tx.idempotency_key,
                tx.created_at.isoformat() if tx.created_at else "",
            ]
        )
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="kryvex-transactions.csv"'},
    )


@router.get("/fraud-accounts")
def list_fraud_accounts(
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    rows = db.execute(
        select(FraudScore, User)
        .join(User, User.id == FraudScore.user_id)
        .where(or_(FraudScore.score > 0, FraudScore.requires_manual_review.is_(True)))
        .order_by(FraudScore.score.desc(), User.id.asc())
    ).all()
    items = [
        {
            "user_id": user.id,
            "telegram_id": user.telegram_id,
            "username": user.username,
            "status": user.status,
            "score": fraud.score,
            "risk_level": fraud.risk_level,
            "requires_manual_review": fraud.requires_manual_review,
            "signals": fraud.signals,
            "updated_at": fraud.updated_at.isoformat() if fraud.updated_at else None,
        }
        for fraud, user in rows
    ]
    return {"items": items, "total": len(items)}


@router.get("/audit-logs")
def list_audit_logs(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    total = _count(db, select(func.count()).select_from(AdminAuditLog))
    rows = (
        db.execute(
            select(AdminAuditLog, AdminUser)
            .join(AdminUser, AdminUser.id == AdminAuditLog.admin_user_id)
            .order_by(AdminAuditLog.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        .all()
    )
    items = [
        {
            "id": row.id,
            "admin_user_id": row.admin_user_id,
            "admin_username": admin_user.username,
            "action": row.action,
            "target_type": row.target_type,
            "target_id": row.target_id,
            "details": row.details,
            "ip_address": row.ip_address,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row, admin_user in rows
    ]
    return {"items": items, "total": total, "limit": limit, "offset": offset}
