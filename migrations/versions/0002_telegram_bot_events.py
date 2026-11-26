"""Record official Telegram bot interactions for social-task verification.

Revision ID: 0002_telegram_bot_events
Revises: 0001_initial
Create Date: 2026-11-26
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0002_telegram_bot_events"
down_revision: Union[str, Sequence[str], None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "telegram_bot_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("user_id", sa.BigInteger(), nullable=True),
        sa.Column("telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column(
            "payload",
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
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.CheckConstraint(
            "event_type IN ('start', 'membership_check')",
            name="event_type",
        ),
        sa.UniqueConstraint(
            "telegram_id",
            "event_type",
            name="uq_telegram_bot_events_telegram_id_type",
        ),
    )
    op.create_index(
        "ix_telegram_bot_events_user_id",
        "telegram_bot_events",
        ["user_id"],
    )
    op.create_index(
        "ix_telegram_bot_events_telegram_id",
        "telegram_bot_events",
        ["telegram_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_telegram_bot_events_telegram_id", table_name="telegram_bot_events")
    op.drop_index("ix_telegram_bot_events_user_id", table_name="telegram_bot_events")
    op.drop_table("telegram_bot_events")
