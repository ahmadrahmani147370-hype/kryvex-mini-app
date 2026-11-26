"""Pydantic v2 request and response schemas for the KRYVEX API."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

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


# --- Phase 5: taps and transactions ---


class TapRequest(BaseModel):
    tap_count: int = Field(default=1, ge=1, le=10)
    client_batch_id: str = Field(..., min_length=1, max_length=128)


class TapStatusResponse(BaseModel):
    current_points: int
    total_taps: int
    taps_today: int
    daily_tap_limit: int | None
    tap_reward: int
    tap_cooldown_ms: int
    max_taps_per_minute: int
    next_allowed_at: datetime
    remaining_cooldown_ms: int


class TapResponse(BaseModel):
    accepted: bool
    idempotent: bool
    points_awarded: int
    tap_count: int
    current_points: int
    total_taps: int
    taps_today: int
    daily_tap_limit: int | None
    next_allowed_at: datetime
    remaining_cooldown_ms: int
    transaction_id: int


class TransactionItem(BaseModel):
    id: int
    tx_type: str
    amount: int
    balance_after: int
    status: str
    description: str
    created_at: datetime


class TransactionListResponse(BaseModel):
    items: list[TransactionItem]
    total: int
    limit: int
    offset: int


# --- Phase 6: automatic hourly earning ---


class EarningStatusResponse(BaseModel):
    status: Literal["idle", "active", "ready_to_collect"]
    session_id: int | None = None
    started_at: datetime | None = None
    ends_at: datetime | None = None
    hourly_rate: int
    max_hours: int
    elapsed_seconds: int
    accumulated_points: int
    max_session_points: int


class EarningCollectResponse(BaseModel):
    session_id: int
    points_collected: int
    current_points: int
    started_at: datetime
    ends_at: datetime
    collected_at: datetime
    elapsed_seconds: int
    transaction_id: int
    idempotent: bool = False


# --- Phase 7: daily check-in and tasks ---


class CheckinHistoryItem(BaseModel):
    checkin_date: date
    streak_day: int
    points_awarded: int
    claimed_at: datetime


class CheckinStatusResponse(BaseModel):
    claimed_today: bool
    current_streak: int
    daily_reward: int
    history: list[CheckinHistoryItem]


class CheckinClaimResponse(BaseModel):
    claimed_today: bool
    current_streak: int
    points_awarded: int
    current_points: int
    checkin_date: date
    transaction_id: int


class TaskItem(BaseModel):
    id: int
    slug: str
    title: str
    description: str
    category: str
    reward_points: int
    is_repeatable_daily: bool
    claimed: bool
    claimed_today: bool
    claim_period_key: str


class TaskListResponse(BaseModel):
    items: list[TaskItem]


class TaskClaimResponse(BaseModel):
    task_id: int
    slug: str
    points_awarded: int
    current_points: int
    claim_period_key: str
    transaction_id: int


# --- Phase 8: social media tasks ---


SocialPlatform = Literal["youtube", "x", "tiktok", "telegram"]


class SocialSubmitRequest(BaseModel):
    proof_handle: str | None = Field(default=None, max_length=128)
    note: str | None = Field(default=None, max_length=500)


class SocialTaskItem(BaseModel):
    platform: str
    account_name: str
    account_url: str | None
    reward_points: int
    verification_mode: str
    status: str
    claimed: bool
    submitted_at: datetime | None = None
    verified_at: datetime | None = None
    rejection_reason: str | None = None


class SocialTaskListResponse(BaseModel):
    items: list[SocialTaskItem]


class SocialSubmitResponse(BaseModel):
    platform: str
    status: str
    claimed: bool
    submitted_at: datetime | None = None
    verified_at: datetime | None = None
    rejection_reason: str | None = None
    current_points: int


class SocialClaimResponse(BaseModel):
    platform: str
    status: str
    claimed: bool
    points_awarded: int
    current_points: int
    transaction_id: int
    verified_at: datetime | None = None
