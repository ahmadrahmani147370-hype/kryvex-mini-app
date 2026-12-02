"""TON in-app purchases: products, orders, on-chain verification and grants.

Flow
----
1. ``create_order`` stores a pending order with a unique payment comment.
2. The Mini App asks the user's wallet (TON Connect) to send ``amount_nano`` to
   the receiver address with that comment as the transfer text.
3. ``verify_order`` reads the receiver's recent incoming transfers from the
   free public toncenter API (no key required) and looks for a successful,
   non-bounced internal message whose destination is the receiver, whose value
   is at least the price and whose text comment equals the order comment.
4. The first match marks the order paid (unique ``tx_hash``) and grants the
   product in the same database transaction, so a boost is granted exactly once
   even if verification is called many times or concurrently.

Nothing here needs a private key: we only *receive* TON. The receiver address
is public and comes from ``TON_RECEIVER_ADDRESS``.
"""

from __future__ import annotations

import base64
import binascii
import logging
import secrets
import struct
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.core.config import Settings
from backend.db.models import EarningSession, TonOrder, User
from backend.services.energy import is_pro_active
from backend.services.game_settings import load_game_settings

logger = logging.getLogger("kryvex.ton")

NANO = 1_000_000_000

# Reuse an unpaid order of the same product created this recently instead of
# creating a new one (stops order spam, lets a user retry the same payment).
ORDER_REUSE_WINDOW = timedelta(minutes=15)
# A payment must not be older than its order (small allowance for clock skew).
PAYMENT_CLOCK_SKEW_SECONDS = 300
# Per-order minimum gap between toncenter lookups (the free tier is ~1 req/s).
VERIFY_MIN_INTERVAL_SECONDS = 2.5
TONCENTER_PAGE = 100
TONCENTER_MAX_PAGES = 5
COMMENT_PREFIX = "kvx-"

PRO_DURATION = timedelta(days=30)
STREAK_SHIELD_MAX_MISSED_DAYS = 3


@dataclass(frozen=True, slots=True)
class Product:
    code: str
    title: str
    description: str
    price_nano: int

    @property
    def price_ton(self) -> str:
        whole, frac = divmod(self.price_nano, NANO)
        return f"{whole}.{frac:09d}".rstrip("0").rstrip(".") if frac else str(whole)


# Prices are plain constants: change them here (and redeploy).
PRODUCTS: dict[str, Product] = {
    "energy_refill": Product(
        code="energy_refill",
        title="Instant Energy Refill",
        description="Refills your tap energy to the maximum right now.",
        price_nano=100_000_000,  # 0.1 TON
    ),
    "double_earn": Product(
        code="double_earn",
        title="2x Auto-Earn Boost",
        description="Doubles your auto-earn rate for one 8-hour session.",
        price_nano=300_000_000,  # 0.3 TON
    ),
    "streak_shield": Product(
        code="streak_shield",
        title="Streak Shield",
        description=(
            "Protects your daily check-in streak if you miss up to "
            f"{STREAK_SHIELD_MAX_MISSED_DAYS} days. Used automatically, once."
        ),
        price_nano=200_000_000,  # 0.2 TON
    ),
    "pro_monthly": Product(
        code="pro_monthly",
        title="KRYVEX Pro (30 days)",
        description=(
            "Pro badge, 2x auto-earn and energy refills 2x faster for 30 days. "
            "Buying again extends it. No auto-renewal."
        ),
        price_nano=1_000_000_000,  # 1 TON
    ),
}


class TonShopError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class ToncenterError(Exception):
    """toncenter was unreachable, rate limited or returned something unusable."""


# ---------------------------------------------------------------------------
# Addresses and payloads
# ---------------------------------------------------------------------------


def _crc16_xmodem(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def parse_ton_address(value: str) -> tuple[int, bytes] | None:
    """Parse a raw (``0:hex``) or user-friendly (base64/base64url) TON address.

    Returns ``(workchain, 32-byte hash)`` or None when invalid.
    """
    text = (value or "").strip()
    if not text:
        return None
    if ":" in text:
        wc_text, _, hash_text = text.partition(":")
        try:
            workchain = int(wc_text)
            raw = bytes.fromhex(hash_text)
        except ValueError:
            return None
        if len(raw) != 32 or workchain not in (0, -1):
            return None
        return workchain, raw
    if len(text) != 48:
        return None
    try:
        decoded = base64.b64decode(text.replace("-", "+").replace("_", "/"), validate=True)
    except (binascii.Error, ValueError):
        return None
    if len(decoded) != 36:
        return None
    if _crc16_xmodem(decoded[:34]) != int.from_bytes(decoded[34:], "big"):
        return None
    workchain = struct.unpack("b", decoded[1:2])[0]
    if workchain not in (0, -1):
        return None
    return workchain, decoded[2:34]


def addresses_equal(a: str | None, b: str | None) -> bool:
    pa = parse_ton_address(a or "")
    pb = parse_ton_address(b or "")
    return pa is not None and pa == pb


def comment_payload_boc(comment: str) -> str:
    """Base64 BOC of a text-comment cell (32-bit zero opcode + UTF-8 text).

    This is the ``payload`` field of a TON Connect message. Kept here (not in
    the browser) so it is unit-tested in Python and no TON JS library is needed.
    """
    data = b"\x00\x00\x00\x00" + comment.encode("utf-8")
    if len(data) > 127:
        raise ValueError("comment too long for a single-cell payload")
    cell = bytes([0, 2 * len(data)]) + data  # d1 = 0 refs, d2 = 2 * byte length
    boc = (
        bytes.fromhex("b5ee9c72")  # BOC magic
        + bytes([0x01, 0x01, 0x01, 0x01, 0x00])  # flags/size, off_bytes, cells, roots, absent
        + bytes([len(cell)])  # total cells size
        + bytes([0x00])  # root cell index
        + cell
    )
    return base64.b64encode(boc).decode("ascii")


def decode_comment_from_body(body_b64: str | None) -> str | None:
    """Best-effort decode of a single-cell text-comment BOC (fallback only)."""
    if not body_b64:
        return None
    try:
        raw = base64.b64decode(body_b64)
    except (binascii.Error, ValueError):
        return None
    if raw[:4] != bytes.fromhex("b5ee9c72") or len(raw) < 12:
        return None
    flags = raw[4]
    has_idx = bool(flags & 0x80)
    has_crc = bool(flags & 0x40)
    size_bytes = flags & 0x07
    if size_bytes != 1 or has_idx:
        return None
    offset_bytes = raw[5]
    pos = 6 + 3 * size_bytes  # cells, roots, absent
    pos += offset_bytes  # tot_cells_size
    pos += 1  # root index (single root)
    if pos + 2 > len(raw):
        return None
    d1, d2 = raw[pos], raw[pos + 1]
    if d1 & 0x07 or d2 % 2:  # refs or a partial last byte: not a simple comment
        return None
    length = d2 // 2
    data = raw[pos + 2 : pos + 2 + length]
    if len(data) != length or length < 4 or data[:4] != b"\x00\x00\x00\x00":
        return None
    del has_crc
    try:
        return data[4:].decode("utf-8")
    except UnicodeDecodeError:
        return None


def new_comment() -> str:
    return COMMENT_PREFIX + secrets.token_hex(10)


# ---------------------------------------------------------------------------
# Shop configuration
# ---------------------------------------------------------------------------


def shop_enabled(settings: Settings) -> bool:
    receiver = settings.ton_receiver_address()
    return receiver is not None and parse_ton_address(receiver) is not None


def get_product(code: str) -> Product:
    product = PRODUCTS.get((code or "").strip())
    if product is None:
        raise TonShopError("unknown_product", "Unknown product.", 404)
    return product


# ---------------------------------------------------------------------------
# toncenter
# ---------------------------------------------------------------------------


def fetch_incoming_transactions(
    settings: Settings,
    receiver: str,
    *,
    start_utime: int,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Return recent transactions of ``receiver`` (newest first) from toncenter v3."""
    headers = {"Accept": "application/json"}
    api_key = (settings.TONCENTER_API_KEY or "").strip()
    if api_key:
        headers["X-API-Key"] = api_key
    url = f"{settings.toncenter_base_url()}/api/v3/transactions"
    own_client = client is None
    http = client or httpx.Client(timeout=httpx.Timeout(8.0, connect=4.0))
    out: list[dict[str, Any]] = []
    try:
        for page in range(TONCENTER_MAX_PAGES):
            params = {
                "account": receiver,
                "limit": TONCENTER_PAGE,
                "offset": page * TONCENTER_PAGE,
                "sort": "desc",
                "start_utime": max(0, int(start_utime)),
            }
            try:
                response = http.get(url, params=params, headers=headers)
            except httpx.HTTPError as exc:
                raise ToncenterError(f"toncenter unreachable: {type(exc).__name__}") from exc
            if response.status_code == 429:
                raise ToncenterError("toncenter rate limited the request")
            if response.status_code != 200:
                raise ToncenterError(f"toncenter returned HTTP {response.status_code}")
            try:
                payload = response.json()
                txs = payload["transactions"]
            except (ValueError, KeyError, TypeError) as exc:
                raise ToncenterError("toncenter returned an unexpected response") from exc
            if not isinstance(txs, list):
                raise ToncenterError("toncenter returned an unexpected response")
            out.extend(t for t in txs if isinstance(t, dict))
            if len(txs) < TONCENTER_PAGE:
                break
    finally:
        if own_client:
            http.close()
    return out


@dataclass(frozen=True, slots=True)
class MatchedPayment:
    tx_hash: str
    lt: int | None
    value_nano: int
    source: str | None
    utime: int


def _tx_comment(in_msg: dict[str, Any]) -> str | None:
    content = in_msg.get("message_content")
    if not isinstance(content, dict):
        return None
    decoded = content.get("decoded")
    if isinstance(decoded, dict):
        comment = decoded.get("comment")
        if isinstance(comment, str) and decoded.get("type", "text_comment") == "text_comment":
            return comment
    return decode_comment_from_body(content.get("body") if isinstance(content.get("body"), str) else None)


def find_payment(
    transactions: list[dict[str, Any]],
    *,
    receiver: str,
    min_amount_nano: int,
    comment: str,
    not_before_utime: int,
) -> MatchedPayment | None:
    """Pure matcher: receiver + amount + comment, successful and not bounced."""
    for tx in transactions:
        in_msg = tx.get("in_msg")
        if not isinstance(in_msg, dict):
            continue
        if not in_msg.get("source"):  # external-in messages carry no TON
            continue
        if in_msg.get("bounced") or tx.get("emulated"):
            continue
        description = tx.get("description")
        if not isinstance(description, dict) or description.get("aborted") is not False:
            continue
        compute = description.get("compute_ph")
        if isinstance(compute, dict) and compute.get("success") is False:
            continue
        if not addresses_equal(in_msg.get("destination"), receiver):
            continue
        try:
            value = int(in_msg.get("value"))
            utime = int(tx.get("now"))
        except (TypeError, ValueError):
            continue
        if value < min_amount_nano or utime < not_before_utime:
            continue
        if _tx_comment(in_msg) != comment:
            continue
        tx_hash = tx.get("hash")
        if not isinstance(tx_hash, str) or not tx_hash:
            continue
        try:
            lt = int(tx.get("lt"))
        except (TypeError, ValueError):
            lt = None
        return MatchedPayment(
            tx_hash=tx_hash, lt=lt, value_nano=value, source=in_msg.get("source"), utime=utime
        )
    return None


# ---------------------------------------------------------------------------
# Orders
# ---------------------------------------------------------------------------


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def create_order(db: Session, settings: Settings, user: User, product_code: str) -> TonOrder:
    if not shop_enabled(settings):
        raise TonShopError("shop_disabled", "The TON shop is coming soon.", 503)
    product = get_product(product_code)
    receiver = settings.ton_receiver_address() or ""
    # Serialise order creation per user so the reuse check below cannot race.
    db.execute(select(User.id).where(User.id == user.id).with_for_update())
    now = utcnow()
    existing = db.execute(
        select(TonOrder)
        .where(
            TonOrder.user_id == user.id,
            TonOrder.product_code == product.code,
            TonOrder.status == "pending",
            TonOrder.receiver_address == receiver,
            TonOrder.amount_nano == product.price_nano,
            TonOrder.created_at >= now - ORDER_REUSE_WINDOW,
        )
        .order_by(TonOrder.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    order = TonOrder(
        user_id=user.id,
        product_code=product.code,
        amount_nano=product.price_nano,
        receiver_address=receiver,
        comment=new_comment(),
        status="pending",
    )
    db.add(order)
    db.flush()
    db.refresh(order)
    return order


def _active_session(db: Session, user_id: int) -> EarningSession | None:
    return db.execute(
        select(EarningSession)
        .where(EarningSession.user_id == user_id, EarningSession.status == "active")
        .with_for_update()
    ).scalar_one_or_none()


def _grant(db: Session, order: TonOrder, now: datetime) -> None:
    """Apply the purchased product. Runs inside the order's transaction."""
    code = order.product_code
    if code == "energy_refill":
        user = _lock_user(db, order.user_id)
        max_energy = load_game_settings(db).max_energy
        user.current_energy = max_energy
        user.max_energy = max_energy
        user.last_energy_update = now  # full energy: no regeneration is banked
        order.consumed_at = now
    elif code == "double_earn":
        # Applied to the running session now, otherwise to the next one started.
        session_row = _active_session(db, order.user_id)
        if session_row is not None:
            apply_double_earn_to_session(db, order, session_row, now=now)
    elif code == "streak_shield":
        pass  # stays queued until a check-in needs it (consume_streak_shield)
    elif code == "pro_monthly":
        user = _lock_user(db, order.user_id)
        current = user.pro_until
        base = _aware(current) if current is not None and _aware(current) > now else now
        user.pro_until = base + PRO_DURATION  # renewal extends from the current expiry
        order.consumed_at = now
        # Pro doubles auto-earn: apply to the running session too (never stacks).
        session_row = _active_session(db, order.user_id)
        if session_row is not None and int(session_row.rate_multiplier) < 2:
            session_row.hourly_rate = int(session_row.hourly_rate) * 2
            session_row.rate_multiplier = 2
    else:  # pragma: no cover - guarded by get_product at order creation
        raise TonShopError("unknown_product", "Unknown product.", 500)


def _lock_user(db: Session, user_id: int) -> User:
    return db.execute(
        select(User).where(User.id == user_id).with_for_update().execution_options(populate_existing=True)
    ).scalar_one()


def apply_double_earn_to_session(
    db: Session, order: TonOrder, session_row: EarningSession, *, now: datetime
) -> bool:
    """Double ``session_row``'s hourly rate once. The order is consumed.

    Boosts never stack: if the session is already doubled (earlier boost or
    KRYVEX Pro) the order stays queued for a later session.
    """
    if int(session_row.rate_multiplier) >= 2:
        return False
    session_row.hourly_rate = int(session_row.hourly_rate) * 2
    session_row.rate_multiplier = 2
    order.boost_session_id = session_row.id
    order.consumed_at = now
    db.flush()
    return True


def apply_session_boosts(db: Session, user: User, session_row: EarningSession) -> bool:
    """Called when a new earning session starts. Returns True if the rate was doubled.

    Active KRYVEX Pro doubles the session (queued 2x boosts are kept for later);
    otherwise one queued paid 2x boost is used.
    """
    now = utcnow()
    if is_pro_active(user, now):
        session_row.hourly_rate = int(session_row.hourly_rate) * 2
        session_row.rate_multiplier = 2
        db.flush()
        return True
    order = db.execute(
        select(TonOrder)
        .where(
            TonOrder.user_id == user.id,
            TonOrder.product_code == "double_earn",
            TonOrder.status == "paid",
            TonOrder.consumed_at.is_(None),
        )
        .order_by(TonOrder.paid_at.asc(), TonOrder.id.asc())
        .limit(1)
        .with_for_update()
    ).scalar_one_or_none()
    if order is None:
        return False
    return apply_double_earn_to_session(db, order, session_row, now=now)


def count_ready(db: Session, user_id: int, product_code: str) -> int:
    """Paid, not yet used purchases of ``product_code``."""
    return len(
        db.execute(
            select(TonOrder.id).where(
                TonOrder.user_id == user_id,
                TonOrder.product_code == product_code,
                TonOrder.status == "paid",
                TonOrder.consumed_at.is_(None),
            )
        ).all()
    )


def consume_streak_shield(db: Session, user_id: int) -> bool:
    """Use one queued streak shield (oldest first). False if none is available."""
    order = db.execute(
        select(TonOrder)
        .where(
            TonOrder.user_id == user_id,
            TonOrder.product_code == "streak_shield",
            TonOrder.status == "paid",
            TonOrder.consumed_at.is_(None),
        )
        .order_by(TonOrder.paid_at.asc(), TonOrder.id.asc())
        .limit(1)
        .with_for_update(skip_locked=True)
    ).scalar_one_or_none()
    if order is None:
        return False
    order.consumed_at = utcnow()
    db.flush()
    return True


def mark_paid(db: Session, order: TonOrder, payment: MatchedPayment) -> bool:
    """Mark ``order`` paid and grant it. Returns False if it was already paid.

    The caller must hold a row lock on the order (``SELECT ... FOR UPDATE``).
    """
    if order.status == "paid":
        return False
    now = utcnow()
    try:
        with db.begin_nested():
            order.status = "paid"
            order.tx_hash = payment.tx_hash
            order.tx_lt = payment.lt
            order.payer_address = payment.source
            order.paid_amount_nano = payment.value_nano
            order.paid_at = now
            db.flush()  # unique tx_hash: a transaction can fund only one order
            _grant(db, order, now)
            db.flush()
    except IntegrityError as exc:
        db.refresh(order)
        logger.warning("ton order %s: payment already used by another order", order.id)
        raise TonShopError(
            "payment_already_used", "This payment was already used for another order.", 409
        ) from exc
    return True


_last_check: dict[int, float] = {}


def reset_verify_throttle() -> None:
    _last_check.clear()


def verify_order(
    db: Session,
    settings: Settings,
    user: User,
    order_id: int,
    *,
    fetcher=None,
) -> tuple[TonOrder, bool, str | None]:
    """Check the chain for ``order_id``.

    Returns ``(order, granted_now, note)``; ``note`` is "throttled" or
    "chain_unavailable" when no lookup could be made (the order stays pending).
    """
    order = db.execute(
        select(TonOrder)
        .where(TonOrder.id == order_id, TonOrder.user_id == user.id)
        .with_for_update()
    ).scalar_one_or_none()
    if order is None:
        raise TonShopError("order_not_found", "Order not found.", 404)
    if order.status == "paid":
        return order, False, None
    if not shop_enabled(settings):
        raise TonShopError("shop_disabled", "The TON shop is coming soon.", 503)

    now_mono = time.monotonic()
    last = _last_check.get(order.id)
    if last is not None and now_mono - last < VERIFY_MIN_INTERVAL_SECONDS:
        return order, False, "throttled"
    _last_check[order.id] = now_mono
    if len(_last_check) > 5000:
        for key in sorted(_last_check, key=_last_check.get)[:2500]:
            _last_check.pop(key, None)

    not_before = int(_aware(order.created_at).timestamp()) - PAYMENT_CLOCK_SKEW_SECONDS
    try:
        # The order's own receiver is used, so a later env change cannot orphan a payment.
        txs = (fetcher or fetch_incoming_transactions)(settings, order.receiver_address, start_utime=not_before)
    except ToncenterError as exc:
        logger.warning("ton verify order %s: %s", order.id, exc)
        return order, False, "chain_unavailable"

    payment = find_payment(
        txs,
        receiver=order.receiver_address,
        min_amount_nano=order.amount_nano,
        comment=order.comment,
        not_before_utime=not_before,
    )
    if payment is None:
        return order, False, None
    granted = mark_paid(db, order, payment)
    return order, granted, None
