"""Load published game rules from the system_settings table."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.models import SystemSetting

# Fallback values used only when a system_settings row has not been seeded yet.
# Keys match the seed rows; public API field names are mapped in GameSettings.
DEFAULTS: dict[str, Any] = {
    "tap_reward_points": 1,
    "daily_tap_limit": None,
    "tap_cooldown_ms": 0,
    "max_taps_per_minute": 1000,
    "hourly_earning_rate": 100,
    "hourly_earning_max_hours": 8,
    "daily_checkin_points": 500,
    "max_energy": 1000,
    "energy_per_tap": 1,
    "energy_regen_seconds": 3,
    "tapping_enabled": True,
    "checkin_streak_bonus_step": 100,
    "checkin_streak_bonus_max_steps": 5,
    "checkin_weekly_bonus": 1000,
}


def load_settings_map(session: Session) -> dict[str, Any]:
    rows = session.execute(select(SystemSetting)).scalars().all()
    return {row.key: row.value for row in rows}


def as_int(value: Any, default: int) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def as_optional_positive_int(value: Any) -> int | None:
    """Return a positive integer, or None (unlimited / unset / invalid)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    if parsed <= 0:
        return None
    return parsed


def as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off"}:
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _value(settings_map: dict[str, Any], key: str) -> Any:
    if key in settings_map:
        return settings_map[key]
    return DEFAULTS[key]


@dataclass(frozen=True, slots=True)
class GameSettings:
    tap_reward: int
    daily_tap_limit: int | None
    tap_cooldown_ms: int
    max_taps_per_minute: int
    hourly_earn_rate: int
    max_earn_hours: int
    daily_checkin_reward: int
    max_energy: int = 1000
    energy_per_tap: int = 1
    energy_regen_seconds: int = 3
    tapping_enabled: bool = True
    checkin_streak_bonus_step: int = 100
    checkin_streak_bonus_max_steps: int = 5
    checkin_weekly_bonus: int = 1000

    @property
    def points_per_tap(self) -> int:
        return self.tap_reward

    def checkin_reward_for(self, streak_day: int) -> int:
        """Daily check-in reward for a given streak day.

        Defaults: day 1 = 500, +100 per extra consecutive day up to day 6
        (1,000), and every 7th day (7, 14, 21, ...) adds a 1,000 weekly bonus
        (day 7 = 2,000). Missing a day resets the streak to day 1.
        """
        day = max(1, int(streak_day))
        bonus_steps = min(day - 1, self.checkin_streak_bonus_max_steps)
        reward = self.daily_checkin_reward + bonus_steps * self.checkin_streak_bonus_step
        if day % 7 == 0:
            reward += self.checkin_weekly_bonus
        return max(1, reward)


def load_game_settings(session: Session) -> GameSettings:
    settings_map = load_settings_map(session)
    cooldown = max(0, as_int(_value(settings_map, "tap_cooldown_ms"), 0))
    max_per_minute = max(1, as_int(_value(settings_map, "max_taps_per_minute"), 1000))
    hourly_rate = max(1, as_int(_value(settings_map, "hourly_earning_rate"), 100))
    max_hours = max(1, as_int(_value(settings_map, "hourly_earning_max_hours"), 8))
    tap_reward = max(1, as_int(_value(settings_map, "tap_reward_points"), 1))
    checkin = max(1, as_int(_value(settings_map, "daily_checkin_points"), 500))
    return GameSettings(
        tap_reward=tap_reward,
        daily_tap_limit=as_optional_positive_int(
            settings_map["daily_tap_limit"]
            if "daily_tap_limit" in settings_map
            else DEFAULTS["daily_tap_limit"]
        ),
        tap_cooldown_ms=cooldown,
        max_taps_per_minute=max_per_minute,
        hourly_earn_rate=hourly_rate,
        max_earn_hours=max_hours,
        daily_checkin_reward=checkin,
        max_energy=max(1, as_int(_value(settings_map, "max_energy"), 1000)),
        energy_per_tap=max(1, as_int(_value(settings_map, "energy_per_tap"), 1)),
        energy_regen_seconds=max(
            1, as_int(_value(settings_map, "energy_regen_seconds"), 3)
        ),
        tapping_enabled=as_bool(_value(settings_map, "tapping_enabled"), True),
        checkin_streak_bonus_step=max(
            0, as_int(_value(settings_map, "checkin_streak_bonus_step"), 100)
        ),
        checkin_streak_bonus_max_steps=max(
            0, as_int(_value(settings_map, "checkin_streak_bonus_max_steps"), 5)
        ),
        checkin_weekly_bonus=max(0, as_int(_value(settings_map, "checkin_weekly_bonus"), 1000)),
    )
