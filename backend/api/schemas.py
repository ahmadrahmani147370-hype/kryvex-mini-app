"""Pydantic v2 request and response schemas for the KRYVEX API."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class TelegramAuthRequest(BaseModel):
    init_data: str = Field(..., min_length=1)
    start_param: str | None = Field(default=None, max_length=128)


class BalanceSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    current_points: int
    total_earned: int
    total_taps: int


class EnergySummary(BaseModel):
    """Server-computed tap energy state (regenerated from server timestamps)."""

    current_energy: int
    max_energy: int
    energy_per_tap: int
    energy_regen_seconds: float
    seconds_to_next_energy: float
    seconds_to_full_energy: float
    tapping_enabled: bool
    tap_cooldown_ms: int
    points_per_tap: int
    daily_tap_limit: int | None
    total_valid_taps: int
    total_tap_points: int
    server_time: datetime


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
    energy: EnergySummary | None = None


class MeResponse(BaseModel):
    user: UserSummary
    balance: BalanceSummary
    energy: EnergySummary | None = None


class PublicConfigResponse(BaseModel):
    tap_reward: int
    points_per_tap: int = 1
    max_energy: int = 1000
    energy_per_tap: int = 1
    energy_regen_seconds: int = 3
    tapping_enabled: bool = True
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
    # Client timestamps (if any are sent) are ignored: extra fields are
    # dropped and all cooldown / energy maths uses server time.
    tap_count: int = Field(default=1, ge=1, le=10)
    client_batch_id: str = Field(..., min_length=1, max_length=128)


class TapEnergyFields(BaseModel):
    current_energy: int = 0
    max_energy: int = 1000
    energy_per_tap: int = 1
    energy_regen_seconds: float = 3
    seconds_to_next_energy: float = 0.0
    seconds_to_full_energy: float = 0.0
    tapping_enabled: bool = True
    points_per_tap: int = 1
    tap_cooldown_ms: int = 200
    total_valid_taps: int = 0
    total_tap_points: int = 0
    server_time: datetime | None = None


class TapStatusResponse(TapEnergyFields):
    current_points: int
    total_taps: int
    taps_today: int
    daily_tap_limit: int | None
    tap_reward: int
    tap_cooldown_ms: int
    max_taps_per_minute: int
    next_allowed_at: datetime
    remaining_cooldown_ms: int


class TapResponse(TapEnergyFields):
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
    # Reward of the next claim (today's if unclaimed, otherwise tomorrow's).
    next_reward: int = 0
    next_streak_day: int = 1
    streak_tiers: list["CheckinStreakTier"] = []
    # Paid streak protections (TON shop) waiting to cover a missed-day gap.
    streak_shield_ready: int = 0


class CheckinClaimResponse(BaseModel):
    claimed_today: bool
    current_streak: int
    points_awarded: int
    current_points: int
    checkin_date: date
    transaction_id: int
    streak_protected: bool = False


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



# --- Phase 9: referrals ---


class ReferralInviteItem(BaseModel):
    id: int
    display_name: str
    status: str
    active_days: int
    created_at: datetime


class ReferralCriteria(BaseModel):
    min_active_days: int
    min_taps: int
    reward_points: int


class ReferralSummary(BaseModel):
    referral_code: str
    referral_link: str | None
    referral_link_message: str
    invited_count: int
    qualified_count: int
    total_referral_rewards: int
    criteria: ReferralCriteria
    invites: list[ReferralInviteItem]


class ReferralEvaluateResponse(BaseModel):
    invited_count: int
    qualified_count: int
    total_referral_rewards: int
    evaluated: int
    newly_rewarded: int


# --- Phase 10: leaderboard and profile ---


class LeaderboardEntry(BaseModel):
    rank: int
    user_id: int
    username: str | None
    first_name: str | None
    points: int
    is_pro: bool = False


class CurrentUserRank(BaseModel):
    rank: int | None
    points: int
    username: str | None
    is_pro: bool = False


class LeaderboardResponse(BaseModel):
    period: str
    current_user_rank: CurrentUserRank
    entries: list[LeaderboardEntry]


class ProfileReferralStats(BaseModel):
    invited: int
    qualified: int
    total_rewards: int


class ProfileTaskHistoryItem(BaseModel):
    kind: str
    title: str
    points_awarded: int | None = None
    status: str | None = None
    at: datetime


class ProfileResponse(BaseModel):
    stats: "ProfileStats | None" = None
    telegram_id: int
    username: str | None
    first_name: str | None
    last_name: str | None
    referral_code: str
    current_points: int
    total_earned: int
    total_taps: int
    referral_stats: ProfileReferralStats
    checkin_history: list[CheckinHistoryItem]
    task_history: list[ProfileTaskHistoryItem]
    created_at: datetime
    is_pro: bool = False
    pro_until: datetime | None = None


# --- Phase 11: admin ---


class AdminLoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=128)
    password: str = Field(..., min_length=1, max_length=256)


class AdminLoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    role: str
    username: str


class AdminUserStatusRequest(BaseModel):
    status: Literal["active", "suspended", "banned"]
    reason: str = Field(..., min_length=1, max_length=500)


class AdminSettingsPatchRequest(BaseModel):
    tap_reward: int | None = None
    daily_tap_limit: int | None = None
    tap_cooldown_ms: int | None = None
    max_taps_per_minute: int | None = None
    hourly_earn_rate: int | None = None
    max_earn_hours: int | None = None
    daily_checkin_reward: int | None = None
    referral_reward: int | None = None
    referral_min_active_days: int | None = None
    referral_min_taps: int | None = None
    points_per_tap: int | None = None
    max_energy: int | None = None
    energy_per_tap: int | None = None
    energy_regen_seconds: int | None = None
    tapping_enabled: bool | None = None
    checkin_streak_bonus_step: int | None = None
    checkin_streak_bonus_max_steps: int | None = None
    checkin_weekly_bonus: int | None = None
    # Allow explicitly setting daily_tap_limit back to unlimited.
    clear_daily_tap_limit: bool = False


class AdminTaskCreateRequest(BaseModel):
    slug: str = Field(..., min_length=1, max_length=80)
    title: str = Field(..., min_length=1, max_length=200)
    description: str = Field(..., min_length=1, max_length=2000)
    category: Literal["daily", "mission", "social", "custom"] = "custom"
    reward_points: int = Field(..., ge=0)
    is_repeatable_daily: bool = True
    is_active: bool = True
    sort_order: int = 100


class AdminTaskPatchRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    category: Literal["daily", "mission", "social", "custom"] | None = None
    reward_points: int | None = Field(default=None, ge=0)
    is_repeatable_daily: bool | None = None
    is_active: bool | None = None
    sort_order: int | None = None


class AdminSocialAccountUpsertRequest(BaseModel):
    platform: SocialPlatform | None = None
    account_name: str | None = Field(default=None, max_length=200)
    account_url: str | None = Field(default=None, max_length=500)
    reward_points: int | None = Field(default=None, ge=0)
    verification_mode: Literal[
        "backend_bot_check",
        "official_api",
        "manual_review",
        "unavailable_for_auto_verification",
    ] | None = None
    is_enabled: bool | None = None


class AdminSocialReviewRequest(BaseModel):
    decision: Literal["approve", "reject"]
    reason: str | None = Field(default=None, max_length=500)


# --- Achievements and check-in streak tiers ---


class AchievementItem(BaseModel):
    code: str
    title: str
    description: str
    icon: str
    target: int
    progress: int
    reward: int
    unlocked: bool
    claimed: bool
    claimable: bool


class AchievementsResponse(BaseModel):
    items: list[AchievementItem]
    unlocked_count: int
    claimed_count: int
    total_count: int
    claimable_points: int


class AchievementClaimResponse(BaseModel):
    code: str
    points_awarded: int
    current_points: int
    transaction_id: int
    idempotent: bool


class CheckinStreakTier(BaseModel):
    streak_day: int
    reward: int


class ProfileStats(BaseModel):
    all_time_rank: int
    best_streak: int
    achievements_claimed: int
    achievements_total: int
    days_since_joined: int
    boss_battles: int
    earning_sessions_collected: int


CheckinStatusResponse.model_rebuild()
ProfileResponse.model_rebuild()
