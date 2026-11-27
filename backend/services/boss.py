"""Global multiplayer Boss Battle service.

Every rule is enforced on the server using server UTC time only:

* Lifecycle: ``upcoming -> active -> defeated | expired | stopped``. At most one
  Boss is ``active`` (service check + partial unique index
  ``uq_bosses_single_active``).
* Attacks lock the Boss row first and the participant row second (a fixed lock
  order, so concurrent attacks cannot deadlock), then validate the idempotency
  key, battle state, attack energy (timestamp regeneration), cooldown and a
  per-minute cap before computing damage on the server. Damage is clamped to
  the remaining HP, so HP never goes negative and exactly one attack can be the
  killing blow (also enforced by ``uq_boss_attacks_single_killing_blow``).
* Rewards are paid only for ``defeated`` Bosses. One
  ``boss_reward_distributions`` row exists per (boss, user, reward_type)
  (UNIQUE) and each credit goes through the immutable ``transactions`` ledger
  with a deterministic idempotency key, inside its own savepoint. Retrying
  only touches ``pending``/``failed`` rows, so nobody is ever paid twice.
"""

from __future__ import annotations

import math
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.db.ledger import credit_user_points
from backend.db.models import (
    Boss,
    BossAttack,
    BossEventHistory,
    BossParticipant,
    BossRewardDistribution,
    User,
)
from backend.services.energy import EnergyState, compute_energy
from backend.services.fraud import record_rate_violation

DEFAULT_BOSS_IMAGE = "/assets/kryvex-boss.svg"
PRESET_BOSS_IMAGES: dict[str, dict[str, str]] = {
    "kryvex-boss": {"name": "KRYVEX Warlord", "url": "/assets/kryvex-boss.svg"},
    "cyber-golem": {"name": "Cyber Golem", "url": "/assets/bosses/cyber-golem.svg"},
    "shadow-hydra": {"name": "Shadow Hydra", "url": "/assets/bosses/shadow-hydra.svg"},
    "void-titan": {"name": "Void Titan", "url": "/assets/bosses/void-titan.svg"},
}
REWARD_DISCLAIMER = (
    "Boss rewards are off-chain KRYVEX in-app game points. They are not "
    "cryptocurrency and have no guaranteed cash value."
)
# Hard ceiling that applies even if an admin sets the cooldown to 0.
MAX_ATTACKS_PER_MINUTE = 120
LEADERBOARD_SIZE = 10
ENDED_STATUSES = ("defeated", "expired", "stopped")

# Test-only fault injection hooks (never set in production code paths).
_attack_fault_hook: Callable[[Boss, BossParticipant], None] | None = None
_reward_fault_hook: Callable[[BossRewardDistribution], None] | None = None


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class BossError(Exception):
    """A rejected Boss request with an HTTP status and a stable error code."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        extra: dict[str, Any] | None = None,
        retry_after_seconds: int | None = None,
        persist: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra or {}
        self.retry_after_seconds = retry_after_seconds
        # When True the caller must COMMIT (e.g. an auto-expiry or regenerated
        # energy) before returning the error.
        self.persist = persist

    def detail(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, **self.extra}


# ---------------------------------------------------------------------------
# Display helpers
# ---------------------------------------------------------------------------


def display_name(user_id: int, username: str | None, first_name: str | None) -> str:
    """Safe public label: @username, else first name, else ``Player #ID``."""
    name = (username or "").strip()
    if name and name.lower() not in {"none", "null", "undefined"}:
        return f"@{name}"
    first = (first_name or "").strip()
    if first and first.lower() not in {"none", "null", "undefined"}:
        return first[:40]
    return f"Player #{user_id}"


def log_event(
    db: Session,
    boss_id: int,
    event_type: str,
    actor_type: str = "system",
    actor_id: int | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    db.add(
        BossEventHistory(
            boss_id=boss_id,
            event_type=event_type,
            actor_type=actor_type,
            actor_id=actor_id,
            details_json=details or {},
        )
    )
    db.flush()


# ---------------------------------------------------------------------------
# Locking & lifecycle
# ---------------------------------------------------------------------------


def lock_boss(db: Session, boss_id: int) -> Boss | None:
    return db.execute(
        select(Boss)
        .where(Boss.id == boss_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _expire_locked(db: Session, boss: Boss, now: datetime) -> bool:
    """Expire a locked Boss whose timer ran out with HP left. No rewards."""
    if boss.status in ("active", "upcoming") and as_aware(boss.end_time) <= now and boss.current_hp > 0:
        previous = boss.status
        boss.status = "expired"
        boss.expired_at = now
        boss.updated_at = now
        db.flush()
        log_event(
            db,
            boss.id,
            "expired",
            details={
                "previous_status": previous,
                "current_hp": int(boss.current_hp),
                "total_damage": int(boss.total_damage),
                "rewards": "not distributed (boss was not defeated)",
            },
        )
        return True
    return False


def sync_boss_lifecycle(db: Session, now: datetime | None = None) -> None:
    """Apply time-based transitions using server UTC time only."""
    now = now or utcnow()
    due_ids = db.execute(
        select(Boss.id).where(
            Boss.status.in_(("active", "upcoming")),
            Boss.end_time <= now,
            Boss.current_hp > 0,
        )
    ).scalars().all()
    for boss_id in due_ids:
        boss = lock_boss(db, boss_id)
        if boss is not None:
            _expire_locked(db, boss, utcnow())

    active_exists = db.execute(
        select(Boss.id).where(Boss.status == "active").limit(1)
    ).scalar_one_or_none()
    if active_exists is not None:
        return
    candidate_id = db.execute(
        select(Boss.id)
        .where(Boss.status == "upcoming", Boss.start_time <= now, Boss.end_time > now)
        .order_by(Boss.start_time.asc(), Boss.id.asc())
        .limit(1)
    ).scalar_one_or_none()
    if candidate_id is None:
        return
    try:
        with db.begin_nested():
            boss = db.execute(
                select(Boss)
                .where(Boss.id == candidate_id)
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if boss is None or boss.status != "upcoming":
                return
            boss.status = "active"
            boss.updated_at = now
            db.flush()
            log_event(db, boss.id, "started", details={"trigger": "scheduled_start_time"})
    except IntegrityError:
        # Another request activated a Boss first (uq_bosses_single_active).
        return


def current_boss(db: Session) -> Boss | None:
    """Active Boss, else the next upcoming one, else the most recent ended one."""
    boss = db.execute(select(Boss).where(Boss.status == "active").limit(1)).scalar_one_or_none()
    if boss is not None:
        return boss
    boss = db.execute(
        select(Boss).where(Boss.status == "upcoming").order_by(Boss.start_time.asc(), Boss.id.asc()).limit(1)
    ).scalar_one_or_none()
    if boss is not None:
        return boss
    return db.execute(
        select(Boss)
        .where(Boss.status.in_(ENDED_STATUSES))
        .order_by(func.coalesce(Boss.defeated_at, Boss.expired_at, Boss.stopped_at, Boss.end_time).desc(), Boss.id.desc())
        .limit(1)
    ).scalar_one_or_none()


# ---------------------------------------------------------------------------
# Attack energy (server timestamps only)
# ---------------------------------------------------------------------------


def participant_energy(boss: Boss, participant: BossParticipant | None, now: datetime) -> EnergyState:
    cap = int(boss.max_attack_energy)
    if participant is None:
        return compute_energy(
            current_energy=cap,
            stored_max_energy=cap,
            last_energy_update=now,
            now=now,
            effective_max_energy=cap,
            regen_seconds=int(boss.energy_regen_seconds),
        )
    return compute_energy(
        current_energy=min(int(participant.current_energy), cap),
        stored_max_energy=cap,
        last_energy_update=participant.last_energy_update,
        now=now,
        effective_max_energy=cap,
        regen_seconds=int(boss.energy_regen_seconds),
    )


def settle_participants_energy(db: Session, boss: Boss, now: datetime) -> int:
    """Bank regenerated energy for every participant under the CURRENT rules.

    Called (with the Boss row locked) before an admin changes energy rules so
    that the new rules apply only from ``now`` and nobody gains retroactive
    energy. Returns the number of rows updated.
    """
    rows = db.execute(
        select(BossParticipant)
        .where(BossParticipant.boss_id == boss.id)
        .order_by(BossParticipant.user_id.asc())
        .with_for_update()
    ).scalars().all()
    for row in rows:
        state = participant_energy(boss, row, now)
        row.current_energy = state.current_energy
        row.last_energy_update = state.last_energy_update if state.current_energy < state.max_energy else now
        row.updated_at = now
    db.flush()
    return len(rows)


def clamp_participants_energy(db: Session, boss: Boss, now: datetime) -> None:
    """After an energy-rule change: clamp stored energy to the new maximum."""
    db.execute(
        update(BossParticipant)
        .where(
            BossParticipant.boss_id == boss.id,
            BossParticipant.current_energy > boss.max_attack_energy,
        )
        .values(current_energy=boss.max_attack_energy, last_energy_update=now, updated_at=now)
    )
    db.flush()


# ---------------------------------------------------------------------------
# Attack
# ---------------------------------------------------------------------------


@dataclass
class AttackResult:
    boss: Boss
    participant: BossParticipant
    attack: BossAttack
    energy: EnergyState
    idempotent: bool
    now: datetime
    rewards: dict[str, Any] | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def _status_error(boss: Boss) -> BossError:
    if boss.status == "defeated" or boss.current_hp <= 0:
        return BossError(409, "boss_defeated", "This Boss has already been defeated.")
    if boss.status == "expired":
        return BossError(409, "boss_expired", "This Boss battle has expired.")
    if boss.status == "upcoming":
        return BossError(
            409,
            "boss_not_active",
            "This Boss battle has not started yet.",
            extra={"start_time": as_aware(boss.start_time).isoformat()},
        )
    return BossError(409, "boss_not_active", "This Boss battle is not active.")


def _lock_or_create_participant(db: Session, boss: Boss, user_id: int, now: datetime) -> BossParticipant:
    db.execute(
        pg_insert(BossParticipant)
        .values(
            boss_id=boss.id,
            user_id=user_id,
            current_energy=int(boss.max_attack_energy),
            last_energy_update=now,
            total_damage=0,
            attack_count=0,
        )
        .on_conflict_do_nothing(constraint="uq_boss_participants_boss_user")
    )
    return db.execute(
        select(BossParticipant)
        .where(BossParticipant.boss_id == boss.id, BossParticipant.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()


def roll_damage(boss: Boss) -> int:
    low = max(1, int(boss.attack_damage_min))
    high = max(low, int(boss.attack_damage_max))
    return low + secrets.randbelow(high - low + 1)


def perform_attack(
    db: Session,
    *,
    user_id: int,
    idempotency_key: str,
    boss_id: int | None = None,
) -> AttackResult:
    """Validate and apply one attack atomically. Caller commits."""
    sync_boss_lifecycle(db)
    if boss_id is None:
        boss_id = db.execute(select(Boss.id).where(Boss.status == "active").limit(1)).scalar_one_or_none()
        if boss_id is None:
            raise BossError(409, "boss_not_active", "There is no active Boss battle right now.", persist=True)

    # Lock order: Boss row first, participant row second.
    boss = lock_boss(db, boss_id)
    if boss is None:
        raise BossError(404, "boss_not_found", "Boss not found.", persist=True)
    now = utcnow()

    # Idempotency first: a replay returns the stored result and changes nothing.
    existing = db.execute(
        select(BossAttack).where(
            BossAttack.boss_id == boss.id,
            BossAttack.user_id == user_id,
            BossAttack.idempotency_key == idempotency_key,
        )
    ).scalar_one_or_none()
    if existing is not None:
        participant = db.execute(
            select(BossParticipant).where(
                BossParticipant.boss_id == boss.id, BossParticipant.user_id == user_id
            )
        ).scalar_one()
        return AttackResult(
            boss=boss,
            participant=participant,
            attack=existing,
            energy=participant_energy(boss, participant, now),
            idempotent=True,
            now=now,
        )

    if _expire_locked(db, boss, now):
        raise BossError(409, "boss_expired", "The battle timer ran out. This Boss has expired.", persist=True)
    if boss.status != "active" or boss.current_hp <= 0:
        err = _status_error(boss)
        err.persist = True
        raise err
    if as_aware(boss.start_time) > now:
        raise BossError(409, "boss_not_active", "This Boss battle has not started yet.", persist=True)

    participant = _lock_or_create_participant(db, boss, user_id, now)
    energy = participant_energy(boss, participant, now)
    participant.current_energy = energy.current_energy
    participant.last_energy_update = energy.last_energy_update

    energy_info = {
        "current_energy": energy.current_energy,
        "max_attack_energy": energy.max_energy,
        "energy_per_attack": int(boss.energy_per_attack),
        "energy_regen_seconds": int(boss.energy_regen_seconds),
        "seconds_to_next_energy": energy.seconds_to_next_energy,
    }

    cooldown_ms = int(boss.attack_cooldown_seconds) * 1000
    last_attack = as_aware(participant.last_attack_at)
    if cooldown_ms > 0 and last_attack is not None:
        elapsed_ms = (now - last_attack).total_seconds() * 1000
        if elapsed_ms < cooldown_ms:
            remaining = int(math.ceil(cooldown_ms - max(0.0, elapsed_ms)))
            record_rate_violation(
                db,
                user_id=user_id,
                signal_type="boss_attack_cooldown_violation",
                evidence={"boss_id": boss.id, "retry_after_ms": remaining},
                increment=2,
            )
            raise BossError(
                429,
                "attack_cooldown",
                "Attack cooldown is active. Please wait a moment.",
                extra={"retry_after_ms": remaining, **energy_info},
                retry_after_seconds=max(1, math.ceil(remaining / 1000)),
                persist=True,
            )

    recent = db.execute(
        select(func.count(BossAttack.id)).where(
            BossAttack.user_id == user_id,
            BossAttack.created_at >= now - timedelta(seconds=60),
        )
    ).scalar_one()
    if int(recent) >= MAX_ATTACKS_PER_MINUTE:
        record_rate_violation(
            db,
            user_id=user_id,
            signal_type="boss_attack_rate_limit",
            evidence={"boss_id": boss.id, "attacks_last_minute": int(recent)},
        )
        raise BossError(
            429,
            "attack_rate_limited",
            "Too many attacks in the last minute.",
            extra={"retry_after_ms": 60_000, **energy_info},
            retry_after_seconds=60,
            persist=True,
        )

    if energy.current_energy < int(boss.energy_per_attack):
        wait = energy.seconds_to_next_energy if energy.current_energy + 1 >= int(boss.energy_per_attack) else (
            energy.seconds_to_next_energy
            + (int(boss.energy_per_attack) - energy.current_energy - 1) * int(boss.energy_regen_seconds)
        )
        raise BossError(
            429,
            "attack_energy_depleted",
            "Attack energy depleted. Wait for it to recharge.",
            extra={**energy_info, "seconds_to_next_energy": round(wait, 3)},
            retry_after_seconds=max(1, math.ceil(wait)),
            persist=True,
        )

    # --- All checks passed: compute damage on the server -------------------
    raw_damage = roll_damage(boss)
    hp_before = int(boss.current_hp)
    damage = min(raw_damage, hp_before)
    hp_after = hp_before - damage
    first_attack = int(participant.attack_count) == 0

    boss.current_hp = hp_after
    boss.total_damage = int(boss.total_damage) + damage
    boss.total_attacks = int(boss.total_attacks) + 1
    if first_attack:
        boss.total_participants = int(boss.total_participants) + 1
        participant.first_attack_at = now
    boss.updated_at = now

    spent = int(boss.energy_per_attack)
    was_full = energy.current_energy >= energy.max_energy
    participant.current_energy = energy.current_energy - spent
    if was_full:
        # Regeneration starts from the moment energy drops below the cap.
        participant.last_energy_update = now
    participant.last_attack_at = now
    participant.total_damage = int(participant.total_damage) + damage
    participant.attack_count = int(participant.attack_count) + 1
    participant.updated_at = now

    killing_blow = hp_after == 0
    attack = BossAttack(
        boss_id=boss.id,
        user_id=user_id,
        idempotency_key=idempotency_key,
        damage_dealt=damage,
        boss_hp_before=hp_before,
        boss_hp_after=hp_after,
        energy_spent=spent,
        energy_after=participant.current_energy,
        is_killing_blow=killing_blow,
        created_at=now,
    )
    db.add(attack)
    if _attack_fault_hook is not None:
        _attack_fault_hook(boss, participant)
    db.flush()

    rewards = None
    if killing_blow:
        boss.status = "defeated"
        boss.defeated_at = now
        db.flush()
        log_event(
            db,
            boss.id,
            "defeated",
            actor_type="player",
            actor_id=user_id,
            details={"killing_blow_attack_id": attack.id, "total_damage": int(boss.total_damage)},
        )
        rewards = distribute_rewards(db, boss.id, actor_type="system")

    state = participant_energy(boss, participant, now)
    return AttackResult(
        boss=boss,
        participant=participant,
        attack=attack,
        energy=state,
        idempotent=False,
        now=now,
        rewards=rewards,
        extra={"raw_damage": raw_damage},
    )


# ---------------------------------------------------------------------------
# Leaderboard
# ---------------------------------------------------------------------------


def _rank_order():
    return (
        BossParticipant.total_damage.desc(),
        BossParticipant.first_attack_at.asc().nulls_last(),
        BossParticipant.user_id.asc(),
    )


def leaderboard(db: Session, boss_id: int, limit: int = LEADERBOARD_SIZE) -> list[dict[str, Any]]:
    rows = db.execute(
        select(
            BossParticipant.user_id,
            BossParticipant.total_damage,
            BossParticipant.attack_count,
            User.username,
            User.first_name,
        )
        .join(User, User.id == BossParticipant.user_id)
        .where(BossParticipant.boss_id == boss_id, BossParticipant.total_damage > 0)
        .order_by(*_rank_order())
        .limit(limit)
    ).all()
    return [
        {
            "rank": index,
            "user_id": int(row.user_id),
            "username": row.username or None,
            "display_name": display_name(int(row.user_id), row.username, row.first_name),
            "total_damage": int(row.total_damage),
            "attack_count": int(row.attack_count),
        }
        for index, row in enumerate(rows, start=1)
    ]


def player_rank(db: Session, boss_id: int, participant: BossParticipant | None) -> int | None:
    if participant is None or int(participant.total_damage) <= 0:
        return None
    dmg = int(participant.total_damage)
    first = participant.first_attack_at
    ahead = db.execute(
        select(func.count(BossParticipant.id)).where(
            BossParticipant.boss_id == boss_id,
            BossParticipant.total_damage > 0,
            or_(
                BossParticipant.total_damage > dmg,
                and_(
                    BossParticipant.total_damage == dmg,
                    or_(
                        BossParticipant.first_attack_at < first,
                        and_(
                            BossParticipant.first_attack_at == first,
                            BossParticipant.user_id < participant.user_id,
                        ),
                    ),
                ),
            ),
        )
    ).scalar_one()
    return int(ahead) + 1


def ranked_participants(db: Session, boss_id: int) -> list[BossParticipant]:
    return list(
        db.execute(
            select(BossParticipant)
            .where(BossParticipant.boss_id == boss_id, BossParticipant.total_damage > 0)
            .order_by(*_rank_order())
        ).scalars().all()
    )


# ---------------------------------------------------------------------------
# Rewards
# ---------------------------------------------------------------------------


def rank_reward(boss: Boss, rank: int) -> int:
    if rank == 1:
        return int(boss.rank_1_reward)
    if rank == 2:
        return int(boss.rank_2_reward)
    if rank == 3:
        return int(boss.rank_3_reward)
    if 4 <= rank <= 10:
        return int(boss.rank_4_to_10_reward)
    return 0


def reward_rules(boss: Boss) -> dict[str, Any]:
    return {
        "participation_reward": int(boss.participation_reward),
        "min_damage_for_participation": int(boss.min_damage_for_participation),
        "rank_1_reward": int(boss.rank_1_reward),
        "rank_2_reward": int(boss.rank_2_reward),
        "rank_3_reward": int(boss.rank_3_reward),
        "rank_4_to_10_reward": int(boss.rank_4_to_10_reward),
        "paid_only_if_defeated": True,
        "disclaimer": REWARD_DISCLAIMER,
    }


def reward_idempotency_key(boss_id: int, reward_type: str, user_id: int) -> str:
    return f"boss:{boss_id}:reward:{reward_type}:{user_id}"


def _ensure_distribution_rows(db: Session, boss: Boss) -> None:
    rows: list[dict[str, Any]] = []
    for rank, participant in enumerate(ranked_participants(db, boss.id), start=1):
        if (
            int(boss.participation_reward) > 0
            and int(participant.total_damage) >= int(boss.min_damage_for_participation)
        ):
            rows.append(
                {
                    "boss_id": boss.id,
                    "user_id": participant.user_id,
                    "reward_type": "participation",
                    "rank_position": None,
                    "amount": int(boss.participation_reward),
                }
            )
        amount = rank_reward(boss, rank)
        if rank <= LEADERBOARD_SIZE and amount > 0:
            rows.append(
                {
                    "boss_id": boss.id,
                    "user_id": participant.user_id,
                    "reward_type": "leaderboard_rank",
                    "rank_position": rank,
                    "amount": amount,
                }
            )
    if rows:
        db.execute(
            pg_insert(BossRewardDistribution)
            .values(rows)
            .on_conflict_do_nothing(constraint="uq_boss_reward_distributions_once")
        )
        db.flush()


def _credit_distribution(db: Session, boss: Boss, row: BossRewardDistribution, now: datetime) -> bool:
    """Credit one distribution row in its own savepoint. Returns True on success."""
    row.attempts = int(row.attempts or 0) + 1
    row.updated_at = now
    db.flush()
    try:
        with db.begin_nested():
            if _reward_fault_hook is not None:
                _reward_fault_hook(row)
            label = (
                "participation reward"
                if row.reward_type == "participation"
                else f"rank #{row.rank_position} reward"
            )
            transaction, _created = credit_user_points(
                db,
                user_id=row.user_id,
                amount=int(row.amount),
                tx_type="boss_reward",
                description=f"Boss Battle: {boss.name} — {label}",
                idempotency_key=reward_idempotency_key(boss.id, row.reward_type, row.user_id),
                metadata={
                    "boss_id": boss.id,
                    "reward_type": row.reward_type,
                    "rank_position": row.rank_position,
                    "distribution_id": row.id,
                },
            )
            # Whether newly created or found by its idempotency key, link it.
            row.transaction_id = transaction.id
            row.status = "credited"
            row.credited_at = now
            row.error_message = None
            db.flush()
        return True
    except Exception as exc:  # noqa: BLE001 - recorded and retried later
        db.expire(row)
        row = db.get(BossRewardDistribution, row.id)
        if row is not None and row.status != "credited":
            row.status = "failed"
            row.error_message = f"{type(exc).__name__}: {str(exc)[:300]}"
            row.updated_at = now
            db.flush()
        return False


def distribute_rewards(
    db: Session,
    boss_id: int,
    *,
    actor_type: str = "system",
    actor_id: int | None = None,
    only_user_id: int | None = None,
) -> dict[str, Any]:
    """Create and credit reward rows for a defeated Boss. Safe to call repeatedly."""
    boss = lock_boss(db, boss_id)
    if boss is None:
        raise BossError(404, "boss_not_found", "Boss not found.")
    if boss.status != "defeated":
        raise BossError(
            409,
            "boss_not_defeated",
            "Defeat rewards are only distributed when the Boss is defeated.",
            extra={"status": boss.status},
        )
    now = utcnow()
    _ensure_distribution_rows(db, boss)

    stmt = (
        select(BossRewardDistribution)
        .where(
            BossRewardDistribution.boss_id == boss.id,
            BossRewardDistribution.status.in_(("pending", "failed")),
        )
        .order_by(BossRewardDistribution.id.asc())
        .with_for_update()
    )
    if only_user_id is not None:
        stmt = stmt.where(BossRewardDistribution.user_id == only_user_id)
    pending = db.execute(stmt).scalars().all()
    credited = failed = 0
    for row in pending:
        if _credit_distribution(db, boss, row, now):
            credited += 1
        else:
            failed += 1

    summary = reward_summary(db, boss.id)
    if summary["pending"] == 0 and summary["failed"] == 0 and boss.rewards_distributed_at is None:
        boss.rewards_distributed_at = now
        boss.updated_at = now
        db.flush()
        log_event(db, boss.id, "rewards_distributed", actor_type, actor_id, {**summary})
    elif pending:
        log_event(
            db,
            boss.id,
            "reward_retry" if (actor_type != "system" or only_user_id is not None) else "rewards_partial",
            actor_type,
            actor_id,
            {"credited_now": credited, "failed_now": failed, **summary},
        )
    return {"credited_now": credited, "failed_now": failed, **summary}


def reward_summary(db: Session, boss_id: int) -> dict[str, Any]:
    rows = db.execute(
        select(
            BossRewardDistribution.status,
            func.count(BossRewardDistribution.id),
            func.coalesce(func.sum(BossRewardDistribution.amount), 0),
        )
        .where(BossRewardDistribution.boss_id == boss_id)
        .group_by(BossRewardDistribution.status)
    ).all()
    out: dict[str, Any] = {"pending": 0, "credited": 0, "failed": 0, "credited_amount": 0, "total_rows": 0}
    for status_, count, amount in rows:
        out[status_] = int(count)
        out["total_rows"] += int(count)
        if status_ == "credited":
            out["credited_amount"] = int(amount)
    return out


def user_rewards(db: Session, boss_id: int, user_id: int) -> list[dict[str, Any]]:
    rows = db.execute(
        select(BossRewardDistribution)
        .where(BossRewardDistribution.boss_id == boss_id, BossRewardDistribution.user_id == user_id)
        .order_by(BossRewardDistribution.id.asc())
    ).scalars().all()
    return [
        {
            "reward_type": row.reward_type,
            "rank_position": row.rank_position,
            "amount": int(row.amount),
            "status": row.status,
            "credited_at": as_aware(row.credited_at).isoformat() if row.credited_at else None,
        }
        for row in rows
    ]


# ---------------------------------------------------------------------------
# Serialisation
# ---------------------------------------------------------------------------


def _iso(value: datetime | None) -> str | None:
    value = as_aware(value)
    return value.isoformat() if value else None


def boss_public(boss: Boss, now: datetime) -> dict[str, Any]:
    end = as_aware(boss.end_time)
    start = as_aware(boss.start_time)
    total = int(boss.total_hp)
    current = int(boss.current_hp)
    return {
        "id": boss.id,
        "name": boss.name,
        "description": boss.description,
        "image_url": boss.image_url or DEFAULT_BOSS_IMAGE,
        "status": boss.status,
        "total_hp": total,
        "current_hp": current,
        "hp_percent": round(current * 100.0 / total, 2) if total else 0.0,
        "start_time": _iso(start),
        "end_time": _iso(end),
        "defeated_at": _iso(boss.defeated_at),
        "expired_at": _iso(boss.expired_at),
        "stopped_at": _iso(boss.stopped_at),
        "seconds_remaining": max(0, int((end - now).total_seconds())) if boss.status == "active" else 0,
        "seconds_until_start": max(0, int((start - now).total_seconds())) if boss.status == "upcoming" else 0,
        "total_participants": int(boss.total_participants),
        "total_damage": int(boss.total_damage),
        "total_attacks": int(boss.total_attacks),
        "attack_damage_min": int(boss.attack_damage_min),
        "attack_damage_max": int(boss.attack_damage_max),
        "max_attack_energy": int(boss.max_attack_energy),
        "energy_per_attack": int(boss.energy_per_attack),
        "energy_regen_seconds": int(boss.energy_regen_seconds),
        "attack_cooldown_seconds": int(boss.attack_cooldown_seconds),
        "rewards_distributed_at": _iso(boss.rewards_distributed_at),
    }


def player_state(db: Session, boss: Boss, user_id: int, now: datetime) -> dict[str, Any]:
    participant = db.execute(
        select(BossParticipant).where(
            BossParticipant.boss_id == boss.id, BossParticipant.user_id == user_id
        )
    ).scalar_one_or_none()
    energy = participant_energy(boss, participant, now)
    cooldown_ms = 0
    last = as_aware(participant.last_attack_at) if participant else None
    if last is not None and int(boss.attack_cooldown_seconds) > 0:
        cooldown_ms = max(
            0, int(math.ceil(int(boss.attack_cooldown_seconds) * 1000 - (now - last).total_seconds() * 1000))
        )
    can_attack = (
        boss.status == "active"
        and int(boss.current_hp) > 0
        and as_aware(boss.end_time) > now
        and energy.current_energy >= int(boss.energy_per_attack)
        and cooldown_ms == 0
    )
    return {
        "current_energy": energy.current_energy,
        "max_attack_energy": energy.max_energy,
        "energy_per_attack": int(boss.energy_per_attack),
        "energy_regen_seconds": int(boss.energy_regen_seconds),
        "seconds_to_next_energy": energy.seconds_to_next_energy,
        "seconds_to_full_energy": energy.seconds_to_full_energy,
        "total_damage": int(participant.total_damage) if participant else 0,
        "attack_count": int(participant.attack_count) if participant else 0,
        "rank": player_rank(db, boss.id, participant),
        "cooldown_remaining_ms": cooldown_ms,
        "attack_cooldown_seconds": int(boss.attack_cooldown_seconds),
        "can_attack": can_attack,
    }


def battle_view(db: Session, boss: Boss, user_id: int, now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    return {
        "boss": boss_public(boss, now),
        "player": player_state(db, boss, user_id, now),
        "leaderboard": leaderboard(db, boss.id),
        "reward_rules": reward_rules(boss),
        "my_rewards": user_rewards(db, boss.id, user_id),
        "server_time": now.isoformat(),
    }
