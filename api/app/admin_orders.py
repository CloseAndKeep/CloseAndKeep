"""What our team can do to an order from the admin pages.

Setting a status only changes the label on the order. It never charges, refunds, emails
anyone or talks to Stripe. Those are actions, each with its own button and endpoint, and
an action may change the status: charging (``charges.py``), canceling, and telling the
seller a gift shipped or arrived.
"""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import Select, func, or_, select, update
from sqlalchemy.orm import Session

from .charges import cancel_unpaid_gift
from .config import settings
from .models import GiftOrderModel, ProspectModel, UserModel
from .order_email import send_seller_order_delivered, send_seller_order_shipped
from .orders import needs_address
from .stripe_payments import _gift_label

SENT = ("ordered", "shipped", "delivered")


# --- Finding orders --------------------------------------------------------


def find_orders(status: str | None, search: str | None) -> Select:
    """Orders with their seller and prospect, newest first.

    ``status`` is one status, several separated by commas, or "all".
    """
    query = (
        select(GiftOrderModel, UserModel, ProspectModel)
        .join(UserModel, UserModel.id == GiftOrderModel.owner_user_id)
        .join(ProspectModel, ProspectModel.id == GiftOrderModel.prospect_id)
        .order_by(GiftOrderModel.requested_at.desc(), GiftOrderModel.id.desc())
    )
    if status and status != "all":
        query = query.where(GiftOrderModel.status.in_(status.split(",")))
    text = (search or "").strip()
    if text:
        matches = [
            column.icontains(text, autoescape=True)
            for column in (
                GiftOrderModel.recipient_name,
                GiftOrderModel.recipient_email,
                GiftOrderModel.shipping_address,
                GiftOrderModel.shipping_company,
                GiftOrderModel.tracking_number,
                UserModel.name,
                UserModel.email,
                UserModel.company,
                ProspectModel.name,
                ProspectModel.email,
            )
        ]
        number = text.removeprefix("#")
        if number.isdecimal() and len(number) < 10:
            matches.append(GiftOrderModel.id == int(number))
        query = query.where(or_(*matches))
    return query


def count_by_status(db: Session) -> dict[str, int]:
    rows = db.execute(
        select(GiftOrderModel.status, func.count()).group_by(GiftOrderModel.status)
    )
    return {status: count for status, count in rows}


def cancel_reason(order: GiftOrderModel) -> str | None:
    """declined | link_expired, when it wasn't our team that canceled the order."""
    if order.status != "canceled" or order.payment_status != "canceled":
        return None
    if order.address_declined_at:
        return "declined"
    return "link_expired" if needs_address(order) else None


# --- Setting a status ------------------------------------------------------


def _not_sent_status(order: GiftOrderModel) -> str:
    """The status of this order while it still has to be sent."""
    if order.payment_status != "paid" and not order.placed_at:
        return "draft"
    if needs_address(order):
        return "no_address"
    return "queued" if order.payment_status == "paid" else "ready"


def status_options(order: GiftOrderModel) -> list[str]:
    """The statuses an admin can set: not sent yet, then each step after that.

    Canceling isn't one of them. It's an action, because it also stops any payment.
    """
    if order.payment_status == "charging":
        return [order.status]
    is_waiting = order.status not in (*SENT, "canceled")
    return [order.status if is_waiting else _not_sent_status(order), *SENT]


def set_status(order: GiftOrderModel, status: str, db: Session) -> None:
    """Change what the order says, and nothing else."""
    if status == order.status:
        return
    if order.payment_status == "charging":
        raise HTTPException(
            status_code=409, detail="This card is being charged. Try again in a minute."
        )
    if status == "canceled":
        raise HTTPException(status_code=400, detail="Use Cancel order to cancel an order.")
    if status not in status_options(order):
        raise HTTPException(status_code=400, detail="This order can't have that status.")
    changed = db.execute(
        update(GiftOrderModel)
        .where(
            GiftOrderModel.id == order.id,
            GiftOrderModel.status == order.status,
            GiftOrderModel.payment_status == order.payment_status,
        )
        .values(
            status=status,
            # An order that was canceled before it was charged can be charged again.
            payment_status="paid" if order.payment_status == "paid" else "pending",
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()
    db.refresh(order)
    if changed.rowcount == 0:
        raise HTTPException(status_code=409, detail="This order just changed. Check it again.")


# --- Actions ---------------------------------------------------------------


def cancel_order(order: GiftOrderModel, db: Session) -> None:
    """Cancel an order and its address link. Doesn't refund: a person does that in Stripe."""
    if order.status == "canceled":
        return
    if order.payment_status != "paid":
        cancel_unpaid_gift(order, db)
        return
    order.status = "canceled"
    order.address_request_token = None
    order.address_request_expires_at = None
    order.redeem_code = None
    db.commit()
    db.refresh(order)


def tell_seller(order: GiftOrderModel, news: str, db: Session) -> None:
    """Mark a gift shipped or delivered and email its seller."""
    if order.status not in SENT:
        raise HTTPException(status_code=409, detail="This gift hasn't been ordered yet.")
    set_status(order, news, db)
    send = send_seller_order_shipped if news == "shipped" else send_seller_order_delivered
    sent = send(
        order_id=order.id,
        seller_email=db.get(UserModel, order.owner_user_id).email,
        recipient_name=order.recipient_name,
        gift_label=_gift_label(order.gift_id),
        tracking_number=order.tracking_number,
        order_url=f"{settings.web_base_url.rstrip('/')}/orders/{order.id}",
    )
    if not sent:
        raise HTTPException(
            status_code=502,
            detail=f"The order is marked {news}, but the email to the seller didn't go out.",
        )
