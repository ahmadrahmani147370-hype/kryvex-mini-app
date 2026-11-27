"""Global multiplayer Boss Battle tables.

Revision ID: 0005_boss_battle_system
Revises: 0004_energy_tap_system
Create Date: 2026-11-27

Non-destructive: only CREATEs new tables, indexes and an immutability
trigger on ``boss_attacks``. No existing table (users, balances,
transactions, tasks, referrals, ...) is altered, so every existing balance,
account and ledger row is preserved. Boss rewards are written through the
existing immutable ``transactions`` ledger.

Tables:
* bosses                      – one row per Boss (HP, schedule, energy/damage/reward rules,
                                denormalised counters). Partial unique index guarantees a
                                single ``active`` Boss at the database level.
* boss_participants           – per (boss, user) attack energy, cooldown and damage stats
                                (the leaderboard source).
* boss_attacks                – immutable attack log with per-user idempotency keys and a
                                partial unique index allowing exactly one killing blow.
* boss_reward_distributions   – one row per (boss, user, reward_type); UNIQUE so duplicate
                                payouts are structurally impossible.
* boss_event_history          – lifecycle audit trail.
* boss_images                 – admin-uploaded artwork (stored in Postgres because Render's
                                filesystem is ephemeral).
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_boss_battle_system"
down_revision: Union[str, Sequence[str], None] = "0004_energy_tap_system"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _ts(name: str, nullable: bool = False, default: bool = True) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.text("NOW()") if default and not nullable else None,
    )


def upgrade() -> None:
    op.create_table(
        "boss_images",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("content_type", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column(
            "uploaded_by_admin_id",
            sa.BigInteger(),
            sa.ForeignKey("admin_users.id", ondelete="SET NULL", name="fk_boss_images_uploaded_by_admin_id_admin_users"),
            nullable=True,
        ),
        _ts("created_at"),
        sa.CheckConstraint(
            "content_type IN ('image/png', 'image/jpeg', 'image/webp', 'image/gif')",
            name="ck_boss_images_content_type",
        ),
        sa.CheckConstraint("size_bytes > 0", name="ck_boss_images_size_bytes_positive"),
        sa.PrimaryKeyConstraint("id", name="pk_boss_images"),
        sa.UniqueConstraint("sha256", name="uq_boss_images_sha256"),
    )

    op.create_table(
        "bosses",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("image_url", sa.Text(), nullable=False, server_default=sa.text("'/assets/kryvex-boss.svg'")),
        sa.Column("total_hp", sa.BigInteger(), nullable=False),
        sa.Column("current_hp", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'upcoming'")),
        sa.Column("start_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("defeated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attack_damage_min", sa.Integer(), nullable=False, server_default=sa.text("10")),
        sa.Column("attack_damage_max", sa.Integer(), nullable=False, server_default=sa.text("25")),
        sa.Column("max_attack_energy", sa.Integer(), nullable=False, server_default=sa.text("100")),
        sa.Column("energy_per_attack", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("energy_regen_seconds", sa.Integer(), nullable=False, server_default=sa.text("60")),
        sa.Column("attack_cooldown_seconds", sa.Integer(), nullable=False, server_default=sa.text("2")),
        sa.Column("participation_reward", sa.BigInteger(), nullable=False, server_default=sa.text("500")),
        sa.Column("min_damage_for_participation", sa.BigInteger(), nullable=False, server_default=sa.text("1")),
        sa.Column("rank_1_reward", sa.BigInteger(), nullable=False, server_default=sa.text("10000")),
        sa.Column("rank_2_reward", sa.BigInteger(), nullable=False, server_default=sa.text("5000")),
        sa.Column("rank_3_reward", sa.BigInteger(), nullable=False, server_default=sa.text("2500")),
        sa.Column("rank_4_to_10_reward", sa.BigInteger(), nullable=False, server_default=sa.text("1000")),
        sa.Column("total_participants", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("total_damage", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("total_attacks", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("rewards_distributed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_by_admin_id",
            sa.BigInteger(),
            sa.ForeignKey("admin_users.id", ondelete="SET NULL", name="fk_bosses_created_by_admin_id_admin_users"),
            nullable=True,
        ),
        _ts("created_at"),
        _ts("updated_at"),
        sa.PrimaryKeyConstraint("id", name="pk_bosses"),
        sa.CheckConstraint(
            "status IN ('upcoming', 'active', 'defeated', 'expired', 'stopped')",
            name="ck_bosses_status",
        ),
        sa.CheckConstraint("total_hp > 0", name="ck_bosses_total_hp_positive"),
        sa.CheckConstraint("current_hp >= 0 AND current_hp <= total_hp", name="ck_bosses_current_hp_range"),
        sa.CheckConstraint("end_time > start_time", name="ck_bosses_end_after_start"),
        sa.CheckConstraint("attack_damage_min >= 1", name="ck_bosses_attack_damage_min_positive"),
        sa.CheckConstraint("attack_damage_max >= attack_damage_min", name="ck_bosses_attack_damage_max_gte_min"),
        sa.CheckConstraint("max_attack_energy > 0", name="ck_bosses_max_attack_energy_positive"),
        sa.CheckConstraint(
            "energy_per_attack > 0 AND energy_per_attack <= max_attack_energy",
            name="ck_bosses_energy_per_attack_range",
        ),
        sa.CheckConstraint("energy_regen_seconds > 0", name="ck_bosses_energy_regen_seconds_positive"),
        sa.CheckConstraint("attack_cooldown_seconds >= 0", name="ck_bosses_attack_cooldown_seconds_non_negative"),
        sa.CheckConstraint("participation_reward >= 0", name="ck_bosses_participation_reward_non_negative"),
        sa.CheckConstraint(
            "min_damage_for_participation >= 1", name="ck_bosses_min_damage_for_participation_positive"
        ),
        sa.CheckConstraint("rank_1_reward >= 0", name="ck_bosses_rank_1_reward_non_negative"),
        sa.CheckConstraint("rank_2_reward >= 0", name="ck_bosses_rank_2_reward_non_negative"),
        sa.CheckConstraint("rank_3_reward >= 0", name="ck_bosses_rank_3_reward_non_negative"),
        sa.CheckConstraint("rank_4_to_10_reward >= 0", name="ck_bosses_rank_4_to_10_reward_non_negative"),
        sa.CheckConstraint("total_participants >= 0", name="ck_bosses_total_participants_non_negative"),
        sa.CheckConstraint("total_damage >= 0", name="ck_bosses_total_damage_non_negative"),
        sa.CheckConstraint("total_attacks >= 0", name="ck_bosses_total_attacks_non_negative"),
    )
    op.create_index(
        "uq_bosses_single_active",
        "bosses",
        ["status"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index("ix_bosses_status_start_time", "bosses", ["status", "start_time"])

    op.create_table(
        "boss_participants",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("boss_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("current_energy", sa.Integer(), nullable=False),
        _ts("last_energy_update"),
        sa.Column("last_attack_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("total_damage", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("attack_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("first_attack_at", sa.DateTime(timezone=True), nullable=True),
        _ts("created_at"),
        _ts("updated_at"),
        sa.PrimaryKeyConstraint("id", name="pk_boss_participants"),
        sa.ForeignKeyConstraint(["boss_id"], ["bosses.id"], ondelete="CASCADE", name="fk_boss_participants_boss_id_bosses"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE", name="fk_boss_participants_user_id_users"),
        sa.UniqueConstraint("boss_id", "user_id", name="uq_boss_participants_boss_user"),
        sa.CheckConstraint("current_energy >= 0", name="ck_boss_participants_current_energy_non_negative"),
        sa.CheckConstraint("total_damage >= 0", name="ck_boss_participants_total_damage_non_negative"),
        sa.CheckConstraint("attack_count >= 0", name="ck_boss_participants_attack_count_non_negative"),
    )
    op.create_index("ix_boss_participants_user_id", "boss_participants", ["user_id"])
    op.create_index(
        "ix_boss_participants_leaderboard",
        "boss_participants",
        ["boss_id", sa.text("total_damage DESC"), sa.text("first_attack_at ASC"), "user_id"],
    )

    op.create_table(
        "boss_attacks",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("boss_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("damage_dealt", sa.BigInteger(), nullable=False),
        sa.Column("boss_hp_before", sa.BigInteger(), nullable=False),
        sa.Column("boss_hp_after", sa.BigInteger(), nullable=False),
        sa.Column("energy_spent", sa.Integer(), nullable=False),
        sa.Column("energy_after", sa.Integer(), nullable=False),
        sa.Column("is_killing_blow", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        _ts("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_boss_attacks"),
        sa.ForeignKeyConstraint(["boss_id"], ["bosses.id"], ondelete="CASCADE", name="fk_boss_attacks_boss_id_bosses"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE", name="fk_boss_attacks_user_id_users"),
        sa.UniqueConstraint("boss_id", "user_id", "idempotency_key", name="uq_boss_attacks_idempotency"),
        sa.CheckConstraint("damage_dealt > 0", name="ck_boss_attacks_damage_dealt_positive"),
        sa.CheckConstraint("boss_hp_before > 0", name="ck_boss_attacks_boss_hp_before_positive"),
        sa.CheckConstraint(
            "boss_hp_after >= 0 AND boss_hp_after = boss_hp_before - damage_dealt",
            name="ck_boss_attacks_boss_hp_after_consistent",
        ),
        sa.CheckConstraint("energy_spent > 0", name="ck_boss_attacks_energy_spent_positive"),
    )
    op.create_index("ix_boss_attacks_user_id", "boss_attacks", ["user_id"])
    op.create_index("ix_boss_attacks_boss_id_created_at", "boss_attacks", ["boss_id", sa.text("created_at DESC")])
    op.create_index(
        "uq_boss_attacks_single_killing_blow",
        "boss_attacks",
        ["boss_id"],
        unique=True,
        postgresql_where=sa.text("is_killing_blow"),
    )
    # Attack log is append-only (same trigger function as transactions / audit logs).
    op.execute(
        """
        CREATE TRIGGER trg_boss_attacks_immutable
        BEFORE UPDATE ON boss_attacks
        FOR EACH ROW
        EXECUTE FUNCTION kryvex_prevent_relation_mutation()
        """
    )

    op.create_table(
        "boss_reward_distributions",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("boss_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("reward_type", sa.Text(), nullable=False),
        sa.Column("rank_position", sa.Integer(), nullable=True),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("transaction_id", sa.BigInteger(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        _ts("created_at"),
        sa.Column("credited_at", sa.DateTime(timezone=True), nullable=True),
        _ts("updated_at"),
        sa.PrimaryKeyConstraint("id", name="pk_boss_reward_distributions"),
        sa.ForeignKeyConstraint(["boss_id"], ["bosses.id"], ondelete="RESTRICT", name="fk_boss_reward_distributions_boss_id_bosses"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT", name="fk_boss_reward_distributions_user_id_users"),
        sa.ForeignKeyConstraint(
            ["transaction_id"], ["transactions.id"], ondelete="RESTRICT",
            name="fk_boss_reward_distributions_transaction_id_transactions",
        ),
        sa.UniqueConstraint("boss_id", "user_id", "reward_type", name="uq_boss_reward_distributions_once"),
        sa.UniqueConstraint("transaction_id", name="uq_boss_reward_distributions_transaction_id"),
        sa.CheckConstraint(
            "reward_type IN ('participation', 'leaderboard_rank')",
            name="ck_boss_reward_distributions_reward_type",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'credited', 'failed')", name="ck_boss_reward_distributions_status"
        ),
        sa.CheckConstraint("amount > 0", name="ck_boss_reward_distributions_amount_positive"),
        sa.CheckConstraint(
            "(reward_type = 'leaderboard_rank' AND rank_position BETWEEN 1 AND 10) "
            "OR (reward_type = 'participation')",
            name="ck_boss_reward_distributions_rank_position_valid",
        ),
        sa.CheckConstraint(
            "status <> 'credited' OR transaction_id IS NOT NULL",
            name="ck_boss_reward_distributions_credited_has_transaction",
        ),
    )
    op.create_index("ix_boss_reward_distributions_user_id", "boss_reward_distributions", ["user_id"])
    op.create_index(
        "ix_boss_reward_distributions_boss_status", "boss_reward_distributions", ["boss_id", "status"]
    )

    op.create_table(
        "boss_event_history",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("boss_id", sa.BigInteger(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("actor_type", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.BigInteger(), nullable=True),
        sa.Column("details_json", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        _ts("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_boss_event_history"),
        sa.ForeignKeyConstraint(["boss_id"], ["bosses.id"], ondelete="CASCADE", name="fk_boss_event_history_boss_id_bosses"),
        sa.CheckConstraint(
            "actor_type IN ('system', 'admin', 'player')", name="ck_boss_event_history_actor_type"
        ),
    )
    op.create_index(
        "ix_boss_event_history_boss_id_created_at", "boss_event_history", ["boss_id", sa.text("created_at DESC")]
    )


def downgrade() -> None:
    # Only the Boss Battle tables are dropped. Rewards already credited stay in the
    # immutable transactions ledger and in users' balances.
    op.drop_table("boss_event_history")
    op.drop_table("boss_reward_distributions")
    op.execute("DROP TRIGGER IF EXISTS trg_boss_attacks_immutable ON boss_attacks")
    op.drop_table("boss_attacks")
    op.drop_table("boss_participants")
    op.drop_index("ix_bosses_status_start_time", table_name="bosses")
    op.drop_index("uq_bosses_single_active", table_name="bosses")
    op.drop_table("bosses")
    op.drop_table("boss_images")
