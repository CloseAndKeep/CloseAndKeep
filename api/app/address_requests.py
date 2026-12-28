"""Expired recipient address links: expiry, in-app queue and one-click resend.

No schema change: an expired link leaves the order ``canceled`` + ``canceled``,
token cleared, shipping still empty, with the recipient email that the original
``/ship`` link went to.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from secrets import randbelow, token_urlsafe

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .cards import delete_card_if_unneeded
from .config import settings
from .models import GiftOrderModel, UserModel
from .order_email import send_seller_address_hold_expired
from .stripe_payments import _gift_label, send_address_request_for_order

logger = logging.getLogger(__name__)


def expire_address_request(order: GiftOrderModel, db: Session) -> None:
    """Clear the public links. An order still waiting is canceled and its seller emailed, once."""
    was_waiting = order.status == "no_address"
    order.address_request_token = None
    order.address_request_expires_at = None
    order.redeem_code = None
    if was_waiting:
        order.status = "canceled"
        order.payment_status = "canceled"
    db.add(order)
    db.commit()
    # Email first, so a problem at Stripe can't stop it.
    if was_waiting:
        _tell_seller_link_expired(order, db)
    if order.status == "canceled":
        owner = db.get(UserModel, order.owner_user_id)
        delete_card_if_unneeded(owner, order.stripe_payment_method_id, db)


def _tell_seller_link_expired(order: GiftOrderModel, db: Session) -> None:
    """A failed email is logged and doesn't undo the cancel."""
    owner = db.get(UserModel, order.owner_user_id)
    try:
        send_seller_address_hold_expired(
            order_id=order.id,
            seller_email=owner.email,
            recipient_name=order.recipient_name,
            gift_label=_gift_label(order.gift_id),
            order_url=f"{settings.web_base_url.rstrip('/')}/orders/{order.id}",
        )
    except Exception:
        logger.exception("Link-expired email failed for order_id=%s", order.id)


def is_expired_address_request(order: GiftOrderModel) -> bool:
    """True when the ``/ship`` link expired or was canceled before an address arrived."""
    return (
        order.status == "canceled"
        and order.payment_status == "canceled"
        and order.address_request_token is None
        and bool((order.recipient_email or "").strip())
        and not (order.shipping_address or "").strip()
    )


def list_expired_address_requests(user_id: int, db: Session) -> list[GiftOrderModel]:
    """Owner-scoped expired address links, newest request first."""
    return list(
        db.scalars(
            select(GiftOrderModel)
            .where(
                GiftOrderModel.owner_user_id == user_id,
                GiftOrderModel.status == "canceled",
                GiftOrderModel.payment_status == "canceled",
                GiftOrderModel.address_request_token.is_(None),
                GiftOrderModel.recipient_email.is_not(None),
                GiftOrderModel.recipient_email != "",
                or_(
                    GiftOrderModel.shipping_address.is_(None),
                    GiftOrderModel.shipping_address == "",
                ),
            )
            .order_by(GiftOrderModel.requested_at.desc())
        ).all()
    )


def mint_address_request_token() -> tuple[str, datetime]:
    expires = datetime.now(UTC) + timedelta(days=settings.address_request_ttl_days)
    return token_urlsafe(32), expires


def mint_redeem_code(db: Session) -> str:
    """Allocate a short human redeem code like CK-48291."""
    for _ in range(40):
        code = f"CK-{randbelow(100_000):05d}"
        exists = db.scalar(
            select(GiftOrderModel.id).where(GiftOrderModel.redeem_code == code).limit(1)
        )
        if exists is None:
            return code
    raise HTTPException(status_code=500, detail="Unable to allocate a redeem code.")


def resend_address_request(order_id: int, user: UserModel, db: Session) -> GiftOrderModel:
    """Email the recipient a new address link for an order whose link expired."""
    order = db.get(GiftOrderModel, order_id)
    if not order or order.owner_user_id != user.id:
        raise HTTPException(status_code=404, detail="Gift order not found.")
    if not is_expired_address_request(order):
        raise HTTPException(
            status_code=400,
            detail="This order does not have an expired address link to resend.",
        )

    token, expires_at = mint_address_request_token()
    order.address_request_token = token
    order.redeem_code = mint_redeem_code(db)
    order.address_request_expires_at = expires_at
    order.address_request_sent_at = None
    order.address_request_followup_sent_at = None
    order.address_requested = True
    order.status = "no_address"
    order.payment_status = "pending"
    db.add(order)
    db.commit()
    db.refresh(order)

    return send_address_request_for_order(order, db)
