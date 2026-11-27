"""Immutable points ledger read API. No endpoint here can mutate balances."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.api.deps import get_current_user, get_db
from backend.api.schemas import TransactionItem, TransactionListResponse
from backend.db.models import Transaction, User

router = APIRouter(prefix="/transactions", tags=["transactions"])


@router.get("", response_model=TransactionListResponse)
def list_transactions(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    tx_type: str | None = Query(default=None, min_length=1, max_length=64),
) -> TransactionListResponse:
    filters = [Transaction.user_id == current_user.id]
    if tx_type is not None:
        filters.append(Transaction.tx_type == tx_type)

    total = db.execute(
        select(func.count()).select_from(Transaction).where(*filters)
    ).scalar_one()
    rows = (
        db.execute(
            select(Transaction)
            .where(*filters)
            .order_by(Transaction.created_at.desc(), Transaction.id.desc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return TransactionListResponse(
        items=[
            TransactionItem(
                id=row.id,
                tx_type=row.tx_type,
                amount=row.amount,
                balance_after=row.balance_after,
                status=row.status,
                description=row.description,
                created_at=row.created_at,
            )
            for row in rows
        ],
        total=int(total),
        limit=limit,
        offset=offset,
    )
