"""Server-side, timestamp-based tap energy regeneration.

All maths uses server UTC time. Client timestamps are never accepted, so a
user changing their device clock cannot speed up regeneration.

Rules (defaults: max 1000, +1 energy every 3 seconds):

* Regenerated energy = floor(elapsed_seconds / regen_seconds). KRYVEX Pro users
  regenerate twice as fast (``regen_seconds`` is halved while Pro is active).
* Only whole energy units are credited; the unused fractional remainder is
  kept by advancing ``last_energy_update`` by exactly
  ``gained * regen_seconds`` instead of jumping to ``now``.
* Once energy reaches the maximum, ``last_energy_update`` is reset to ``now``
  so no regeneration time is banked beyond the cap.
* If an admin changes ``max_energy`` the user's stored cap is synced: lowering
  clamps energy down, raising lets regeneration continue from ``now``
  (full users do not receive retroactive "banked" energy).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from backend.db.models import User


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class EnergyState:
    current_energy: int
    max_energy: int
    last_energy_update: datetime
    regen_seconds: float
    seconds_to_next_energy: float
    seconds_to_full_energy: float
    changed: bool


def _regen_under_cap(
    current: int,
    cap: int,
    last_update: datetime,
    now: datetime,
    regen_seconds: float,
) -> tuple[int, datetime]:
    current = max(0, int(current))
    if current >= cap:
        return cap, now
    # A last_update in the future (e.g. server clock correction) never grants
    # energy and is pulled back to now.
    if last_update > now:
        return current, now
    elapsed = (now - last_update).total_seconds()
    gained = int(elapsed // regen_seconds)
    if gained <= 0:
        return current, last_update
    new_energy = min(cap, current + gained)
    if new_energy >= cap:
        return cap, now
    return new_energy, last_update + timedelta(seconds=gained * regen_seconds)


def compute_energy(
    *,
    current_energy: int,
    stored_max_energy: int,
    last_energy_update: datetime | None,
    now: datetime,
    effective_max_energy: int,
    regen_seconds: int,
) -> EnergyState:
    """Pure function: return the regenerated energy state at server time ``now``."""
    now = as_aware(now)
    # May be fractional: KRYVEX Pro refills 2x faster (e.g. 1.5s instead of 3s).
    regen = max(0.1, float(regen_seconds))
    effective_max = max(1, int(effective_max_energy))
    stored_cap = max(1, int(stored_max_energy or effective_max))
    last = as_aware(last_energy_update) if last_energy_update is not None else now

    # Step 1: regenerate under the cap the user was actually accruing against.
    energy, new_last = _regen_under_cap(current_energy, stored_cap, last, now, regen)

    # Step 2: apply the admin's current maximum.
    if energy >= effective_max:
        energy = effective_max
        new_last = now

    if energy >= effective_max:
        to_next = 0.0
        to_full = 0.0
    else:
        progressed = max(0.0, (now - new_last).total_seconds())
        to_next = max(0.0, regen - progressed)
        to_full = to_next + (effective_max - energy - 1) * regen

    # A full user whose stored row is already full needs no write.
    changed = (
        energy != int(current_energy)
        or effective_max != int(stored_max_energy or 0)
        or (energy < effective_max and new_last != last)
    )
    return EnergyState(
        current_energy=energy,
        max_energy=effective_max,
        last_energy_update=new_last,
        regen_seconds=regen,
        seconds_to_next_energy=round(to_next, 3),
        seconds_to_full_energy=round(to_full, 3),
        changed=bool(changed),
    )


PRO_ENERGY_REGEN_FACTOR = 2  # KRYVEX Pro: energy refills this many times faster


def is_pro_active(user: User, now: datetime | None = None) -> bool:
    until = getattr(user, "pro_until", None)
    if until is None:
        return False
    return as_aware(until) > as_aware(now or utcnow())


def effective_regen_seconds(user: User, regen_seconds: float, now: datetime) -> float:
    if is_pro_active(user, now):
        return max(0.1, float(regen_seconds) / PRO_ENERGY_REGEN_FACTOR)
    return float(regen_seconds)


def energy_for_user(user: User, *, now: datetime, max_energy: int, regen_seconds: float) -> EnergyState:
    regen_seconds = effective_regen_seconds(user, regen_seconds, now)
    return compute_energy(
        current_energy=user.current_energy if user.current_energy is not None else max_energy,
        stored_max_energy=user.max_energy if user.max_energy is not None else max_energy,
        last_energy_update=user.last_energy_update,
        now=now,
        effective_max_energy=max_energy,
        regen_seconds=regen_seconds,
    )


def apply_energy_state(user: User, state: EnergyState) -> None:
    """Persist a computed state onto a (locked) user row."""
    user.current_energy = state.current_energy
    user.max_energy = state.max_energy
    user.last_energy_update = state.last_energy_update
