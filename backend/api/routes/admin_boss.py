"""Admin Boss Battle management (admin JWT required; every change is audited).

There is no public admin endpoint: every route depends on ``get_current_admin``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.api.deps import get_db
from backend.core.admin_auth import client_ip, get_current_admin, log_admin_action
from backend.db.models import (
    AdminUser,
    Boss,
    BossAttack,
    BossEventHistory,
    BossImage,
    BossParticipant,
    BossRewardDistribution,
    User,
)
from backend.services import boss as boss_service
from backend.services.boss import BossError, PRESET_BOSS_IMAGES

router = APIRouter(prefix="/admin/bosses", tags=["admin-boss"])

MAX_IMAGE_BYTES = 1_000_000
IMAGE_URL_RE = re.compile(r"^(/assets/[a-z0-9\-/]+\.(svg|png|jpg|jpeg|webp)|/api/v1/boss/images/\d+)$")
MAX_HP = 1_000_000_000_000
MAX_REWARD = 100_000_000

ENERGY_FIELDS = ("max_attack_energy", "energy_per_attack", "energy_regen_seconds")
REWARD_FIELDS = (
    "participation_reward",
    "min_damage_for_participation",
    "rank_1_reward",
    "rank_2_reward",
    "rank_3_reward",
    "rank_4_to_10_reward",
)
RULE_FIELDS = ("attack_damage_min", "attack_damage_max", "attack_cooldown_seconds", *ENERGY_FIELDS)
COSMETIC_FIELDS = ("name", "description", "image_url")


class BossRules(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attack_damage_min: int | None = Field(default=None, ge=1, le=1_000_000)
    attack_damage_max: int | None = Field(default=None, ge=1, le=1_000_000)
    max_attack_energy: int | None = Field(default=None, ge=1, le=100_000)
    energy_per_attack: int | None = Field(default=None, ge=1, le=100_000)
    energy_regen_seconds: int | None = Field(default=None, ge=1, le=86_400)
    attack_cooldown_seconds: int | None = Field(default=None, ge=0, le=3_600)
    participation_reward: int | None = Field(default=None, ge=0, le=MAX_REWARD)
    min_damage_for_participation: int | None = Field(default=None, ge=1, le=MAX_HP)
    rank_1_reward: int | None = Field(default=None, ge=0, le=MAX_REWARD)
    rank_2_reward: int | None = Field(default=None, ge=0, le=MAX_REWARD)
    rank_3_reward: int | None = Field(default=None, ge=0, le=MAX_REWARD)
    rank_4_to_10_reward: int | None = Field(default=None, ge=0, le=MAX_REWARD)


class BossCreateRequest(BossRules):
    name: str = Field(..., min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    image_url: str | None = Field(default=None, max_length=200)
    total_hp: int = Field(..., ge=1, le=MAX_HP)
    start_now: bool = False
    start_time: datetime | None = None
    duration_hours: float | None = Field(default=None, gt=0, le=720)
    end_time: datetime | None = None


class BossPatchRequest(BossRules):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    image_url: str | None = Field(default=None, max_length=200)
    total_hp: int | None = Field(default=None, ge=1, le=MAX_HP)
    start_time: datetime | None = None
    end_time: datetime | None = None
    duration_hours: float | None = Field(default=None, gt=0, le=720)


class BossImageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preset: str | None = Field(default=None, max_length=40)
    data_base64: str | None = Field(default=None, max_length=1_400_000)
    filename: str | None = Field(default=None, max_length=120)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _boss_or_404(db: Session, boss_id: int, *, lock: bool = False) -> Boss:
    boss = boss_service.lock_boss(db, boss_id) if lock else db.get(Boss, boss_id)
    if boss is None:
        raise HTTPException(status_code=404, detail={"code": "boss_not_found", "message": "Boss not found."})
    return boss


def _conflict(code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"code": code, "message": message})


def _invalid(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail={"code": "invalid_boss_settings", "message": message})


def _validate_image_url(url: str | None) -> str | None:
    if url is None:
        return None
    url = url.strip()
    if not IMAGE_URL_RE.match(url) or ".." in url:
        raise _invalid("image_url must be a bundled /assets/... image or an uploaded /api/v1/boss/images/{id}.")
    return url


def _validate_rules(values: dict[str, Any]) -> None:
    if values["attack_damage_max"] < values["attack_damage_min"]:
        raise _invalid("attack_damage_max must be greater than or equal to attack_damage_min.")
    if values["energy_per_attack"] > values["max_attack_energy"]:
        raise _invalid("energy_per_attack cannot exceed max_attack_energy.")


def _active_boss_id(db: Session, exclude: int | None = None) -> int | None:
    stmt = select(Boss.id).where(Boss.status == "active")
    if exclude is not None:
        stmt = stmt.where(Boss.id != exclude)
    return db.execute(stmt.limit(1)).scalar_one_or_none()


def _admin_boss_payload(db: Session, boss: Boss, now: datetime) -> dict[str, Any]:
    data = boss_service.boss_public(boss, now)
    data.update(boss_service.reward_rules(boss))
    data["reward_status"] = boss_service.reward_summary(db, boss.id)
    data["created_at"] = boss_service._iso(boss.created_at)
    data["updated_at"] = boss_service._iso(boss.updated_at)
    return data


def _snapshot(boss: Boss) -> dict[str, Any]:
    fields = (*COSMETIC_FIELDS, "total_hp", "current_hp", "status", *RULE_FIELDS, *REWARD_FIELDS)
    out: dict[str, Any] = {name: getattr(boss, name) for name in fields}
    out["start_time"] = boss_service._iso(boss.start_time)
    out["end_time"] = boss_service._iso(boss.end_time)
    return out


@router.get("")
def list_bosses(
    limit: int = Query(default=50, ge=1, le=200),
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    boss_service.sync_boss_lifecycle(db)
    now = boss_service.utcnow()
    rows = db.execute(select(Boss).order_by(Boss.id.desc()).limit(limit)).scalars().all()
    return {
        "items": [_admin_boss_payload(db, row, now) for row in rows],
        "presets": [{"key": k, **v} for k, v in PRESET_BOSS_IMAGES.items()],
        "active_boss_id": _active_boss_id(db),
    }


@router.get("/presets")
def list_presets(_admin: AdminUser = Depends(get_current_admin)) -> dict:
    return {"items": [{"key": k, **v} for k, v in PRESET_BOSS_IMAGES.items()]}


@router.post("", status_code=201)
def create_boss(
    payload: BossCreateRequest,
    request: Request,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    boss_service.sync_boss_lifecycle(db)
    now = boss_service.utcnow()
    start = now if payload.start_now else (_aware(payload.start_time) or now)
    if payload.end_time is not None:
        end = _aware(payload.end_time)
    else:
        end = start + timedelta(hours=payload.duration_hours or 24)
    if end <= start:
        raise _invalid("end_time must be after start_time.")
    if end <= now:
        raise _invalid("The battle must end in the future.")

    defaults = {
        "attack_damage_min": 10,
        "attack_damage_max": 25,
        "max_attack_energy": 100,
        "energy_per_attack": 1,
        "energy_regen_seconds": 60,
        "attack_cooldown_seconds": 2,
        "participation_reward": 500,
        "min_damage_for_participation": 1,
        "rank_1_reward": 10_000,
        "rank_2_reward": 5_000,
        "rank_3_reward": 2_500,
        "rank_4_to_10_reward": 1_000,
    }
    values = {key: (getattr(payload, key) if getattr(payload, key) is not None else default) for key, default in defaults.items()}
    _validate_rules(values)

    if payload.start_now and _active_boss_id(db) is not None:
        raise _conflict(
            "boss_already_active",
            "Another Boss is already active. Stop it or create this Boss as upcoming.",
        )
    boss = Boss(
        name=payload.name.strip(),
        description=(payload.description or "").strip() or None,
        image_url=_validate_image_url(payload.image_url) or boss_service.DEFAULT_BOSS_IMAGE,
        total_hp=payload.total_hp,
        current_hp=payload.total_hp,
        status="active" if payload.start_now else "upcoming",
        start_time=start,
        end_time=end,
        created_by_admin_id=admin.id,
        **values,
    )
    try:
        with db.begin_nested():
            db.add(boss)
            db.flush()
    except IntegrityError as exc:
        raise _conflict("boss_already_active", "Another Boss is already active.") from exc
    boss_service.log_event(db, boss.id, "created", "admin", admin.id, {"status": boss.status})
    if boss.status == "active":
        boss_service.log_event(db, boss.id, "started", "admin", admin.id, {"trigger": "start_now"})
    log_admin_action(
        db, admin.id, "boss.create", "boss", boss.id, _snapshot(boss) | {"start_time": start.isoformat()}, client_ip(request)
    )
    # A scheduled Boss whose start time has passed activates now if no Boss is active.
    boss_service.sync_boss_lifecycle(db)
    db.refresh(boss)
    return _admin_boss_payload(db, boss, boss_service.utcnow())


@router.get("/{boss_id}")
def get_boss(
    boss_id: int,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    boss_service.sync_boss_lifecycle(db)
    boss = _boss_or_404(db, boss_id)
    now = boss_service.utcnow()
    data = _admin_boss_payload(db, boss, now)
    events = db.execute(
        select(BossEventHistory)
        .where(BossEventHistory.boss_id == boss.id)
        .order_by(BossEventHistory.id.desc())
        .limit(50)
    ).scalars().all()
    data["events"] = [
        {
            "event_type": e.event_type,
            "actor_type": e.actor_type,
            "actor_id": e.actor_id,
            "details": e.details_json,
            "created_at": boss_service._iso(e.created_at),
        }
        for e in events
    ]
    return data


@router.patch("/{boss_id}")
def patch_boss(
    boss_id: int,
    payload: BossPatchRequest,
    request: Request,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    boss_service.sync_boss_lifecycle(db)
    boss = _boss_or_404(db, boss_id, lock=True)
    now = boss_service.utcnow()
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise _invalid("No changes were provided.")
    before = _snapshot(boss)

    ended = boss.status in boss_service.ENDED_STATUSES
    if ended and set(changes) - set(COSMETIC_FIELDS):
        raise _conflict(
            "boss_ended",
            "This battle has ended; only name, description and image can be edited.",
        )

    if "image_url" in changes:
        changes["image_url"] = _validate_image_url(changes["image_url"]) or boss_service.DEFAULT_BOSS_IMAGE
    if "name" in changes and changes["name"] is not None:
        changes["name"] = changes["name"].strip()
        if not changes["name"]:
            raise _invalid("name cannot be empty.")
    if "description" in changes:
        changes["description"] = (changes["description"] or "").strip() or None

    for key in (*RULE_FIELDS, *REWARD_FIELDS, "total_hp", "name"):
        if key in changes and changes[key] is None:
            raise _invalid(f"{key} cannot be empty.")

    merged = {key: changes.get(key, getattr(boss, key)) for key in RULE_FIELDS}
    _validate_rules(merged)

    # --- schedule ---------------------------------------------------------
    start = _aware(boss.start_time)
    end = _aware(boss.end_time)
    if "start_time" in changes:
        if boss.status != "upcoming":
            raise _conflict("boss_already_started", "start_time can only be changed before the battle starts.")
        start = _aware(changes["start_time"])
    if "end_time" in changes and changes["end_time"] is not None:
        end = _aware(changes["end_time"])
    elif changes.get("duration_hours"):
        end = start + timedelta(hours=float(changes["duration_hours"]))
    if end <= start:
        raise _invalid("end_time must be after start_time.")
    if boss.status in ("active", "upcoming") and end <= now:
        raise _invalid("end_time must be in the future for a scheduled or active battle.")

    # --- HP ---------------------------------------------------------------
    if "total_hp" in changes:
        new_total = int(changes["total_hp"])
        if boss.status == "upcoming":
            boss.current_hp = new_total
        else:
            if new_total <= int(boss.total_damage):
                raise _invalid(
                    "total_hp must be greater than the damage already dealt "
                    f"({int(boss.total_damage):,}); stop the battle instead."
                )
            boss.current_hp = new_total - int(boss.total_damage)
        boss.total_hp = new_total

    # --- energy rules: bank regeneration under the old rules first ---------
    energy_changed = any(k in changes and changes[k] != getattr(boss, k) for k in ENERGY_FIELDS)
    if energy_changed:
        boss_service.settle_participants_energy(db, boss, now)

    for key in (*COSMETIC_FIELDS, *RULE_FIELDS, *REWARD_FIELDS):
        if key in changes:
            setattr(boss, key, changes[key])
    boss.start_time = start
    boss.end_time = end
    boss.updated_at = now
    db.flush()
    if energy_changed:
        boss_service.clamp_participants_energy(db, boss, now)

    after = _snapshot(boss)
    diff = {k: {"from": before[k], "to": after[k]} for k in after if before.get(k) != after[k]}
    boss_service.log_event(db, boss.id, "edited", "admin", admin.id, {"changes": diff})
    log_admin_action(db, admin.id, "boss.update", "boss", boss.id, {"changes": diff}, client_ip(request))
    boss_service.sync_boss_lifecycle(db)
    db.refresh(boss)
    return _admin_boss_payload(db, boss, boss_service.utcnow())


@router.post("/{boss_id}/start")
def start_boss(
    boss_id: int,
    request: Request,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    boss_service.sync_boss_lifecycle(db)
    boss = _boss_or_404(db, boss_id, lock=True)
    now = boss_service.utcnow()
    if boss.status == "active":
        raise _conflict("boss_already_active", "This Boss is already active.")
    if boss.status != "upcoming":
        raise _conflict("boss_ended", f"A {boss.status} Boss cannot be restarted.")
    if _active_boss_id(db, exclude=boss.id) is not None:
        raise _conflict("boss_already_active", "Another Boss is already active. Stop it first.")
    if _aware(boss.end_time) <= now:
        raise _invalid("The battle end time has already passed; edit end_time first.")
    try:
        with db.begin_nested():
            if _aware(boss.start_time) > now:
                boss.start_time = now
            boss.status = "active"
            boss.updated_at = now
            db.flush()
    except IntegrityError as exc:
        raise _conflict("boss_already_active", "Another Boss is already active.") from exc
    boss_service.log_event(db, boss.id, "started", "admin", admin.id, {"trigger": "admin_start"})
    log_admin_action(db, admin.id, "boss.start", "boss", boss.id, {"start_time": boss_service._iso(boss.start_time)}, client_ip(request))
    return _admin_boss_payload(db, boss, now)


@router.post("/{boss_id}/stop")
def stop_boss(
    boss_id: int,
    request: Request,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    boss_service.sync_boss_lifecycle(db)
    boss = _boss_or_404(db, boss_id, lock=True)
    now = boss_service.utcnow()
    if boss.status not in ("active", "upcoming"):
        raise _conflict("boss_ended", f"This Boss is already {boss.status}.")
    previous = boss.status
    boss.status = "stopped"
    boss.stopped_at = now
    boss.updated_at = now
    db.flush()
    boss_service.log_event(
        db, boss.id, "stopped", "admin", admin.id,
        {"previous_status": previous, "current_hp": int(boss.current_hp), "rewards": "not distributed (stopped)"},
    )
    log_admin_action(db, admin.id, "boss.stop", "boss", boss.id, {"previous_status": previous}, client_ip(request))
    return _admin_boss_payload(db, boss, now)


def _sniff_image(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


@router.post("/{boss_id}/image")
def set_boss_image(
    boss_id: int,
    payload: BossImageRequest,
    request: Request,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    boss = _boss_or_404(db, boss_id, lock=True)
    details: dict[str, Any]
    if payload.preset:
        preset = PRESET_BOSS_IMAGES.get(payload.preset)
        if preset is None:
            raise _invalid("Unknown preset image.")
        url = preset["url"]
        details = {"preset": payload.preset}
    elif payload.data_base64:
        raw = payload.data_base64.strip()
        if raw.startswith("data:"):
            raw = raw.split(",", 1)[-1]
        try:
            data = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise _invalid("Image data is not valid base64.") from exc
        if not data or len(data) > MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail={"code": "image_too_large", "message": "Image must be 1 MB or smaller."})
        content_type = _sniff_image(data)
        if content_type is None:
            raise HTTPException(
                status_code=415,
                detail={"code": "unsupported_image", "message": "Only PNG, JPEG, WEBP or GIF images are allowed."},
            )
        digest = hashlib.sha256(data).hexdigest()
        image = db.execute(select(BossImage).where(BossImage.sha256 == digest)).scalar_one_or_none()
        if image is None:
            image = BossImage(
                content_type=content_type,
                size_bytes=len(data),
                sha256=digest,
                data=data,
                uploaded_by_admin_id=admin.id,
            )
            db.add(image)
            db.flush()
        url = f"/api/v1/boss/images/{image.id}"
        details = {"image_id": image.id, "content_type": content_type, "size_bytes": len(data), "sha256": digest}
    else:
        raise _invalid("Provide either preset or data_base64.")

    previous = boss.image_url
    boss.image_url = url
    boss.updated_at = boss_service.utcnow()
    db.flush()
    boss_service.log_event(db, boss.id, "edited", "admin", admin.id, {"image_url": {"from": previous, "to": url}})
    log_admin_action(db, admin.id, "boss.image", "boss", boss.id, {**details, "image_url": url}, client_ip(request))
    return {"boss_id": boss.id, "image_url": url, **details}


@router.get("/{boss_id}/participants")
def boss_participants(
    boss_id: int,
    limit: int = Query(default=100, ge=1, le=500),
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    boss = _boss_or_404(db, boss_id)
    rows = db.execute(
        select(BossParticipant, User.username, User.first_name, User.telegram_id)
        .join(User, User.id == BossParticipant.user_id)
        .where(BossParticipant.boss_id == boss.id)
        .order_by(
            BossParticipant.total_damage.desc(),
            BossParticipant.first_attack_at.asc().nulls_last(),
            BossParticipant.user_id.asc(),
        )
        .limit(limit)
    ).all()
    items = []
    for index, (p, username, first_name, telegram_id) in enumerate(rows, start=1):
        items.append(
            {
                "rank": index if int(p.total_damage) > 0 else None,
                "user_id": p.user_id,
                "telegram_id": telegram_id,
                "display_name": boss_service.display_name(p.user_id, username, first_name),
                "total_damage": int(p.total_damage),
                "attack_count": int(p.attack_count),
                "current_energy": int(p.current_energy),
                "first_attack_at": boss_service._iso(p.first_attack_at),
                "last_attack_at": boss_service._iso(p.last_attack_at),
            }
        )
    return {"boss_id": boss.id, "total_participants": int(boss.total_participants), "items": items}


@router.get("/{boss_id}/attacks")
def boss_attacks(
    boss_id: int,
    limit: int = Query(default=100, ge=1, le=500),
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    boss = _boss_or_404(db, boss_id)
    rows = db.execute(
        select(BossAttack, User.username, User.first_name)
        .join(User, User.id == BossAttack.user_id)
        .where(BossAttack.boss_id == boss.id)
        .order_by(BossAttack.id.desc())
        .limit(limit)
    ).all()
    return {
        "boss_id": boss.id,
        "total_attacks": int(boss.total_attacks),
        "items": [
            {
                "id": a.id,
                "user_id": a.user_id,
                "display_name": boss_service.display_name(a.user_id, username, first_name),
                "damage_dealt": int(a.damage_dealt),
                "boss_hp_before": int(a.boss_hp_before),
                "boss_hp_after": int(a.boss_hp_after),
                "energy_spent": int(a.energy_spent),
                "is_killing_blow": bool(a.is_killing_blow),
                "created_at": boss_service._iso(a.created_at),
            }
            for a, username, first_name in rows
        ],
    }


@router.get("/{boss_id}/rewards")
def boss_rewards(
    boss_id: int,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    boss = _boss_or_404(db, boss_id)
    rows = db.execute(
        select(BossRewardDistribution, User.username, User.first_name)
        .join(User, User.id == BossRewardDistribution.user_id)
        .where(BossRewardDistribution.boss_id == boss.id)
        .order_by(BossRewardDistribution.id.asc())
    ).all()
    return {
        "boss_id": boss.id,
        "status": boss.status,
        "rewards_distributed_at": boss_service._iso(boss.rewards_distributed_at),
        "summary": boss_service.reward_summary(db, boss.id),
        "items": [
            {
                "id": r.id,
                "user_id": r.user_id,
                "display_name": boss_service.display_name(r.user_id, username, first_name),
                "reward_type": r.reward_type,
                "rank_position": r.rank_position,
                "amount": int(r.amount),
                "status": r.status,
                "attempts": int(r.attempts),
                "transaction_id": r.transaction_id,
                "error_message": r.error_message,
                "credited_at": boss_service._iso(r.credited_at),
            }
            for r, username, first_name in rows
        ],
    }


@router.post("/{boss_id}/rewards/retry")
def retry_boss_rewards(
    boss_id: int,
    request: Request,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    _boss_or_404(db, boss_id)
    try:
        result = boss_service.distribute_rewards(db, boss_id, actor_type="admin", actor_id=admin.id)
    except BossError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail()) from exc
    log_admin_action(db, admin.id, "boss.rewards_retry", "boss", boss_id, result, client_ip(request))
    return result
