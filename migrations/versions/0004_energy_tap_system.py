"""Energy-based tap-to-earn: per-user energy columns and energy settings.

Revision ID: 0004_energy_tap_system
Revises: 0003_tap_pace_200ms
Create Date: 2026-11-27

Non-destructive: only ADDs columns (with server defaults so every existing
user starts with full energy) and INSERTs missing system_settings keys with
ON CONFLICT DO NOTHING. The previous published tap-pace defaults
(cooldown 2000/200 ms, 30/300 taps per minute) are replaced by the energy
defaults (cooldown 0 ms, 1000 taps per minute). Existing balances, transactions, taps and admin
customizations are never modified. ``total_valid_taps`` / ``total_tap_points``
are backfilled from the existing immutable taps table so lifetime stats are
preserved.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004_energy_tap_system"
down_revision: Union[str, Sequence[str], None] = "0003_tap_pace_200ms"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COOLDOWN_DESC = (
    "Minimum interval between valid taps, in milliseconds. "
    "Default is 0 (no cooldown); tapping is limited by energy. "
    "Admins may set a positive value to enforce a cooldown."
)
MAX_TPM_DESC = (
    "Maximum valid taps accepted in any rolling 60-second window. "
    "Default is 1000 so rapid tapping through the full energy pool is "
    "never falsely rate-limited while scripted spam is still capped."
)
OLD_COOLDOWN_DESC = (
    "Minimum interval between valid taps, in milliseconds. "
    "Default is 200 ms (0.2 seconds) so regular tapping is not delayed."
)
OLD_MAX_TPM_DESC = (
    "Maximum valid taps accepted in any rolling 60-second window. "
    "Default is 300 so a steady 0.2-second pace is never rate-limited."
)

ENERGY_SETTINGS: list[tuple[str, str, str]] = [
    ("max_energy", "1000", "Maximum tap energy a user can hold."),
    ("energy_per_tap", "1", "Energy consumed by each valid tap."),
    (
        "energy_regen_seconds",
        "3",
        "Seconds needed to regenerate 1 energy (server timestamps only).",
    ),
    ("tapping_enabled", "true", "Global switch: when false, taps are rejected."),
    ("tap_reward_points", "1", "Points awarded for each valid tap."),
    (
        "tap_cooldown_ms",
        "0",
        COOLDOWN_DESC,
    ),
    (
        "max_taps_per_minute",
        "1000",
        MAX_TPM_DESC,
    ),
    (
        "daily_tap_limit",
        "null",
        "Maximum valid taps a user can be rewarded for per calendar day. "
        "Null means unlimited; pace is limited by tap_cooldown_ms and "
        "max_taps_per_minute.",
    ),
]

NEW_KEYS = ("max_energy", "energy_per_tap", "energy_regen_seconds", "tapping_enabled")


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("current_energy", sa.Integer(), nullable=False, server_default=sa.text("1000")),
    )
    op.add_column(
        "users",
        sa.Column("max_energy", sa.Integer(), nullable=False, server_default=sa.text("1000")),
    )
    op.add_column(
        "users",
        sa.Column(
            "last_energy_update",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
    )
    op.add_column(
        "users",
        sa.Column("last_valid_tap", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("total_valid_taps", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
    )
    op.add_column(
        "users",
        sa.Column("total_tap_points", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
    )
    op.create_check_constraint(
        op.f("ck_users_current_energy_non_negative"), "users", "current_energy >= 0"
    )
    op.create_check_constraint(
        op.f("ck_users_max_energy_positive"), "users", "max_energy > 0")
    op.create_check_constraint(
        op.f("ck_users_total_valid_taps_non_negative"), "users", "total_valid_taps >= 0"
    )
    op.create_check_constraint(
        op.f("ck_users_total_tap_points_non_negative"), "users", "total_tap_points >= 0"
    )

    # Preserve lifetime tap stats from the existing immutable taps table.
    op.execute(
        sa.text(
            """
            UPDATE users AS u
            SET total_valid_taps = agg.taps,
                total_tap_points = agg.points,
                last_valid_tap = agg.last_tap
            FROM (
                SELECT user_id,
                       COALESCE(SUM(tap_count), 0) AS taps,
                       COALESCE(SUM(points_awarded), 0) AS points,
                       MAX(created_at) AS last_tap
                FROM taps
                GROUP BY user_id
            ) AS agg
            WHERE agg.user_id = u.id
            """
        )
    )

    # Energy now limits tapping, so the old published cooldown defaults
    # (2000 ms / 200 ms) become 0 and the per-minute cap (30 / 300) becomes
    # 1000. Any other admin-customised value is left untouched.
    op.execute(
        sa.text(
            """
            UPDATE system_settings
            SET value = '0'::jsonb, description = :description, updated_at = NOW()
            WHERE key = 'tap_cooldown_ms'
              AND value IN ('2000'::jsonb, '"2000"'::jsonb, '200'::jsonb, '"200"'::jsonb)
            """
        ).bindparams(description=COOLDOWN_DESC)
    )
    op.execute(
        sa.text(
            """
            UPDATE system_settings
            SET value = '1000'::jsonb, description = :description, updated_at = NOW()
            WHERE key = 'max_taps_per_minute'
              AND value IN ('30'::jsonb, '"30"'::jsonb, '300'::jsonb, '"300"'::jsonb)
            """
        ).bindparams(description=MAX_TPM_DESC)
    )

    # Only fill in keys that are missing; never overwrite admin values.
    for key, value, description in ENERGY_SETTINGS:
        op.execute(
            sa.text(
                """
                INSERT INTO system_settings (key, value, description, updated_at)
                VALUES (:key, CAST(:value AS jsonb), :description, NOW())
                ON CONFLICT (key) DO NOTHING
                """
            ).bindparams(key=key, value=value, description=description)
        )


def downgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE system_settings
            SET value = '200'::jsonb, description = :description, updated_at = NOW()
            WHERE key = 'tap_cooldown_ms' AND value IN ('0'::jsonb, '"0"'::jsonb)
            """
        ).bindparams(description=OLD_COOLDOWN_DESC)
    )
    op.execute(
        sa.text(
            """
            UPDATE system_settings
            SET value = '300'::jsonb, description = :description, updated_at = NOW()
            WHERE key = 'max_taps_per_minute' AND value IN ('1000'::jsonb, '"1000"'::jsonb)
            """
        ).bindparams(description=OLD_MAX_TPM_DESC)
    )
    op.execute(
        sa.text("DELETE FROM system_settings WHERE key = ANY(:keys)").bindparams(
            sa.bindparam("keys", value=list(NEW_KEYS), type_=sa.ARRAY(sa.Text()))
        )
    )
    for name in (
        "ck_users_total_tap_points_non_negative",
        "ck_users_total_valid_taps_non_negative",
        "ck_users_max_energy_positive",
        "ck_users_current_energy_non_negative",
    ):
        op.drop_constraint(op.f(name), "users", type_="check")
    for column in (
        "total_tap_points",
        "total_valid_taps",
        "last_valid_tap",
        "last_energy_update",
        "max_energy",
        "current_energy",
    ):
        op.drop_column("users", column)
