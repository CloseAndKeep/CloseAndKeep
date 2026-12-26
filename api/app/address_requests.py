"""Expired recipient address links: expiry, in-app queue and one-click resend.

No schema change: an expired link leaves the order ``canceled`` + ``canceled``,
token cleared, shipping still empty, with the recipient email that the original
``/ship`` link went to.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from secrets import randbelow, token_urlsafe

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .config import settings
from .models import GiftOrderModel, OrderPlacementModel, UserModel
from .stripe_payments import send_address_request_for_order


def expire_address_request(order: GiftOrderModel, db: Session) -> None:
    """Clear the public links and cancel the order if it was still waiting on an address."""
    order.address_request_token = None
    order.address_request_expires_at = None
    order.redeem_code = None
    if order.status == "no_address":
        order.status = "canceled"
        order.payment_status = "canceled"
    db.add(order)
    db.commit()


def is_expired_address_request(order: GiftOrderModel) -> bool:
    """True when the ``/ship`` link expired or was canceled before an address arrived."""
    return (
        order.status == "canceled"
        and order.payment_status == "canceled"
        and order.address_request_token is None
        and bool((order.recipient_email or "").strip())
        and not (order.shipping_address or "").strip()
        and not _never_placed(order)
    )


def _never_placed(order: GiftOrderModel) -> bool:
    """A draft that ran out: the recipient was never emailed, so there is no link to resend."""
    return order.placement is not None and order.placement.placed_at is None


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
                ~GiftOrderModel.placement.has(OrderPlacementModel.placed_at.is_(None)),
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
    if user.role == "guest":
        raise HTTPException(
            status_code=403,
            detail="Guest accounts cannot request a shipping address from the recipient.",
        )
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
