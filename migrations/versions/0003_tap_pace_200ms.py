"""Update default tap pace from 2000ms/30 tpm to 200ms/300 tpm.

Revision ID: 0003_tap_pace_200ms
Revises: 0002_telegram_bot_events
Create Date: 2026-11-27

This data migration only rewrites system_settings rows that are still at the
old published defaults (2000 / 30). Later admin customizations are left
untouched. Fresh databases are empty at this point; seed.py inserts the new
defaults afterwards.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003_tap_pace_200ms"
down_revision: Union[str, Sequence[str], None] = "0002_telegram_bot_events"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COOLDOWN_DESC = (
    "Minimum interval between valid taps, in milliseconds. "
    "Default is 200 ms (0.2 seconds) so regular tapping is not delayed."
)
MAX_TPM_DESC = (
    "Maximum valid taps accepted in any rolling 60-second window. "
    "Default is 300 so a steady 0.2-second pace is never rate-limited."
)
OLD_COOLDOWN_DESC = (
    "Minimum interval between valid taps, in milliseconds. "
    "Used to keep unlimited tapping on a slow, anti-automation pace."
)
OLD_MAX_TPM_DESC = "Maximum valid taps accepted in any rolling 60-second window."


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE system_settings
            SET value = '200'::jsonb,
                description = :description,
                updated_at = NOW()
            WHERE key = 'tap_cooldown_ms'
              AND value IN ('2000'::jsonb, '"2000"'::jsonb)
            """
        ).bindparams(description=COOLDOWN_DESC)
    )
    op.execute(
        sa.text(
            """
            UPDATE system_settings
            SET value = '300'::jsonb,
                description = :description,
                updated_at = NOW()
            WHERE key = 'max_taps_per_minute'
              AND value IN ('30'::jsonb, '"30"'::jsonb)
            """
        ).bindparams(description=MAX_TPM_DESC)
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE system_settings
            SET value = '2000'::jsonb,
                description = :description,
                updated_at = NOW()
            WHERE key = 'tap_cooldown_ms'
              AND value IN ('200'::jsonb, '"200"'::jsonb)
            """
        ).bindparams(description=OLD_COOLDOWN_DESC)
    )
    op.execute(
        sa.text(
            """
            UPDATE system_settings
            SET value = '30'::jsonb,
                description = :description,
                updated_at = NOW()
            WHERE key = 'max_taps_per_minute'
              AND value IN ('300'::jsonb, '"300"'::jsonb)
            """
        ).bindparams(description=OLD_MAX_TPM_DESC)
    )
