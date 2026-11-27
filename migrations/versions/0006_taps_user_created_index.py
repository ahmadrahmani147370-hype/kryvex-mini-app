"""Index taps by (user_id, created_at) for the per-minute tap rate check.

Revision ID: 0006_taps_user_created_index
Revises: 0005_boss_battle_system
Create Date: 2026-11-27

The Mini App now sends one request (one ``taps`` row) per tap, and every tap
checks the rolling one-minute rate limit. This index keeps that lookup an
index range scan. Non-destructive: only an index is created; no data changes.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0006_taps_user_created_index"
down_revision: Union[str, None] = "0005_boss_battle_system"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_taps_user_id_created_at ON taps (user_id, created_at)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_taps_user_id_created_at")
