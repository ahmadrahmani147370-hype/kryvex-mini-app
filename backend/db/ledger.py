"""Atomic points ledger helpers.

credit_user_points locks the user's balances row with SELECT ... FOR UPDATE,
writes an immutable transactions row, and keeps current_points / total_earned
in sync. Duplicate idempotency keys never double-credit.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.db.models import Balance, Transaction


class LedgerError(Exception):
    """Base error for ledger operations."""


class InvalidAmountError(LedgerError):
    """Raised when the requested amount is 0 (the ledger forbids zero-amount rows)."""


class InsufficientPointsError(LedgerError):
    """Raised when a debit would take current_points below zero."""


def ensure_user_balance(session: Session, user_id: int) -> Balance:
    """Return the user's balance row, creating a zeroed row if needed."""
    balance = session.get(Balance, user_id)
    if balance is not None:
        return balance

    try:
        with session.begin_nested():
            balance = Balance(
                user_id=user_id,
                current_points=0,
                total_earned=0,
                total_taps=0,
            )
            session.add(balance)
            session.flush()
            return balance
    except IntegrityError:
        balance = session.get(Balance, user_id)
        if balance is None:
            raise
        return balance


def credit_user_points(
    session: Session,
    *,
    user_id: int,
    amount: int,
    tx_type: str,
    description: str,
    idempotency_key: str,
    metadata: dict[str, Any] | None = None,
) -> tuple[Transaction, bool]:
    """Credit (or debit) points atomically.

    Returns ``(transaction, created)``. If a row with ``idempotency_key``
    already exists, that existing transaction is returned and ``created`` is
    False — balances are left unchanged.
    """
    if amount == 0:
        raise InvalidAmountError("Ledger amount must not be 0")

    existing = session.execute(
        select(Transaction).where(Transaction.idempotency_key == idempotency_key)
    ).scalar_one_or_none()
    if existing is not None:
        return existing, False

    try:
        with session.begin_nested():
            balance = session.execute(
                select(Balance).where(Balance.user_id == user_id).with_for_update()
            ).scalar_one_or_none()
            if balance is None:
                session.add(
                    Balance(
                        user_id=user_id,
                        current_points=0,
                        total_earned=0,
                        total_taps=0,
                    )
                )
                session.flush()
                balance = session.execute(
                    select(Balance)
                    .where(Balance.user_id == user_id)
                    .with_for_update()
                ).scalar_one()

            new_points = balance.current_points + amount
            if new_points < 0:
                raise InsufficientPointsError(
                    f"Insufficient points: current={balance.current_points}, amount={amount}"
                )

            balance.current_points = new_points
            if amount > 0:
                balance.total_earned = balance.total_earned + amount
            balance.updated_at = datetime.now(timezone.utc)

            transaction = Transaction(
                user_id=user_id,
                tx_type=tx_type,
                amount=amount,
                balance_after=new_points,
                status="completed",
                description=description,
                idempotency_key=idempotency_key,
                metadata_json=metadata or {},
            )
            session.add(transaction)
            session.flush()
            return transaction, True
    except IntegrityError:
        existing = session.execute(
            select(Transaction).where(Transaction.idempotency_key == idempotency_key)
        ).scalar_one_or_none()
        if existing is not None:
            return existing, False
        raise
