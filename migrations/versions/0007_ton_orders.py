"""TON in-app purchase orders.

Revision ID: 0007_ton_orders
Revises: 0006_taps_user_created_index
Create Date: 2026-12-02

Non-destructive: CREATEs the ``ton_orders`` table and its indexes, and adds two
nullable/defaulted columns (existing rows keep working unchanged):

* ``users.pro_until``                  – KRYVEX Pro expiry (NULL = not Pro).
* ``earning_sessions.rate_multiplier`` – 1 normally, 2 when a boost doubled the rate.

* ``comment`` is unique: each order has its own payment comment.
* ``uq_ton_orders_tx_hash`` (partial, unique) makes it structurally impossible
  for one on-chain transaction to be credited to two orders.
* ``paid_has_tx_hash`` keeps ``status`` and ``tx_hash`` consistent.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007_ton_orders"
down_revision: Union[str, None] = "0006_taps_user_created_index"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("pro_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "earning_sessions",
        sa.Column("rate_multiplier", sa.Integer(), nullable=False, server_default=sa.text("1")),
    )
    op.create_check_constraint(
        "ck_earning_sessions_rate_multiplier_positive",
        "earning_sessions",
        "rate_multiplier >= 1",
    )
    op.create_table(
        "ton_orders",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "user_id",
            sa.BigInteger(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("product_code", sa.Text(), nullable=False),
        sa.Column("amount_nano", sa.BigInteger(), nullable=False),
        sa.Column("receiver_address", sa.Text(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("tx_hash", sa.Text(), nullable=True),
        sa.Column("tx_lt", sa.BigInteger(), nullable=True),
        sa.Column("payer_address", sa.Text(), nullable=True),
        sa.Column("paid_amount_nano", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")
        ),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "boost_session_id",
            sa.BigInteger(),
            sa.ForeignKey("earning_sessions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.UniqueConstraint("comment", name="uq_ton_orders_comment"),
        sa.CheckConstraint("amount_nano > 0", name="ck_ton_orders_amount_nano_positive"),
        sa.CheckConstraint("status IN ('pending', 'paid')", name="ck_ton_orders_status"),
        sa.CheckConstraint(
            "(status = 'paid') = (tx_hash IS NOT NULL)",
            name="ck_ton_orders_paid_has_tx_hash",
        ),
    )
    op.create_index(
        "ix_ton_orders_user_id_created_at",
        "ton_orders",
        ["user_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "uq_ton_orders_tx_hash",
        "ton_orders",
        ["tx_hash"],
        unique=True,
        postgresql_where=sa.text("tx_hash IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_ton_orders_tx_hash", table_name="ton_orders")
    op.drop_index("ix_ton_orders_user_id_created_at", table_name="ton_orders")
    op.drop_table("ton_orders")
    op.drop_constraint(
        "ck_earning_sessions_rate_multiplier_positive", "earning_sessions", type_="check"
    )
    op.drop_column("earning_sessions", "rate_multiplier")
    op.drop_column("users", "pro_until")
