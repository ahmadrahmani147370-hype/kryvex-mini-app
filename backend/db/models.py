"""KRYVEX PostgreSQL models (Phase 3).

Fifteen tables covering users, balances, an immutable points ledger,
taps, earning sessions, tasks, social accounts, referrals, check-ins,
fraud scores, admin users, immutable admin audit logs, and settings.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.db.base import Base


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'suspended', 'banned')",
            name="status",
        ),
        CheckConstraint("current_energy >= 0", name="current_energy_non_negative"),
        CheckConstraint("max_energy > 0", name="max_energy_positive"),
        CheckConstraint("total_valid_taps >= 0", name="total_valid_taps_non_negative"),
        CheckConstraint("total_tap_points >= 0", name="total_tap_points_non_negative"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False, unique=True)
    username: Mapped[str | None] = mapped_column(Text, nullable=True)
    first_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    referral_code: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    referred_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'active'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    last_active_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Energy-based tap-to-earn state. Regeneration is computed from server
    # timestamps only (see backend/services/energy.py).
    current_energy: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1000, server_default=text("1000")
    )
    max_energy: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1000, server_default=text("1000")
    )
    last_energy_update: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    last_valid_tap: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # KRYVEX Pro (paid with TON): active while ``pro_until`` is in the future.
    pro_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    total_valid_taps: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    total_tap_points: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )

    referred_by: Mapped[User | None] = relationship(
        remote_side="User.id",
        foreign_keys=[referred_by_user_id],
    )
    balance: Mapped[Balance | None] = relationship(
        back_populates="user", uselist=False
    )


class Balance(Base):
    __tablename__ = "balances"
    __table_args__ = (
        CheckConstraint("current_points >= 0", name="current_points_non_negative"),
        CheckConstraint("total_earned >= 0", name="total_earned_non_negative"),
        CheckConstraint("total_taps >= 0", name="total_taps_non_negative"),
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    current_points: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    total_earned: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    total_taps: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    user: Mapped[User] = relationship(back_populates="balance")


class Transaction(Base):
    """Immutable points ledger. UPDATE and DELETE are blocked by a Postgres trigger."""

    __tablename__ = "transactions"
    __table_args__ = (
        CheckConstraint("amount <> 0", name="amount_not_zero"),
        CheckConstraint("balance_after >= 0", name="balance_after_non_negative"),
        CheckConstraint(
            "status IN ('pending', 'completed', 'reversed', 'rejected')",
            name="status",
        ),
        Index("ix_transactions_user_id_created_at", "user_id", text("created_at DESC")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    tx_type: Mapped[str] = mapped_column(Text, nullable=False)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    balance_after: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'completed'")
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    user: Mapped[User] = relationship()


class Tap(Base):
    __tablename__ = "taps"
    __table_args__ = (
        CheckConstraint("tap_count > 0", name="tap_count_positive"),
        CheckConstraint("points_awarded > 0", name="points_awarded_positive"),
        Index("ix_taps_user_id_tap_date", "user_id", "tap_date"),
        Index("ix_taps_user_id_created_at", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    tap_date: Mapped[date] = mapped_column(Date, nullable=False)
    tap_count: Mapped[int] = mapped_column(Integer, nullable=False)
    points_awarded: Mapped[int] = mapped_column(BigInteger, nullable=False)
    client_batch_id: Mapped[str | None] = mapped_column(Text, nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    user: Mapped[User] = relationship()


class EarningSession(Base):
    __tablename__ = "earning_sessions"
    __table_args__ = (
        CheckConstraint("hourly_rate > 0", name="hourly_rate_positive"),
        CheckConstraint("rate_multiplier >= 1", name="rate_multiplier_positive"),
        CheckConstraint("max_hours > 0", name="max_hours_positive"),
        CheckConstraint("points_collected >= 0", name="points_collected_non_negative"),
        CheckConstraint(
            "status IN ('active', 'collected', 'expired')",
            name="status",
        ),
        Index("ix_earning_sessions_user_id", "user_id"),
        Index(
            "uq_earning_sessions_one_active_per_user",
            "user_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    hourly_rate: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("100")
    )
    # 2 when a boost (TON shop 2x boost or KRYVEX Pro) doubled ``hourly_rate``.
    # Boosts never stack: a session is multiplied at most once.
    rate_multiplier: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("1")
    )
    max_hours: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("8")
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    collected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    points_collected: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'active'")
    )

    user: Mapped[User] = relationship()


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(
            "category IN ('daily', 'mission', 'social', 'custom')",
            name="category",
        ),
        CheckConstraint("reward_points >= 0", name="reward_points_non_negative"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    slug: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    reward_points: Mapped[int] = mapped_column(BigInteger, nullable=False)
    is_repeatable_daily: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )


class TaskClaim(Base):
    __tablename__ = "task_claims"
    __table_args__ = (
        CheckConstraint("points_awarded > 0", name="points_awarded_positive"),
        UniqueConstraint(
            "user_id",
            "task_id",
            "claim_period_key",
            name="uq_task_claims_user_task_period",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    task_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("tasks.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    claim_period_key: Mapped[str] = mapped_column(Text, nullable=False)
    points_awarded: Mapped[int] = mapped_column(BigInteger, nullable=False)
    transaction_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("transactions.id", ondelete="SET NULL"),
        nullable=True,
    )
    claimed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    user: Mapped[User] = relationship()
    task: Mapped[Task] = relationship()
    transaction: Mapped[Transaction | None] = relationship()


class SocialAccount(Base):
    __tablename__ = "social_accounts"
    __table_args__ = (
        CheckConstraint(
            "platform IN ('youtube', 'x', 'tiktok', 'telegram')",
            name="platform",
        ),
        CheckConstraint("reward_points >= 0", name="reward_points_non_negative"),
        CheckConstraint(
            "verification_mode IN ("
            "'backend_bot_check', 'official_api', 'manual_review', "
            "'unavailable_for_auto_verification'"
            ")",
            name="verification_mode",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    platform: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    account_name: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'KRYVEX Bot'")
    )
    # Official public account URLs are seeded in Phase 8. bot_username stays NULL until provided.
    account_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    bot_username: Mapped[str | None] = mapped_column(Text, nullable=True)
    reward_points: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("1000")
    )
    verification_mode: Mapped[str] = mapped_column(Text, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )


class SocialTaskVerification(Base):
    __tablename__ = "social_task_verifications"
    __table_args__ = (
        CheckConstraint(
            "status IN ("
            "'not_started', 'pending_verification', 'verified', 'rejected', "
            "'unavailable_for_auto_verification'"
            ")",
            name="status",
        ),
        UniqueConstraint(
            "user_id",
            "social_account_id",
            name="uq_social_task_verifications_user_account",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    social_account_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("social_accounts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'not_started'")
    )
    evidence: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reviewed_by_admin_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    reward_transaction_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("transactions.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    user: Mapped[User] = relationship()
    social_account: Mapped[SocialAccount] = relationship()
    reviewed_by_admin: Mapped[AdminUser | None] = relationship()
    reward_transaction: Mapped[Transaction | None] = relationship()


class Referral(Base):
    __tablename__ = "referrals"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'qualified', 'rewarded', 'flagged_abuse', 'rejected')",
            name="status",
        ),
        CheckConstraint("active_days_count >= 0", name="active_days_count_non_negative"),
        CheckConstraint("reward_points >= 0", name="reward_points_non_negative"),
        CheckConstraint("referrer_user_id <> referred_user_id", name="no_self_referral"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    referrer_user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    referred_user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'pending'")
    )
    active_days_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    qualified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reward_points: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("2000")
    )
    reward_transaction_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("transactions.id", ondelete="SET NULL"),
        nullable=True,
    )
    qualification_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    referrer: Mapped[User] = relationship(foreign_keys=[referrer_user_id])
    referred: Mapped[User] = relationship(foreign_keys=[referred_user_id])
    reward_transaction: Mapped[Transaction | None] = relationship()


class DailyCheckin(Base):
    __tablename__ = "daily_checkins"
    __table_args__ = (
        CheckConstraint("streak_day >= 1", name="streak_day_positive"),
        CheckConstraint("points_awarded > 0", name="points_awarded_positive"),
        UniqueConstraint(
            "user_id", "checkin_date", name="uq_daily_checkins_user_date"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    checkin_date: Mapped[date] = mapped_column(Date, nullable=False)
    streak_day: Mapped[int] = mapped_column(Integer, nullable=False)
    points_awarded: Mapped[int] = mapped_column(BigInteger, nullable=False)
    transaction_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("transactions.id", ondelete="SET NULL"),
        nullable=True,
    )
    claimed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    user: Mapped[User] = relationship()
    transaction: Mapped[Transaction | None] = relationship()


class FraudScore(Base):
    __tablename__ = "fraud_scores"
    __table_args__ = (
        CheckConstraint("score >= 0 AND score <= 100", name="score_bounds"),
        CheckConstraint(
            "risk_level IN ('low', 'medium', 'high', 'critical')",
            name="risk_level",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    score: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    risk_level: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'low'")
    )
    signals: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    requires_manual_review: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    user: Mapped[User] = relationship()



class TelegramBotEvent(Base):
    """Recorded official bot interactions used by Telegram task verification."""

    __tablename__ = "telegram_bot_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('start', 'membership_check')",
            name="event_type",
        ),
        UniqueConstraint(
            "telegram_id",
            "event_type",
            name="uq_telegram_bot_events_telegram_id_type",
        ),
        Index("ix_telegram_bot_events_user_id", "user_id"),
        Index("ix_telegram_bot_events_telegram_id", "telegram_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    user: Mapped[User | None] = relationship()


class AdminUser(Base):
    __tablename__ = "admin_users"
    __table_args__ = (
        CheckConstraint(
            "role IN ('superadmin', 'admin', 'moderator')",
            name="role",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    username: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    email: Mapped[str | None] = mapped_column(Text, nullable=True, unique=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'admin'")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )


class AdminAuditLog(Base):
    """Immutable admin audit log. UPDATE and DELETE are blocked by a Postgres trigger."""

    __tablename__ = "admin_audit_logs"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    admin_user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("admin_users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    action: Mapped[str] = mapped_column(Text, nullable=False)
    target_type: Mapped[str] = mapped_column(Text, nullable=False)
    target_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    ip_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    admin_user: Mapped[AdminUser] = relationship()


Index(
    "ix_admin_audit_logs_created_at",
    AdminAuditLog.created_at.desc(),
)


class SystemSetting(Base):
    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by_admin_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    updated_by_admin: Mapped[AdminUser | None] = relationship()


# ---------------------------------------------------------------------------
# Global multiplayer Boss Battle (migration 0005)
# ---------------------------------------------------------------------------

BOSS_STATUSES = ("upcoming", "active", "defeated", "expired", "stopped")


class BossImage(Base):
    """Admin-uploaded Boss artwork stored in PostgreSQL.

    Render's free plan has an ephemeral filesystem, so uploads live in the
    database (validated PNG/JPEG/WEBP/GIF only, size-limited) and are served
    by ``GET /api/v1/boss/images/{id}``.
    """

    __tablename__ = "boss_images"
    __table_args__ = (
        CheckConstraint(
            "content_type IN ('image/png', 'image/jpeg', 'image/webp', 'image/gif')",
            name="content_type",
        ),
        CheckConstraint("size_bytes > 0", name="size_bytes_positive"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    content_type: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    uploaded_by_admin_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )


class Boss(Base):
    __tablename__ = "bosses"
    __table_args__ = (
        CheckConstraint(
            "status IN ('upcoming', 'active', 'defeated', 'expired', 'stopped')",
            name="status",
        ),
        CheckConstraint("total_hp > 0", name="total_hp_positive"),
        CheckConstraint(
            "current_hp >= 0 AND current_hp <= total_hp", name="current_hp_range"
        ),
        CheckConstraint("end_time > start_time", name="end_after_start"),
        CheckConstraint("attack_damage_min >= 1", name="attack_damage_min_positive"),
        CheckConstraint(
            "attack_damage_max >= attack_damage_min", name="attack_damage_max_gte_min"
        ),
        CheckConstraint("max_attack_energy > 0", name="max_attack_energy_positive"),
        CheckConstraint(
            "energy_per_attack > 0 AND energy_per_attack <= max_attack_energy",
            name="energy_per_attack_range",
        ),
        CheckConstraint("energy_regen_seconds > 0", name="energy_regen_seconds_positive"),
        CheckConstraint(
            "attack_cooldown_seconds >= 0", name="attack_cooldown_seconds_non_negative"
        ),
        CheckConstraint(
            "participation_reward >= 0", name="participation_reward_non_negative"
        ),
        CheckConstraint(
            "min_damage_for_participation >= 1",
            name="min_damage_for_participation_positive",
        ),
        CheckConstraint("rank_1_reward >= 0", name="rank_1_reward_non_negative"),
        CheckConstraint("rank_2_reward >= 0", name="rank_2_reward_non_negative"),
        CheckConstraint("rank_3_reward >= 0", name="rank_3_reward_non_negative"),
        CheckConstraint(
            "rank_4_to_10_reward >= 0", name="rank_4_to_10_reward_non_negative"
        ),
        CheckConstraint("total_participants >= 0", name="total_participants_non_negative"),
        CheckConstraint("total_damage >= 0", name="total_damage_non_negative"),
        CheckConstraint("total_attacks >= 0", name="total_attacks_non_negative"),
        # Database-level guarantee: at most one active Boss at any time.
        Index(
            "uq_bosses_single_active",
            "status",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        Index("ix_bosses_status_start_time", "status", "start_time"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_url: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'/assets/kryvex-boss.svg'")
    )
    total_hp: Mapped[int] = mapped_column(BigInteger, nullable=False)
    current_hp: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'upcoming'")
    )
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    defeated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    attack_damage_min: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("10")
    )
    attack_damage_max: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("25")
    )
    max_attack_energy: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("100")
    )
    energy_per_attack: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("1")
    )
    energy_regen_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("60")
    )
    attack_cooldown_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("2")
    )

    participation_reward: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("500")
    )
    min_damage_for_participation: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("1")
    )
    rank_1_reward: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("10000")
    )
    rank_2_reward: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("5000")
    )
    rank_3_reward: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("2500")
    )
    rank_4_to_10_reward: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("1000")
    )

    total_participants: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    total_damage: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    total_attacks: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    rewards_distributed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_by_admin_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("admin_users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )


class BossParticipant(Base):
    __tablename__ = "boss_participants"
    __table_args__ = (
        UniqueConstraint("boss_id", "user_id", name="uq_boss_participants_boss_user"),
        CheckConstraint("current_energy >= 0", name="current_energy_non_negative"),
        CheckConstraint("total_damage >= 0", name="total_damage_non_negative"),
        CheckConstraint("attack_count >= 0", name="attack_count_non_negative"),
        Index(
            "ix_boss_participants_leaderboard",
            "boss_id",
            text("total_damage DESC"),
            text("first_attack_at ASC"),
            "user_id",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    boss_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bosses.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    current_energy: Mapped[int] = mapped_column(Integer, nullable=False)
    last_energy_update: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    last_attack_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    total_damage: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    attack_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    first_attack_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    user: Mapped[User] = relationship()


class BossAttack(Base):
    """Append-only attack log. UPDATE is blocked by a Postgres trigger (rows are
    removed only by ON DELETE CASCADE when a user or Boss is deleted)."""

    __tablename__ = "boss_attacks"
    __table_args__ = (
        UniqueConstraint(
            "boss_id", "user_id", "idempotency_key", name="uq_boss_attacks_idempotency"
        ),
        CheckConstraint("damage_dealt > 0", name="damage_dealt_positive"),
        CheckConstraint("boss_hp_before > 0", name="boss_hp_before_positive"),
        CheckConstraint(
            "boss_hp_after >= 0 AND boss_hp_after = boss_hp_before - damage_dealt",
            name="boss_hp_after_consistent",
        ),
        CheckConstraint("energy_spent > 0", name="energy_spent_positive"),
        Index("ix_boss_attacks_boss_id_created_at", "boss_id", text("created_at DESC")),
        Index(
            "uq_boss_attacks_single_killing_blow",
            "boss_id",
            unique=True,
            postgresql_where=text("is_killing_blow"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    boss_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bosses.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    damage_dealt: Mapped[int] = mapped_column(BigInteger, nullable=False)
    boss_hp_before: Mapped[int] = mapped_column(BigInteger, nullable=False)
    boss_hp_after: Mapped[int] = mapped_column(BigInteger, nullable=False)
    energy_spent: Mapped[int] = mapped_column(Integer, nullable=False)
    energy_after: Mapped[int] = mapped_column(Integer, nullable=False)
    is_killing_blow: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    user: Mapped[User] = relationship()


class BossRewardDistribution(Base):
    __tablename__ = "boss_reward_distributions"
    __table_args__ = (
        UniqueConstraint(
            "boss_id", "user_id", "reward_type", name="uq_boss_reward_distributions_once"
        ),
        CheckConstraint(
            "reward_type IN ('participation', 'leaderboard_rank')", name="reward_type"
        ),
        CheckConstraint("status IN ('pending', 'credited', 'failed')", name="status"),
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint(
            "(reward_type = 'leaderboard_rank' AND rank_position BETWEEN 1 AND 10) "
            "OR (reward_type = 'participation')",
            name="rank_position_valid",
        ),
        CheckConstraint(
            "status <> 'credited' OR transaction_id IS NOT NULL",
            name="credited_has_transaction",
        ),
        Index("ix_boss_reward_distributions_boss_status", "boss_id", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    boss_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bosses.id", ondelete="RESTRICT"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    reward_type: Mapped[str] = mapped_column(Text, nullable=False)
    rank_position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'pending'")
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    transaction_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("transactions.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    credited_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    user: Mapped[User] = relationship()


class BossEventHistory(Base):
    __tablename__ = "boss_event_history"
    __table_args__ = (
        CheckConstraint("actor_type IN ('system', 'admin', 'player')", name="actor_type"),
        Index("ix_boss_event_history_boss_id_created_at", "boss_id", text("created_at DESC")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    boss_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bosses.id", ondelete="CASCADE"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    actor_type: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    details_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )


class TonOrder(Base):
    """A TON in-app purchase order.

    ``comment`` is the unique text the buyer must attach to the on-chain
    transfer. ``tx_hash`` is unique (partial index), so one on-chain payment can
    only ever fund one order, and an order is granted exactly once.
    """

    __tablename__ = "ton_orders"
    __table_args__ = (
        CheckConstraint("amount_nano > 0", name="amount_nano_positive"),
        CheckConstraint("status IN ('pending', 'paid')", name="status"),
        CheckConstraint(
            "(status = 'paid') = (tx_hash IS NOT NULL)",
            name="paid_has_tx_hash",
        ),
        Index("ix_ton_orders_user_id_created_at", "user_id", text("created_at DESC")),
        Index(
            "uq_ton_orders_tx_hash",
            "tx_hash",
            unique=True,
            postgresql_where=text("tx_hash IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    product_code: Mapped[str] = mapped_column(Text, nullable=False)
    amount_nano: Mapped[int] = mapped_column(BigInteger, nullable=False)
    receiver_address: Mapped[str] = mapped_column(Text, nullable=False)
    comment: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'pending'")
    )
    tx_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    tx_lt: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    payer_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    paid_amount_nano: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Instant products are consumed when granted; the 2x auto-earn boost is
    # consumed when it is applied to an earning session (boost_session_id).
    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    boost_session_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("earning_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )

    user: Mapped[User] = relationship()
