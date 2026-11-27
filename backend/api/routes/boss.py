"""Player-facing Boss Battle endpoints (Telegram-authenticated JWT required)."""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session

from backend.api.deps import get_current_user, get_db
from backend.db.models import Boss, BossImage, User
from backend.services import boss as boss_service
from backend.services.boss import BossError

router = APIRouter(prefix="/boss", tags=["boss"])

IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9_.:\-]{8,100}$")


class BossAttackRequest(BaseModel):
    # Damage, energy, user ids and client timestamps are never accepted:
    # unknown fields are silently dropped and everything is computed server-side.
    model_config = ConfigDict(extra="ignore")

    idempotency_key: str = Field(..., min_length=8, max_length=100)


def _error_response(db: Session, exc: BossError) -> JSONResponse:
    if exc.persist:
        db.commit()
    else:
        db.rollback()
    headers = {}
    if exc.retry_after_seconds:
        headers["Retry-After"] = str(exc.retry_after_seconds)
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail()}, headers=headers)


def _db_unavailable(db: Session) -> JSONResponse:
    db.rollback()
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={
            "detail": {
                "code": "database_unavailable",
                "message": "The battle server is temporarily unavailable. Nothing was charged; please try again.",
            }
        },
        headers={"Retry-After": "2"},
    )


@router.get("/current")
def get_current_battle(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    boss_service.sync_boss_lifecycle(db)
    boss = boss_service.current_boss(db)
    now = boss_service.utcnow()
    if boss is None:
        return {
            "boss": None,
            "player": None,
            "leaderboard": [],
            "reward_rules": None,
            "my_rewards": [],
            "server_time": now.isoformat(),
            "message": "No Boss battle is scheduled right now. Check back soon!",
        }
    view = boss_service.battle_view(db, boss, current_user.id, now)
    next_up = db.execute(
        select(Boss)
        .where(Boss.status == "upcoming", Boss.id != boss.id)
        .order_by(Boss.start_time.asc())
        .limit(1)
    ).scalar_one_or_none()
    view["next_boss"] = boss_service.boss_public(next_up, now) if next_up else None
    return view


@router.post("/attack")
def attack_current_boss(
    payload: BossAttackRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
):
    return _attack(db, current_user, payload, None)


@router.post("/{boss_id}/attack")
def attack_boss(
    boss_id: int,
    payload: BossAttackRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
):
    return _attack(db, current_user, payload, boss_id)


def _attack(db: Session, user: User, payload: BossAttackRequest, boss_id: int | None):
    key = payload.idempotency_key.strip()
    if not IDEMPOTENCY_RE.match(key):
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_idempotency_key", "message": "idempotency_key is invalid."},
        )
    try:
        result = boss_service.perform_attack(db, user_id=user.id, idempotency_key=key, boss_id=boss_id)
        db.commit()
    except BossError as exc:
        return _error_response(db, exc)
    except (OperationalError, DBAPIError):
        return _db_unavailable(db)

    view = boss_service.battle_view(db, result.boss, user.id, result.now)
    attack = result.attack
    view["attack"] = {
        "id": attack.id,
        "idempotent": result.idempotent,
        "damage_dealt": int(attack.damage_dealt),
        "boss_hp_before": int(attack.boss_hp_before),
        "boss_hp_after": int(attack.boss_hp_after),
        "energy_spent": 0 if result.idempotent else int(attack.energy_spent),
        "is_killing_blow": bool(attack.is_killing_blow),
        "created_at": boss_service.as_aware(attack.created_at).isoformat(),
    }
    if result.rewards is not None:
        view["reward_distribution"] = result.rewards
    return view


@router.get("/history")
def boss_history(
    limit: int = Query(default=10, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    boss_service.sync_boss_lifecycle(db)
    now = boss_service.utcnow()
    bosses = db.execute(
        select(Boss)
        .where(Boss.status.in_(boss_service.ENDED_STATUSES))
        .order_by(func.coalesce(Boss.defeated_at, Boss.expired_at, Boss.stopped_at, Boss.end_time).desc())
        .limit(limit)
    ).scalars().all()
    items = []
    for row in bosses:
        item = boss_service.boss_public(row, now)
        top = boss_service.leaderboard(db, row.id, limit=3)
        item["top_players"] = top
        item["my_rewards"] = boss_service.user_rewards(db, row.id, current_user.id)
        items.append(item)
    return {"items": items}


@router.get("/{boss_id}/leaderboard")
def boss_leaderboard(
    boss_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    boss_service.sync_boss_lifecycle(db)
    boss = db.get(Boss, boss_id)
    if boss is None:
        raise HTTPException(status_code=404, detail={"code": "boss_not_found", "message": "Boss not found."})
    now = boss_service.utcnow()
    player = boss_service.player_state(db, boss, current_user.id, now)
    return {
        "boss_id": boss.id,
        "status": boss.status,
        "total_participants": int(boss.total_participants),
        "total_damage": int(boss.total_damage),
        "entries": boss_service.leaderboard(db, boss.id),
        "me": {
            "rank": player["rank"],
            "total_damage": player["total_damage"],
            "attack_count": player["attack_count"],
            "display_name": boss_service.display_name(
                current_user.id, current_user.username, current_user.first_name
            ),
        },
    }


@router.get("/{boss_id}/rewards")
def my_boss_rewards(
    boss_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    boss = db.get(Boss, boss_id)
    if boss is None:
        raise HTTPException(status_code=404, detail={"code": "boss_not_found", "message": "Boss not found."})
    return {
        "boss_id": boss.id,
        "status": boss.status,
        "reward_rules": boss_service.reward_rules(boss),
        "my_rewards": boss_service.user_rewards(db, boss.id, current_user.id),
    }


@router.post("/{boss_id}/rewards/claim")
def claim_boss_rewards(
    boss_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
):
    """Idempotent: rewards are auto-paid on defeat; this only completes any of
    THIS player's pending/failed rows and never pays a reward twice."""
    try:
        result = boss_service.distribute_rewards(
            db, boss_id, actor_type="player", actor_id=current_user.id, only_user_id=current_user.id
        )
        db.commit()
    except BossError as exc:
        return _error_response(db, exc)
    except (OperationalError, DBAPIError):
        return _db_unavailable(db)
    rewards = boss_service.user_rewards(db, boss_id, current_user.id)
    return {
        "boss_id": boss_id,
        "credited_now": result["credited_now"],
        "already_credited": result["credited_now"] == 0,
        "my_rewards": rewards,
        "total_credited": sum(r["amount"] for r in rewards if r["status"] == "credited"),
    }


@router.get("/images/{image_id}", include_in_schema=False)
def get_boss_image(image_id: int, db: Session = Depends(get_db, scope="function")) -> Response:
    """Serve an admin-uploaded Boss image (validated raster formats only)."""
    image = db.get(BossImage, image_id)
    if image is None:
        raise HTTPException(status_code=404, detail="Image not found.")
    return Response(
        content=bytes(image.data),
        media_type=image.content_type,
        headers={
            "Cache-Control": "public, max-age=86400, immutable",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'",
        },
    )
