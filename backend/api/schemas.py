"""Pydantic v2 request and response schemas for the Phase 4 API."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class TelegramAuthRequest(BaseModel):
    init_data: str = Field(..., min_length=1)


class BalanceSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    current_points: int
    total_earned: int
    total_taps: int


class UserSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    telegram_id: int
    username: str | None
    first_name: str | None
    last_name: str | None
    referral_code: str
    status: str
    created_at: datetime
    last_active_at: datetime | None


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserSummary
    balance: BalanceSummary


class MeResponse(BaseModel):
    user: UserSummary
    balance: BalanceSummary


class PublicConfigResponse(BaseModel):
    tap_reward: int
    daily_tap_limit: int | None
    tap_cooldown_ms: int
    max_taps_per_minute: int
    hourly_earn_rate: int
    max_earn_hours: int
    daily_checkin_reward: int
    referral_reward: int
    proposed_total_supply: int
    proposed_total_supply_label: str
    points_have_monetary_value: bool
    ton_integration_enabled: bool
    airdrop_enabled: bool
    disclaimer: str


class HealthResponse(BaseModel):
    status: str
    database: str
    service: str = "kryvex-api"
