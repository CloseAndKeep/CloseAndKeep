"""Charging a gift. The only code that takes money.

A card is charged when our team presses "Charge card" on a gift, right before
placing its order with the bakery, and at no other time. Placing an order,
receiving an address and adding a card never charge. One gift is one charge.

A gift moves like this:

    ready ── Charge card ──> queued (paid, OK to order)
                        └──> needs_card (declined, don't order)
    needs_card ── seller gives another card ──> ready (the team charges again)
               └─ seller approves the charge with their bank ──> queued

While we wait for Stripe's answer, ``payment_status`` is ``charging`` and the gift
can't be ordered or canceled.

We store the id of the latest charge, ``stripe_payment_intent_id``. Everything else
about it, like the card, the date and why it failed, is read from Stripe's API.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

import stripe
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .cards import Card, card_label, delete_card_if_unneeded, find_card
from .config import settings
from .db import SessionLocal
from .fulfillment import dispatch_queued_fulfillment, dispatch_queued_fulfillment_batch
from .models import GiftOrderModel, ProspectModel, UserModel
from .money import format_money
from .order_email import send_orderer_receipt
from .stripe_payments import _field, _gift_label, ensure_stripe_configured

logger = logging.getLogger(__name__)

# Placed, and not sent yet.
_WAITING = ("no_address", "ready", "needs_card")

DECLINED = "declined"
APPROVAL = "approval"  # The bank wants the seller to approve the charge.
REMOVED = "removed"  # The card was removed before we could charge it.

_APPROVAL_CODES = {"authentication_required", "payment_intent_authentication_failure"}


def _move(gift: GiftOrderModel, db: Session, *conditions, **values) -> bool:
    """Update a gift only if it is still in the expected state. True if it was."""
    moved = db.execute(
        update(GiftOrderModel)
        .where(GiftOrderModel.id == gift.id, *conditions)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    db.refresh(gift)
    return moved.rowcount > 0


def _owner(gift: GiftOrderModel, db: Session) -> UserModel:
    return db.get(UserModel, gift.owner_user_id)


# --- Telling the team ------------------------------------------------------


def tell_team_orders_placed(order_ids: Sequence[int]) -> None:
    """Email the team about the orders one seller just placed. Several share one email."""
    with SessionLocal() as db:
        orders = db.scalars(select(GiftOrderModel).where(GiftOrderModel.id.in_(order_ids))).all()
        dispatch_queued_fulfillment_batch(
            [(order, db.get(ProspectModel, order.prospect_id)) for order in orders],
            owner=_owner(orders[0], db),
            db=db,
        )


def tell_team_address_arrived(gift: GiftOrderModel, db: Session) -> None:
    """Email the team again now that a placed order has its address."""
    if gift.status in {"ready", "queued"}:
        dispatch_queued_fulfillment(
            gift,
            prospect=db.get(ProspectModel, gift.prospect_id),
            owner=_owner(gift, db),
            db=db,
        )


# --- Charge card -----------------------------------------------------------


def charge_gift(gift: GiftOrderModel, db: Session) -> None:
    """Charge one gift's locked price. Called only by the team's Charge card button.

    https://docs.stripe.com/payments/save-and-reuse#charge-saved-payment-method
    """
    ensure_stripe_configured()
    if gift.payment_status == "paid":
        return
    if gift.payment_status == "charging":
        _find_lost_answer(gift, db)
        return
    if gift.status != "ready":
        raise HTTPException(status_code=409, detail="This gift isn't ready to be charged.")
    # An earlier charge that failed must not go through as well as this one.
    _close_last_payment(gift, db)
    if gift.payment_status == "paid":
        return

    # Say we're charging before we call Stripe. The card can't change until we're done.
    claimed = _move(
        gift,
        db,
        GiftOrderModel.status == "ready",
        GiftOrderModel.payment_status == "pending",
        GiftOrderModel.stripe_payment_method_id == gift.stripe_payment_method_id,
        payment_status="charging",
    )
    if not claimed:
        raise HTTPException(status_code=409, detail="This gift just changed. Check it again.")
    try:
        card = find_card(_owner(gift, db), gift.stripe_payment_method_id)
    except HTTPException as exc:
        _release(gift, db)
        raise _nothing_charged() from exc
    if card is None:
        _needs_card(gift, db)
        return
    _create_payment(gift, db)


def _charge_key(gift: GiftOrderModel) -> str:
    """Names one attempt to charge a gift.

    Stripe charges a key once, however often we send it. The key changes only when the
    seller changes the card, or after Stripe told us the last attempt failed.
    https://docs.stripe.com/api/idempotent_requests
    """
    last_attempt = gift.stripe_payment_intent_id or "first"
    return f"gift-{gift.id}-{gift.stripe_payment_method_id}-{last_attempt}"


def _create_payment(gift: GiftOrderModel, db: Session) -> None:
    key = _charge_key(gift)
    try:
        payment = stripe.PaymentIntent.create(
            amount=gift.price_cents,
            currency="usd",
            customer=_owner(gift, db).stripe_customer_id,
            payment_method=gift.stripe_payment_method_id,
            payment_method_types=["card"],
            off_session=True,
            confirm=True,
            description=f"{_gift_label(gift.gift_id)} for {gift.recipient_name}",
            # The seller's statement shows our short name, then this.
            # https://docs.stripe.com/get-started/account/statement-descriptors
            statement_descriptor_suffix=f"ORDER {gift.id}",
            metadata={"gift_order_id": str(gift.id), "charge_key": key},
            idempotency_key=key,
        )
    except stripe.error.CardError as exc:
        # https://docs.stripe.com/declines
        _apply_answer(gift, exc.error.payment_intent, db)
        return
    except (
        stripe.error.InvalidRequestError,
        stripe.error.AuthenticationError,
        stripe.error.PermissionError,
    ) as exc:
        # Stripe turned the request down, so there is no charge.
        logger.exception("Stripe refused to charge order_id=%s", gift.id)
        _release(gift, db)
        raise _nothing_charged() from exc
    except stripe.error.StripeError:
        # We don't know whether it went through, so the gift stays "charging" until we do.
        # "Too many requests" lands here too, because it can be the answer to a retry of a
        # request that did go through.
        logger.exception("Lost Stripe's answer for order_id=%s", gift.id)
        return
    _apply_answer(gift, payment, db)


def _find_lost_answer(gift: GiftOrderModel, db: Session) -> None:
    """Finish a charge whose answer we never got. Can't charge twice.

    If Stripe has the charge, use its answer. If not, send the same request again: it has
    the same key, so Stripe still charges it once.
    """
    key = _charge_key(gift)
    try:
        payments = stripe.PaymentIntent.list(
            customer=_owner(gift, db).stripe_customer_id,
            created={"gte": int(_aware(gift.placed_at).timestamp())},
            limit=100,
        )
        for payment in payments.auto_paging_iter():
            if _field(_field(payment, "metadata") or {}, "charge_key") == key:
                _apply_answer(gift, payment, db)
                return
    except stripe.error.StripeError:
        logger.exception("Could not look up the charge for order_id=%s", gift.id)
        return
    _create_payment(gift, db)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _nothing_charged() -> HTTPException:
    return HTTPException(
        status_code=502, detail="Stripe couldn't take the charge. Nothing was charged. Try again."
    )


def _release(gift: GiftOrderModel, db: Session, **values) -> None:
    """Back to ready: we know nothing was charged."""
    _move(
        gift,
        db,
        GiftOrderModel.payment_status == "charging",
        payment_status="pending",
        **values,
    )


def _apply_answer(gift: GiftOrderModel, payment: object, db: Session) -> None:
    """Record what Stripe says about a payment for this gift."""
    status = _field(payment, "status")
    payment_id = str(_field(payment, "id"))
    if status == "succeeded":
        mark_paid(gift, payment, db)
    elif status == "canceled" and not _field(payment, "last_payment_error"):
        _release(gift, db, stripe_payment_intent_id=payment_id)
    elif status in {"requires_action", "requires_payment_method", "canceled"}:
        _needs_card(gift, db, stripe_payment_intent_id=payment_id)
    # Anything else is still under way, so the gift stays "charging".


def _why_it_failed(payment: object) -> str:
    status = _field(payment, "status")
    code = _field(_field(payment, "last_payment_error") or {}, "code")
    if status == "requires_action" or (status != "canceled" and code in _APPROVAL_CODES):
        return APPROVAL
    return DECLINED


# --- What Stripe knows about a gift's payment ------------------------------


@dataclass(frozen=True)
class PaymentDetails:
    """Empty where there's nothing to say, or Stripe can't be reached."""

    # The card that was charged or, until then, the one that will be.
    card_label: str | None = None
    paid_at: datetime | None = None
    # declined | approval | removed, while the seller has to fix their card.
    problem: str | None = None
    refunded: bool = False


def payment_details(gift: GiftOrderModel, db: Session) -> PaymentDetails:
    """What to show on a gift's own page. Never fails, so the page always opens."""
    try:
        ensure_stripe_configured()
        if gift.payment_status == "paid":
            return _charge_details(gift)
        if gift.status == "needs_card":
            return PaymentDetails(problem=_card_problem(gift))
        if gift.status in _WAITING:
            card = find_card(_owner(gift, db), gift.stripe_payment_method_id)
            return PaymentDetails(card_label=card.label if card else None)
    except (stripe.error.StripeError, HTTPException):
        logger.exception("Could not read the payment of order_id=%s", gift.id)
    return PaymentDetails()


def _charge_details(gift: GiftOrderModel) -> PaymentDetails:
    if not gift.stripe_payment_intent_id:
        return PaymentDetails()
    payment = stripe.PaymentIntent.retrieve(
        gift.stripe_payment_intent_id, expand=["latest_charge"]
    )
    charge = _field(payment, "latest_charge")
    if not charge:
        return PaymentDetails()
    card = _field(_field(charge, "payment_method_details") or {}, "card")
    return PaymentDetails(
        card_label=card_label(card) if card else None,
        paid_at=datetime.fromtimestamp(_field(charge, "created"), UTC),
        refunded=bool(_field(charge, "refunded")),
    )


def _card_problem(gift: GiftOrderModel) -> str:
    if not gift.stripe_payment_intent_id:
        return REMOVED
    payment = stripe.PaymentIntent.retrieve(gift.stripe_payment_intent_id)
    failed = _field(_field(payment, "last_payment_error") or {}, "payment_method")
    tried = _field(failed, "id") if failed else _field(payment, "payment_method")
    # An older attempt, with another card. The current card was never tried.
    if tried and tried != gift.stripe_payment_method_id:
        return REMOVED
    return _why_it_failed(payment)


# --- Paid ------------------------------------------------------------------


def mark_paid(gift: GiftOrderModel, payment: object, db: Session) -> None:
    """Record a payment once, however many times or ways we hear about it."""
    payment_id = str(_field(payment, "id"))
    paid = {"payment_status": "paid", "stripe_payment_intent_id": payment_id}
    if _move(
        gift,
        db,
        GiftOrderModel.payment_status != "paid",
        GiftOrderModel.status.in_(["ready", "needs_card"]),
        status="queued",
        **paid,
    ):
        _send_receipt(gift, db)
        delete_card_if_unneeded(_owner(gift, db), gift.stripe_payment_method_id, db)
        return
    if gift.payment_status == "paid" and gift.stripe_payment_intent_id == payment_id:
        return
    # Money arrived for a gift that shouldn't have it. A person refunds it in Stripe.
    logger.error("Refund needed: unexpected payment %s for order_id=%s", payment_id, gift.id)
    _move(gift, db, GiftOrderModel.payment_status != "paid", **paid)


def payment_succeeded_at_stripe(payment: object, db: Session) -> None:
    """Stripe's own message that a charge went through. It can be late or repeated."""
    metadata = _field(payment, "metadata") or {}
    gift_id = str(_field(metadata, "gift_order_id") or "")
    if not _field(metadata, "charge_key") or not gift_id.isdigit():
        return  # Not a charge made here.
    gift = db.get(GiftOrderModel, int(gift_id))
    # Order numbers repeat between test databases that share a Stripe account.
    if gift is None or _owner(gift, db).stripe_customer_id != _field(payment, "customer"):
        return
    mark_paid(gift, payment, db)


def _send_receipt(gift: GiftOrderModel, db: Session) -> None:
    owner = _owner(gift, db)
    send_orderer_receipt(
        order_id=gift.id,
        orderer_email=owner.email,
        gift_label=_gift_label(gift.gift_id),
        recipient_name=gift.recipient_name,
        shipping_address=gift.shipping_address,
        order_url=f"{settings.web_base_url.rstrip('/')}/orders/{gift.id}",
    )


# --- The seller has to fix their card --------------------------------------


def _needs_card(gift: GiftOrderModel, db: Session, **values) -> None:
    """Stop the gift until the seller fixes their card."""
    _move(
        gift,
        db,
        GiftOrderModel.status == "ready",
        GiftOrderModel.payment_status == "charging",
        status="needs_card",
        payment_status="pending",
        **values,
    )


def orders_needing_card(orders: Sequence[GiftOrderModel], db: Session) -> list[GiftOrderModel]:
    """The unpaid orders on the same card as the ones that failed, so one fix covers all."""
    failed = [order for order in orders if order.status == "needs_card"]
    if not failed:
        return []
    return list(
        db.scalars(
            select(GiftOrderModel)
            .where(
                GiftOrderModel.owner_user_id == failed[0].owner_user_id,
                GiftOrderModel.stripe_payment_method_id.in_(
                    {order.stripe_payment_method_id for order in failed}
                ),
                GiftOrderModel.status.in_(_WAITING),
                GiftOrderModel.payment_status.in_(["pending", "charging"]),
            )
            .order_by(GiftOrderModel.id)
        )
    )


def change_card(
    orders: Sequence[GiftOrderModel], *, card: Card, expected_total_cents: int, db: Session
) -> list[int]:
    """Use another card for every order the old one was for. Charges nothing.

    Returns the orders that failed and are ready again.
    """
    waiting = orders_needing_card(orders, db)
    if any(order.payment_status == "charging" for order in waiting):
        raise HTTPException(
            status_code=409, detail="We're charging your card right now. Try again in a minute."
        )
    total = sum(order.price_cents for order in waiting)
    if waiting and total != expected_total_cents:
        raise HTTPException(
            status_code=409,
            detail=f"The total is now {format_money(total)}. Please check it again.",
        )
    for order in waiting:
        _close_failed_payment(order, db)

    ready: list[int] = []
    old_cards: set[str] = set()
    for order in [order for order in waiting if order.payment_status != "paid"]:
        changed = db.execute(
            update(GiftOrderModel)
            .where(
                GiftOrderModel.id == order.id,
                GiftOrderModel.status == order.status,
                GiftOrderModel.payment_status == "pending",
                GiftOrderModel.stripe_payment_method_id == order.stripe_payment_method_id,
            )
            .values(
                stripe_payment_method_id=card.id,
                status="ready" if order.status == "needs_card" else order.status,
            )
            .execution_options(synchronize_session=False)
        )
        if changed.rowcount == 0:
            # The team pressed Charge card, or someone changed the order, a moment ago.
            db.rollback()
            raise HTTPException(
                status_code=409, detail="This order just changed. Please check it again."
            )
        old_cards.add(order.stripe_payment_method_id)
        if order.status == "needs_card":
            ready.append(order.id)
    db.commit()
    db.expire_all()
    for old_card in old_cards:
        delete_card_if_unneeded(_owner(waiting[0], db), old_card, db)
    return ready


def _close_failed_payment(gift: GiftOrderModel, db: Session) -> None:
    """Make sure a charge that failed can't go through later, unless it just did."""
    if gift.status == "needs_card":
        _close_last_payment(gift, db)


def _close_last_payment(gift: GiftOrderModel, db: Session) -> None:
    if gift.payment_status != "pending" or not gift.stripe_payment_intent_id:
        return
    ensure_stripe_configured()
    try:
        try:
            stripe.PaymentIntent.cancel(gift.stripe_payment_intent_id)
        except stripe.error.InvalidRequestError:
            payment = stripe.PaymentIntent.retrieve(gift.stripe_payment_intent_id)
            if _field(payment, "status") == "succeeded":
                mark_paid(gift, payment, db)
    except stripe.error.StripeError as exc:
        raise HTTPException(
            status_code=502, detail="We couldn't reach Stripe. Please try again."
        ) from exc


def _failed_payment(gift: GiftOrderModel) -> object | None:
    if gift.status != "needs_card" or not gift.stripe_payment_intent_id:
        return None
    ensure_stripe_configured()
    try:
        return stripe.PaymentIntent.retrieve(gift.stripe_payment_intent_id)
    except stripe.error.StripeError as exc:
        raise HTTPException(
            status_code=502, detail="We couldn't reach Stripe. Please try again."
        ) from exc


def approval_details(gift: GiftOrderModel) -> dict[str, str]:
    """What the seller's browser needs to approve a charge we already started.

    https://docs.stripe.com/payments/save-and-reuse#handle-errors
    """
    payment = _failed_payment(gift)
    if payment is None or _why_it_failed(payment) != APPROVAL:
        raise HTTPException(status_code=409, detail="This gift isn't waiting for your approval.")
    return {
        "client_secret": str(_field(payment, "client_secret")),
        "payment_method_id": gift.stripe_payment_method_id,
        "publishable_key": settings.stripe_publishable_key,
    }


def check_approval(gift: GiftOrderModel, db: Session) -> None:
    """After the seller's bank step, see whether the charge went through."""
    payment = _failed_payment(gift)
    if payment is not None and _field(payment, "status") == "succeeded":
        mark_paid(gift, payment, db)


def cancel_unpaid_gift(gift: GiftOrderModel, db: Session) -> None:
    """Cancel a gift, making sure it can't be charged afterwards."""
    _close_last_payment(gift, db)
    canceled = _move(
        gift,
        db,
        GiftOrderModel.payment_status.not_in(["charging", "paid"]),
        status="canceled",
        address_request_token=None,
        address_request_expires_at=None,
        redeem_code=None,
    )
    if not canceled:
        raise HTTPException(
            status_code=409,
            detail=(
                "This gift was just paid. Check it again."
                if gift.payment_status == "paid"
                else "This card is being charged. Try again in a minute."
            ),
        )
    delete_card_if_unneeded(_owner(gift, db), gift.stripe_payment_method_id, db)
