"""TON in-app purchases: shop config, orders and payment verification."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.api.deps import get_current_user, get_db
from backend.core.config import get_settings
from backend.db.models import TonOrder, User
from backend.services import ton_shop
from backend.services.ton_shop import TonShopError

router = APIRouter(prefix="/ton", tags=["ton"])

# TON Connect network ids sent to the wallet with every transaction request.
CHAIN_IDS = {"mainnet": "-239", "testnet": "-3"}
# How long the wallet may take to confirm the transfer request.
WALLET_REQUEST_TTL = timedelta(minutes=10)


class CreateOrderRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    product_code: str = Field(..., min_length=1, max_length=40)


def _error(exc: TonShopError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message},
    )


def _product_view(product: ton_shop.Product) -> dict[str, Any]:
    return {
        "code": product.code,
        "title": product.title,
        "description": product.description,
        "price_ton": product.price_ton,
        "price_nano": product.price_nano,
    }


def _order_view(order: TonOrder, *, with_payment: bool = False) -> dict[str, Any]:
    product = ton_shop.PRODUCTS.get(order.product_code)
    view: dict[str, Any] = {
        "order_id": order.id,
        "product_code": order.product_code,
        "product_title": product.title if product else order.product_code,
        "amount_nano": order.amount_nano,
        "status": order.status,
        "created_at": order.created_at,
        "paid_at": order.paid_at,
        "consumed": order.consumed_at is not None,
        "boost_active": order.boost_session_id is not None,
    }
    if with_payment:
        settings = get_settings()
        valid_until = ton_shop.utcnow() + WALLET_REQUEST_TTL
        view.update(
            {
                "receiver_address": order.receiver_address,
                "comment": order.comment,
                "payload": ton_shop.comment_payload_boc(order.comment),
                "valid_until": int(valid_until.timestamp()),
                "network": CHAIN_IDS[settings.ton_network()],
            }
        )
    return view


def _inventory(db: Session, user: User) -> dict[str, Any]:
    """What the user owns right now (shown in the shop)."""
    now = ton_shop.utcnow()
    active = ton_shop.is_pro_active(user, now)
    return {
        "double_earn_queued": ton_shop.count_ready(db, user.id, "double_earn"),
        "streak_shield_queued": ton_shop.count_ready(db, user.id, "streak_shield"),
        "is_pro": active,
        "pro_until": user.pro_until if active else None,
    }


@router.get("/config")
def ton_config() -> dict[str, Any]:
    """Public shop configuration. ``enabled`` is false until the owner sets a receiver."""
    settings = get_settings()
    enabled = ton_shop.shop_enabled(settings)
    username = settings.telegram_bot_username()
    short_name = (settings.TELEGRAM_MINI_APP_SHORT_NAME or "").strip()
    return_url = None
    if username:
        return_url = f"https://t.me/{username}/{short_name}" if short_name else f"https://t.me/{username}"
    return {
        "enabled": enabled,
        "network": settings.ton_network(),
        "manifest_path": "/tonconnect-manifest.json",
        "twa_return_url": return_url,
        "products": [_product_view(p) for p in ton_shop.PRODUCTS.values()],
    }


@router.get("/orders")
def list_orders(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    rows = (
        db.execute(
            select(TonOrder)
            .where(TonOrder.user_id == current_user.id)
            .order_by(TonOrder.created_at.desc(), TonOrder.id.desc())
            .limit(20)
        )
        .scalars()
        .all()
    )
    return {
        "items": [_order_view(o) for o in rows],
        **_inventory(db, current_user),
    }


@router.post("/orders")
def create_order(
    body: CreateOrderRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    try:
        order = ton_shop.create_order(db, get_settings(), current_user, body.product_code)
    except TonShopError as exc:
        raise _error(exc) from exc
    return _order_view(order, with_payment=True)


@router.post("/orders/{order_id}/verify")
def verify_order(
    order_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    try:
        order, granted, note = ton_shop.verify_order(db, get_settings(), current_user, order_id)
    except TonShopError as exc:
        raise _error(exc) from exc
    view = _order_view(order)
    view["granted"] = granted
    view["note"] = note
    view.update(_inventory(db, current_user))
    return view
