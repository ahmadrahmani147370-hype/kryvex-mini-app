"""Initial KRYVEX PostgreSQL schema (15 tables, immutable ledger triggers).

Revision ID: 0001_initial
Revises:
Create Date: 2026-11-26
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001_initial"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

IMMUTABLE_FUNCTION = """
CREATE OR REPLACE FUNCTION kryvex_prevent_relation_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION '% is immutable: UPDATE and DELETE are not allowed', TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';
END;
$$;
"""


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("username", sa.Text(), nullable=True),
        sa.Column("first_name", sa.Text(), nullable=True),
        sa.Column("last_name", sa.Text(), nullable=True),
        sa.Column("referral_code", sa.Text(), nullable=False),
        sa.Column("referred_by_user_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'active'"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column("last_active_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('active', 'suspended', 'banned')",
            name="ck_users_status",
        ),
        sa.ForeignKeyConstraint(
            ["referred_by_user_id"],
            ["users.id"],
            name="fk_users_referred_by_user_id_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("telegram_id", name="uq_users_telegram_id"),
        sa.UniqueConstraint("referral_code", name="uq_users_referral_code"),
    )
    op.create_index(
        "ix_users_referred_by_user_id", "users", ["referred_by_user_id"]
    )

    op.create_table(
        "balances",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "current_points",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "total_earned",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "total_taps",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.CheckConstraint(
            "current_points >= 0", name="ck_balances_current_points_non_negative"
        ),
        sa.CheckConstraint(
            "total_earned >= 0", name="ck_balances_total_earned_non_negative"
        ),
        sa.CheckConstraint(
            "total_taps >= 0", name="ck_balances_total_taps_non_negative"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_balances_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name="pk_balances"),
    )

    op.create_table(
        "transactions",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("tx_type", sa.Text(), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("balance_after", sa.BigInteger(), nullable=False),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'completed'"),
        ),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.CheckConstraint("amount <> 0", name="ck_transactions_amount_not_zero"),
        sa.CheckConstraint(
            "balance_after >= 0", name="ck_transactions_balance_after_non_negative"
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'completed', 'reversed', 'rejected')",
            name="ck_transactions_status",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_transactions_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_transactions"),
        sa.UniqueConstraint("idempotency_key", name="uq_transactions_idempotency_key"),
    )
    # Composite index also covers lookups by user_id (leftmost prefix).
    op.create_index(
        "ix_transactions_user_id_created_at",
        "transactions",
        ["user_id", sa.text("created_at DESC")],
    )

    op.create_table(
        "taps",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("tap_date", sa.Date(), nullable=False),
        sa.Column("tap_count", sa.Integer(), nullable=False),
        sa.Column("points_awarded", sa.BigInteger(), nullable=False),
        sa.Column("client_batch_id", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.CheckConstraint("tap_count > 0", name="ck_taps_tap_count_positive"),
        sa.CheckConstraint(
            "points_awarded > 0", name="ck_taps_points_awarded_positive"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_taps_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_taps"),
        sa.UniqueConstraint("client_batch_id", name="uq_taps_client_batch_id"),
    )
    op.create_index("ix_taps_user_id_tap_date", "taps", ["user_id", "tap_date"])

    op.create_table(
        "earning_sessions",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "hourly_rate",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("100"),
        ),
        sa.Column(
            "max_hours", sa.Integer(), nullable=False, server_default=sa.text("8")
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "points_collected",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'active'"),
        ),
        sa.CheckConstraint(
            "hourly_rate > 0", name="ck_earning_sessions_hourly_rate_positive"
        ),
        sa.CheckConstraint(
            "max_hours > 0", name="ck_earning_sessions_max_hours_positive"
        ),
        sa.CheckConstraint(
            "points_collected >= 0",
            name="ck_earning_sessions_points_collected_non_negative",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'collected', 'expired')",
            name="ck_earning_sessions_status",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_earning_sessions_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_earning_sessions"),
    )
    op.create_index("ix_earning_sessions_user_id", "earning_sessions", ["user_id"])
    op.execute(
        """
        CREATE UNIQUE INDEX uq_earning_sessions_one_active_per_user
        ON earning_sessions (user_id)
        WHERE status = 'active'
        """
    )

    op.create_table(
        "tasks",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("reward_points", sa.BigInteger(), nullable=False),
        sa.Column(
            "is_repeatable_daily",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.CheckConstraint(
            "category IN ('daily', 'mission', 'social', 'custom')",
            name="ck_tasks_category",
        ),
        sa.CheckConstraint(
            "reward_points >= 0", name="ck_tasks_reward_points_non_negative"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_tasks"),
        sa.UniqueConstraint("slug", name="uq_tasks_slug"),
    )

    op.create_table(
        "admin_users",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("username", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=True),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column(
            "role", sa.Text(), nullable=False, server_default=sa.text("'admin'")
        ),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.CheckConstraint(
            "role IN ('superadmin', 'admin', 'moderator')",
            name="ck_admin_users_role",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_admin_users"),
        sa.UniqueConstraint("username", name="uq_admin_users_username"),
        sa.UniqueConstraint("email", name="uq_admin_users_email"),
    )

    op.create_table(
        "task_claims",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("task_id", sa.BigInteger(), nullable=False),
        sa.Column("claim_period_key", sa.Text(), nullable=False),
        sa.Column("points_awarded", sa.BigInteger(), nullable=False),
        sa.Column("transaction_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "claimed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.CheckConstraint(
            "points_awarded > 0", name="ck_task_claims_points_awarded_positive"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_task_claims_user_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            name="fk_task_claims_task_id_tasks",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["transaction_id"],
            ["transactions.id"],
            name="fk_task_claims_transaction_id_transactions",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_task_claims"),
        sa.UniqueConstraint(
            "user_id",
            "task_id",
            "claim_period_key",
            name="uq_task_claims_user_task_period",
        ),
    )
    op.create_index("ix_task_claims_user_id", "task_claims", ["user_id"])
    op.create_index("ix_task_claims_task_id", "task_claims", ["task_id"])

    op.create_table(
        "social_accounts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("platform", sa.Text(), nullable=False),
        sa.Column(
            "account_name",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'KRYVEX Bot'"),
        ),
        sa.Column("account_url", sa.Text(), nullable=True),
        sa.Column("bot_username", sa.Text(), nullable=True),
        sa.Column(
            "reward_points",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("1000"),
        ),
        sa.Column("verification_mode", sa.Text(), nullable=False),
        sa.Column(
            "is_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.CheckConstraint(
            "platform IN ('youtube', 'x', 'tiktok', 'telegram')",
            name="ck_social_accounts_platform",
        ),
        sa.CheckConstraint(
            "reward_points >= 0",
            name="ck_social_accounts_reward_points_non_negative",
        ),
        sa.CheckConstraint(
            "verification_mode IN ("
            "'backend_bot_check', 'official_api', 'manual_review', "
            "'unavailable_for_auto_verification')",
            name="ck_social_accounts_verification_mode",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_social_accounts"),
        sa.UniqueConstraint("platform", name="uq_social_accounts_platform"),
    )

    op.create_table(
        "social_task_verifications",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("social_account_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'not_started'"),
        ),
        sa.Column(
            "evidence",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reviewed_by_admin_id", sa.BigInteger(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
        sa.Column("reward_transaction_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.CheckConstraint(
            "status IN ("
            "'not_started', 'pending_verification', 'verified', 'rejected', "
            "'unavailable_for_auto_verification')",
            name="ck_social_task_verifications_status",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_social_task_verifications_user_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["social_account_id"],
            ["social_accounts.id"],
            name="fk_social_task_verifications_social_account_id_social_accounts",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by_admin_id"],
            ["admin_users.id"],
            name="fk_social_task_verifications_reviewed_by_admin_id_admin_users",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["reward_transaction_id"],
            ["transactions.id"],
            name="fk_social_task_verifications_reward_transaction_id_transactions",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_social_task_verifications"),
        sa.UniqueConstraint(
            "user_id",
            "social_account_id",
            name="uq_social_task_verifications_user_account",
        ),
    )
    op.create_index(
        "ix_social_task_verifications_user_id",
        "social_task_verifications",
        ["user_id"],
    )
    op.create_index(
        "ix_social_task_verifications_social_account_id",
        "social_task_verifications",
        ["social_account_id"],
    )

    op.create_table(
        "referrals",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("referrer_user_id", sa.BigInteger(), nullable=False),
        sa.Column("referred_user_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column(
            "active_days_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("qualified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "reward_points",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("2000"),
        ),
        sa.Column("reward_transaction_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "qualification_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'qualified', 'rewarded', 'flagged_abuse', 'rejected')",
            name="ck_referrals_status",
        ),
        sa.CheckConstraint(
            "active_days_count >= 0",
            name="ck_referrals_active_days_count_non_negative",
        ),
        sa.CheckConstraint(
            "reward_points >= 0", name="ck_referrals_reward_points_non_negative"
        ),
        sa.CheckConstraint(
            "referrer_user_id <> referred_user_id",
            name="ck_referrals_no_self_referral",
        ),
        sa.ForeignKeyConstraint(
            ["referrer_user_id"],
            ["users.id"],
            name="fk_referrals_referrer_user_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["referred_user_id"],
            ["users.id"],
            name="fk_referrals_referred_user_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reward_transaction_id"],
            ["transactions.id"],
            name="fk_referrals_reward_transaction_id_transactions",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_referrals"),
        sa.UniqueConstraint("referred_user_id", name="uq_referrals_referred_user_id"),
    )
    op.create_index(
        "ix_referrals_referrer_user_id", "referrals", ["referrer_user_id"]
    )

    op.create_table(
        "daily_checkins",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("checkin_date", sa.Date(), nullable=False),
        sa.Column("streak_day", sa.Integer(), nullable=False),
        sa.Column("points_awarded", sa.BigInteger(), nullable=False),
        sa.Column("transaction_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "claimed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.CheckConstraint(
            "streak_day >= 1", name="ck_daily_checkins_streak_day_positive"
        ),
        sa.CheckConstraint(
            "points_awarded > 0", name="ck_daily_checkins_points_awarded_positive"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_daily_checkins_user_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["transaction_id"],
            ["transactions.id"],
            name="fk_daily_checkins_transaction_id_transactions",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_daily_checkins"),
        sa.UniqueConstraint(
            "user_id", "checkin_date", name="uq_daily_checkins_user_date"
        ),
    )
    op.create_index("ix_daily_checkins_user_id", "daily_checkins", ["user_id"])

    op.create_table(
        "fraud_scores",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "risk_level",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'low'"),
        ),
        sa.Column(
            "signals",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "requires_manual_review",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.CheckConstraint(
            "score >= 0 AND score <= 100", name="ck_fraud_scores_score_bounds"
        ),
        sa.CheckConstraint(
            "risk_level IN ('low', 'medium', 'high', 'critical')",
            name="ck_fraud_scores_risk_level",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_fraud_scores_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_fraud_scores"),
        sa.UniqueConstraint("user_id", name="uq_fraud_scores_user_id"),
    )

    op.create_table(
        "admin_audit_logs",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("admin_user_id", sa.BigInteger(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("target_type", sa.Text(), nullable=False),
        sa.Column("target_id", sa.Text(), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("ip_address", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.ForeignKeyConstraint(
            ["admin_user_id"],
            ["admin_users.id"],
            name="fk_admin_audit_logs_admin_user_id_admin_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_admin_audit_logs"),
    )
    op.create_index(
        "ix_admin_audit_logs_admin_user_id", "admin_audit_logs", ["admin_user_id"]
    )
    op.create_index(
        "ix_admin_audit_logs_created_at",
        "admin_audit_logs",
        [sa.text("created_at DESC")],
    )

    op.create_table(
        "system_settings",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("value", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("updated_by_admin_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.ForeignKeyConstraint(
            ["updated_by_admin_id"],
            ["admin_users.id"],
            name="fk_system_settings_updated_by_admin_id_admin_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("key", name="pk_system_settings"),
    )

    op.execute(IMMUTABLE_FUNCTION)
    op.execute(
        """
        CREATE TRIGGER trg_transactions_immutable
        BEFORE UPDATE OR DELETE ON transactions
        FOR EACH ROW
        EXECUTE FUNCTION kryvex_prevent_relation_mutation()
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_admin_audit_logs_immutable
        BEFORE UPDATE OR DELETE ON admin_audit_logs
        FOR EACH ROW
        EXECUTE FUNCTION kryvex_prevent_relation_mutation()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_admin_audit_logs_immutable ON admin_audit_logs")
    op.execute("DROP TRIGGER IF EXISTS trg_transactions_immutable ON transactions")
    op.execute("DROP FUNCTION IF EXISTS kryvex_prevent_relation_mutation()")

    op.drop_table("system_settings")
    op.drop_index("ix_admin_audit_logs_created_at", table_name="admin_audit_logs")
    op.drop_index("ix_admin_audit_logs_admin_user_id", table_name="admin_audit_logs")
    op.drop_table("admin_audit_logs")
    op.drop_table("fraud_scores")
    op.drop_index("ix_daily_checkins_user_id", table_name="daily_checkins")
    op.drop_table("daily_checkins")
    op.drop_index("ix_referrals_referrer_user_id", table_name="referrals")
    op.drop_table("referrals")
    op.drop_index(
        "ix_social_task_verifications_social_account_id",
        table_name="social_task_verifications",
    )
    op.drop_index(
        "ix_social_task_verifications_user_id",
        table_name="social_task_verifications",
    )
    op.drop_table("social_task_verifications")
    op.drop_table("social_accounts")
    op.drop_index("ix_task_claims_task_id", table_name="task_claims")
    op.drop_index("ix_task_claims_user_id", table_name="task_claims")
    op.drop_table("task_claims")
    op.drop_table("admin_users")
    op.drop_table("tasks")
    op.execute("DROP INDEX IF EXISTS uq_earning_sessions_one_active_per_user")
    op.drop_index("ix_earning_sessions_user_id", table_name="earning_sessions")
    op.drop_table("earning_sessions")
    op.drop_index("ix_taps_user_id_tap_date", table_name="taps")
    op.drop_table("taps")
    op.drop_index("ix_transactions_user_id_created_at", table_name="transactions")
    op.drop_table("transactions")
    op.drop_table("balances")
    op.drop_index("ix_users_referred_by_user_id", table_name="users")
    op.drop_table("users")
