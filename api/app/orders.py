"""Orders: drafts until the seller presses Place order, then waiting to be sent.

An order is one gift to one person. The website, CSV import, API, Claude and CRM all
create drafts. A review link lists the numbers of the orders to place, so a CSV file's
orders are placed together. Placing locks the price and the card, and charges nothing.
The card is charged later, order by order, when our team is about to send the gift.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .address_requests import mint_address_request_token, mint_redeem_code
from .cards import Card
from .config import settings
from .db import SessionLocal
from .models import GiftOrderModel, PromoCodeModel, UserModel
from .money import format_money
from .promo_codes import discounted
from .stripe_payments import gift_price, send_address_request_for_order

logger = logging.getLogger(__name__)

# An identical order this soon after the first is a double click or a retry.
SAME_ORDER_WINDOW = timedelta(minutes=2)


# --- The review link -------------------------------------------------------


def review_url(orders: Sequence[GiftOrderModel]) -> str:
    """The page where the seller places these orders. Only they can open it."""
    numbers = ",".join(str(order.id) for order in orders)
    return f"{settings.web_base_url.rstrip('/')}/review/{numbers}"


def next_step_url(order: GiftOrderModel) -> str | None:
    """Where the seller goes next for this order, if it needs them."""
    return review_url([order]) if order.status in {"draft", "needs_card"} else None


def orders_to_review(numbers: str, user: UserModel, db: Session) -> list[GiftOrderModel]:
    """The orders in a review link. A 404 unless every one belongs to this user."""
    ids = {int(n) for n in numbers.split(",") if n.isdecimal() and len(n) < 10}
    orders = list(
        db.scalars(
            select(GiftOrderModel)
            .where(GiftOrderModel.id.in_(ids), GiftOrderModel.owner_user_id == user.id)
            .order_by(GiftOrderModel.id)
        )
    )
    if not orders or len(orders) != len(numbers.split(",")):
        raise HTTPException(status_code=404, detail="We couldn't find this order.")
    return orders


# --- Placing ---------------------------------------------------------------


def needs_address(order: GiftOrderModel) -> bool:
    return not (order.shipping_address or "").strip()


def place_orders(
    orders: Sequence[GiftOrderModel],
    *,
    card: Card,
    expected_total_cents: int,
    db: Session,
    promo: PromoCodeModel | None = None,
) -> list[int]:
    """Place every draft in the list, or none. Charges nothing.

    Returns the orders this call placed, so the caller can email people about them.
    Sending the same request twice places them once: the second call returns nothing.
    """
    drafts = [order for order in orders if order.status == "draft"]
    if not drafts:
        if any(order.placed_at for order in orders):
            return []
        raise HTTPException(status_code=409, detail="This order was canceled.")
    prices = [discounted(gift_price(order.gift_id), promo) for order in drafts]
    total = sum(prices)
    if total != expected_total_cents:
        raise HTTPException(
            status_code=409,
            detail=f"The total is now {format_money(total)}. Please check it again.",
        )

    now = datetime.now(UTC)
    for order, price in zip(drafts, prices, strict=True):
        values: dict = {
            "status": "ready",
            "placed_at": now,
            "price_cents": price,
            "stripe_payment_method_id": card.id,
            "promo_code_id": promo.id if promo else None,
        }
        if needs_address(order):
            token, expires_at = mint_address_request_token()
            values.update(
                status="no_address",
                address_request_token=token,
                address_request_expires_at=expires_at,
                redeem_code=mint_redeem_code(db),
            )
        placed = db.execute(
            update(GiftOrderModel)
            .where(GiftOrderModel.id == order.id, GiftOrderModel.status == "draft")
            .values(**values)
        )
        if placed.rowcount == 0:
            # Someone placed or canceled it a moment ago.
            db.rollback()
            if all(order.placed_at for order in orders):
                return []
            raise HTTPException(
                status_code=409, detail="This order just changed. Please check it again."
            )
    db.commit()
    return [order.id for order in drafts]


def find_same_order(order: GiftOrderModel, db: Session) -> GiftOrderModel | None:
    """The identical order this seller placed a moment ago, if the form was sent twice.

    Locks the seller's row until the caller commits, so two copies of a form sent at
    the same moment take turns and the second one finds the first.
    """
    db.execute(
        select(UserModel.id).where(UserModel.id == order.owner_user_id).with_for_update()
    )
    return db.scalar(
        select(GiftOrderModel)
        .where(
            GiftOrderModel.owner_user_id == order.owner_user_id,
            GiftOrderModel.prospect_id == order.prospect_id,
            GiftOrderModel.gift_id == order.gift_id,
            GiftOrderModel.recipient_name == order.recipient_name,
            GiftOrderModel.recipient_email == order.recipient_email,
            GiftOrderModel.shipping_address == order.shipping_address,
            GiftOrderModel.note == order.note,
            GiftOrderModel.status != "canceled",
            GiftOrderModel.placed_at > datetime.now(UTC) - SAME_ORDER_WINDOW,
        )
        .order_by(GiftOrderModel.id)
        .limit(1)
    )


def send_address_requests(order_ids: Sequence[int]) -> None:
    """Email everyone in newly placed orders whose address we still need."""
    with SessionLocal() as db:
        orders = db.scalars(
            select(GiftOrderModel).where(
                GiftOrderModel.id.in_(order_ids), GiftOrderModel.status == "no_address"
            )
        ).all()
        for order in orders:
            try:
                send_address_request_for_order(order, db)
            except Exception:
                db.rollback()
                logger.exception("Address email failed for order_id=%s", order.id)


# --- After placing ---------------------------------------------------------


def receive_address(order: GiftOrderModel, db: Session) -> None:
    """Move an order on once we know where to send it. Charges nothing. The caller commits."""
    if order.payment_status == "paid":
        order.status = "queued"
    elif order.placed_at:
        order.status = "ready"
    else:
        # An order from before saved cards: the seller still has to place it.
        order.status = "draft"
    db.add(order)
