"""Charging a gift. The only code that takes money.

A card is charged when our team presses "Charge card" on a gift, right before
placing its order with the bakery, and at no other time. Placing an order,
receiving an address and adding a card never charge. One gift is one charge.

A gift moves like this:

    ready ── Charge card ──> queued (paid, OK to order)
                        └──> needs_card (declined, don't order)
    needs_card ── seller gives another card ──> ready (the team charges again)
               ├─ seller approves the charge with their bank ──> queued
               └─ 7 days pass ──> canceled

While we wait for Stripe's answer, ``payment_status`` is ``charging`` and the gift
can't be charged again, ordered or canceled.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import stripe
from fastapi import HTTPException
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from .cards import card_changed_brand, card_label, record_agreement, remove_card, save_card
from .config import settings
from .db import SessionLocal
from .fulfillment import notify_team_gift_is_ready
from .models import GiftOrderModel, OrderPlacementModel, PaymentCardModel, UserModel
from .order_email import (
    send_card_problem,
    send_ops_payment_alert,
    send_order_to_place,
    send_orderer_receipt,
)
from .placements import change_card_agreement, check_agreement, order_gifts, order_review_url
from .stripe_payments import _field, _gift_label, ensure_stripe_configured

logger = logging.getLogger(__name__)

# How long a seller has to fix their card before the gift is canceled.
CARD_PROBLEM_TTL = timedelta(days=7)
# The page we link to fixes every gift in the order, so one email covers a day's declines.
_ONE_EMAIL_COVERS = timedelta(days=1)
# No request to Stripe is still running after this, so a charge Stripe has never
# heard of didn't happen.
_ANSWER_LOST_AFTER = timedelta(minutes=10)

DECLINED = "declined"
APPROVAL = "approval"  # The bank wants the seller to approve the charge.
REMOVED = "removed"  # The card was removed before we could charge it.


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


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


# --- Ready to fulfill ------------------------------------------------------


def announce_ready(gift: GiftOrderModel, db: Session) -> None:
    """Tell the team, once, that a gift can be sent. Charges nothing."""
    if gift.status == "draft":
        # An order from before saved cards got its address. The seller has to place it.
        owner = db.get(UserModel, gift.owner_user_id)
        if owner.role != "guest":
            send_order_to_place(
                order_id=gift.id,
                seller_email=owner.email,
                gift_label=_gift_label(gift.gift_id),
                recipient_name=gift.recipient_name,
                review_url=order_review_url(gift.placement),
            )
        return
    if gift.status not in {"ready", "queued"}:
        return
    if gift.status == "ready" and _usable_card(gift) is None:
        _needs_card(gift, REMOVED, db)
        return
    claimed = _move(
        gift, db, GiftOrderModel.ready_notified_at.is_(None), ready_notified_at=_now()
    )
    if claimed:
        notify_team_gift_is_ready(gift, db)


def announce_ready_gifts(placement_id: int) -> None:
    """Tell the team about every gift in an order that can be sent now."""
    with SessionLocal() as db:
        for gift in db.scalars(
            select(GiftOrderModel).where(
                GiftOrderModel.placement_id == placement_id, GiftOrderModel.status == "ready"
            )
        ).all():
            announce_ready(gift, db)


def recheck_ready_gifts(db: Session) -> int:
    """Catch ready gifts the team never heard about, or whose card is gone since."""
    gifts = db.scalars(
        select(GiftOrderModel)
        .join(OrderPlacementModel, GiftOrderModel.placement_id == OrderPlacementModel.id)
        .join(PaymentCardModel, OrderPlacementModel.card_id == PaymentCardModel.id)
        .where(
            GiftOrderModel.status == "ready",
            GiftOrderModel.payment_status == "pending",
            or_(
                GiftOrderModel.ready_notified_at.is_(None),
                PaymentCardModel.removed_at.is_not(None),
            ),
        )
    ).all()
    for gift in gifts:
        announce_ready(gift, db)
    return len(gifts)


# --- Charge card -----------------------------------------------------------


def charge_gift(gift: GiftOrderModel, db: Session) -> None:
    """Charge one gift's locked price. Called only by the team's Charge card button.

    https://docs.stripe.com/payments/save-and-reuse#charge-saved-payment-method
    """
    ensure_stripe_configured()
    if gift.payment_status == "charging":
        settle_charge(gift, db)
        return
    if gift.payment_status == "paid":
        return
    if gift.status != "ready":
        raise HTTPException(status_code=409, detail="This gift isn't ready to be charged.")

    card = _usable_card(gift)
    if card is None:
        _needs_card(gift, REMOVED, db)
        return
    if _hold_card_choice(gift.placement_id, db) != card.id:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="The seller just changed their card. Please try again."
        )
    # Say we're charging before we ask Stripe, so nobody else can start a second charge.
    claimed = _move(
        gift,
        db,
        GiftOrderModel.status == "ready",
        GiftOrderModel.payment_status == "pending",
        payment_status="charging",
        charge_key=uuid4().hex,
        charging_since=_now(),
        charged_card=card_label(card),
    )
    if not claimed:
        return
    if not _card_still_works(card, gift, db):
        _needs_card(gift, REMOVED, db)
        return
    _create_payment(gift, card, db)


def _hold_card_choice(placement_id: int, db: Session) -> int | None:
    """The order's card, which can't change until we commit.

    Without this, someone could charge a gift while the seller switches its card.
    """
    return db.scalar(
        select(OrderPlacementModel.card_id)
        .where(OrderPlacementModel.id == placement_id)
        .with_for_update()
    )


def _usable_card(gift: GiftOrderModel) -> PaymentCardModel | None:
    card = gift.placement.card if gift.placement else None
    if card is None or card.removed_at or not card.payment_method_id:
        return None
    return card


def _card_still_works(card: PaymentCardModel, gift: GiftOrderModel, db: Session) -> bool:
    """Check the card with Stripe right before charging, and forget it if it's gone."""
    try:
        method = stripe.PaymentMethod.retrieve(card.payment_method_id)
    except stripe.error.InvalidRequestError:
        method = None
    except stripe.error.StripeError as exc:
        _release(gift, db)
        raise _nothing_charged() from exc
    if method and _field(method, "customer") and not card_changed_brand(card, method):
        return True
    remove_card(card, db)
    return False


def _create_payment(gift: GiftOrderModel, card: PaymentCardModel, db: Session) -> None:
    owner = db.get(UserModel, gift.owner_user_id)
    try:
        payment = stripe.PaymentIntent.create(
            amount=gift.price_cents,
            currency=gift.currency,
            customer=owner.stripe_customer_id,
            payment_method=card.payment_method_id,
            payment_method_types=["card"],
            off_session=True,
            confirm=True,
            description=f"{_gift_label(gift.gift_id)} for {gift.recipient_name}",
            # The seller's statement shows our short name, then this.
            # https://docs.stripe.com/get-started/account/statement-descriptors
            statement_descriptor_suffix=f"ORDER {gift.id}",
            metadata={
                "gift_order_id": str(gift.id),
                "charge_key": gift.charge_key,
                "promo_code": gift.placement.promo_code or "",
            },
            idempotency_key=gift.charge_key,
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
        # We don't know whether it went through. The gift stays "charging" until we do, and
        # the team is emailed again then. "Too many requests" lands here too, because it can
        # be the answer to a retry of a request that did go through.
        logger.exception("Lost Stripe's answer for order_id=%s", gift.id)
        _move(gift, db, GiftOrderModel.payment_status == "charging", ready_notified_at=None)
        return
    _apply_answer(gift, payment, db)


def _nothing_charged() -> HTTPException:
    return HTTPException(
        status_code=502, detail="Stripe couldn't take the charge. Nothing was charged. Try again."
    )


def _release(gift: GiftOrderModel, db: Session) -> None:
    """Back to ready: we know nothing was charged."""
    _move(
        gift,
        db,
        GiftOrderModel.payment_status == "charging",
        GiftOrderModel.charge_key == gift.charge_key,
        payment_status="pending",
        charging_since=None,
    )


def _apply_answer(gift: GiftOrderModel, payment: object, db: Session) -> None:
    """Record what Stripe says about a payment for this gift."""
    status = _field(payment, "status")
    error = _field(payment, "last_payment_error")
    if status == "succeeded":
        mark_paid(gift, payment, db)
    elif status == "processing":
        return
    elif status == "canceled" and not error:
        _release(gift, db)
    elif status != "canceled" and (
        status == "requires_action" or _field(error, "code") == "authentication_required"
    ):
        _needs_card(gift, APPROVAL, db, payment_id=str(_field(payment, "id")))
    elif status in {"requires_payment_method", "canceled"}:
        _needs_card(gift, DECLINED, db)
    # Anything else is still under way, so the gift stays "charging".


def _cancel_payment(payment_id: str) -> object | None:
    """Close a payment so it can't go through later. Returns it if it already did."""
    try:
        stripe.PaymentIntent.cancel(payment_id)
    except stripe.error.InvalidRequestError:
        payment = stripe.PaymentIntent.retrieve(payment_id)
        if _field(payment, "status") == "succeeded":
            return payment
    return None


# --- When Stripe's answer got lost -----------------------------------------


def settle_charge(gift: GiftOrderModel, db: Session) -> None:
    """Find out what happened to a charge. Only looks; never starts one."""
    ensure_stripe_configured()
    owner = db.get(UserModel, gift.owner_user_id)
    since = _aware(gift.charging_since)
    try:
        payments = stripe.PaymentIntent.list(
            customer=owner.stripe_customer_id,
            created={"gte": int((since - timedelta(minutes=5)).timestamp())},
            limit=100,
        )
        payment = next(
            (
                item
                for item in payments.auto_paging_iter()
                if _field(_field(item, "metadata") or {}, "charge_key") == gift.charge_key
            ),
            None,
        )
    except stripe.error.StripeError:
        logger.exception("Could not look up the charge for order_id=%s", gift.id)
        return
    if payment is not None:
        _apply_answer(gift, payment, db)
    elif since <= _now() - _ANSWER_LOST_AFTER:
        _release(gift, db)


def settle_stuck_charges(db: Session) -> int:
    stuck = db.scalars(
        select(GiftOrderModel).where(
            GiftOrderModel.payment_status == "charging",
            GiftOrderModel.charging_since <= _now() - timedelta(minutes=2),
        )
    ).all()
    for gift in stuck:
        settle_charge(gift, db)
    return len(stuck)


# --- Paid ------------------------------------------------------------------


def mark_paid(gift: GiftOrderModel, payment: object, db: Session) -> None:
    """Record a payment once, however many times or ways we hear about it."""
    payment_id = str(_field(payment, "id"))
    paid = {
        "payment_status": "paid",
        "paid_at": _now(),
        "stripe_payment_intent_id": payment_id,
        "charging_since": None,
    }
    if _move(
        gift,
        db,
        GiftOrderModel.payment_status != "paid",
        GiftOrderModel.status.in_(["ready", "needs_card"]),
        status="queued",
        card_problem=None,
        card_problem_at=None,
        **paid,
    ):
        _send_receipt(gift, db)
        # Emails the team only if they stopped waiting for this charge: the seller had to
        # approve it, or Stripe's answer got lost.
        announce_ready(gift, db)
        return
    if gift.payment_status == "paid" and gift.stripe_payment_intent_id == payment_id:
        return
    # Money arrived for a gift that shouldn't have it. A person refunds it.
    logger.error("Unexpected payment %s for order_id=%s", payment_id, gift.id)
    alerted = send_ops_payment_alert(
        subject=f"Refund needed: order #{gift.id}",
        details={
            "Payment": payment_id,
            "Why": (
                "The gift was already canceled."
                if gift.status == "canceled"
                else "The gift was already paid."
            ),
            "What to do": "Refund this payment in Stripe.",
        },
        context=f"unexpected-payment order_id={gift.id}",
    )
    if not alerted:
        # Not recorded, so Stripe tells us again later and we try the email again.
        raise HTTPException(status_code=503, detail="Couldn't tell the team about a payment.")
    _move(gift, db, GiftOrderModel.payment_status != "paid", **paid)


def payment_succeeded_at_stripe(payment: object, db: Session) -> None:
    """Stripe's own message that a charge went through. It can be late or repeated."""
    metadata = _field(payment, "metadata") or {}
    gift_id = str(_field(metadata, "gift_order_id") or "")
    if not _field(metadata, "charge_key") or not gift_id.isdigit():
        return  # Not a charge made here.
    gift = db.get(GiftOrderModel, int(gift_id))
    owner = db.get(UserModel, gift.owner_user_id) if gift else None
    # Order numbers repeat between test databases that share a Stripe account.
    if owner is None or owner.stripe_customer_id != _field(payment, "customer"):
        return
    mark_paid(gift, payment, db)


def _send_receipt(gift: GiftOrderModel, db: Session) -> None:
    owner = db.get(UserModel, gift.owner_user_id)
    if owner.role == "guest":
        return
    send_orderer_receipt(
        order_id=gift.id,
        orderer_email=owner.email,
        gift_label=_gift_label(gift.gift_id),
        recipient_name=gift.recipient_name,
        shipping_address=gift.shipping_address,
        amount_cents=gift.price_cents,
        currency=gift.currency,
        card_name=gift.charged_card,
        order_url=f"{settings.web_base_url.rstrip('/')}/orders/{gift.id}",
    )


# --- The seller has to fix their card --------------------------------------


def _needs_card(
    gift: GiftOrderModel, problem: str, db: Session, *, payment_id: str | None = None
) -> None:
    """Stop the gift and ask the seller, once, to fix their card."""
    moved = _move(
        gift,
        db,
        GiftOrderModel.status == "ready",
        GiftOrderModel.payment_status.in_(["pending", "charging"]),
        status="needs_card",
        payment_status="pending",
        charging_since=None,
        stripe_payment_intent_id=payment_id,
        card_problem=problem,
        card_problem_at=_now(),
        card_problem_emailed_at=None,
        ready_notified_at=None,
    )
    if not moved:
        return
    _email_card_problem(gift, db)


def _email_card_problem(gift: GiftOrderModel, db: Session) -> None:
    owner = db.get(UserModel, gift.owner_user_id)
    if owner.role == "guest":
        return
    claimed = _move(
        gift,
        db,
        GiftOrderModel.status == "needs_card",
        GiftOrderModel.card_problem_emailed_at.is_(None),
        card_problem_emailed_at=_now(),
    )
    if not claimed:
        return
    already_told = db.scalar(
        select(GiftOrderModel.id)
        .where(
            GiftOrderModel.placement_id == gift.placement_id,
            GiftOrderModel.status == "needs_card",
            GiftOrderModel.card_problem_emailed_at < gift.card_problem_emailed_at,
            GiftOrderModel.card_problem_emailed_at > _now() - _ONE_EMAIL_COVERS,
        )
        .limit(1)
    )
    if already_told:
        return
    sent = send_card_problem(
        order_id=gift.id,
        seller_email=owner.email,
        problem=gift.card_problem,
        gift_label=_gift_label(gift.gift_id),
        recipient_name=gift.recipient_name,
        amount_cents=gift.price_cents,
        currency=gift.currency,
        fix_url=order_review_url(gift.placement),
    )
    if not sent:
        _move(gift, db, card_problem_emailed_at=None)


def retry_card_problem_emails(db: Session) -> int:
    """Email sellers we couldn't reach when their card stopped working."""
    gifts = db.scalars(
        select(GiftOrderModel).where(
            GiftOrderModel.status == "needs_card",
            GiftOrderModel.card_problem_emailed_at.is_(None),
        )
    ).all()
    for gift in gifts:
        _email_card_problem(gift, db)
    return len(gifts)


def unfinished_gifts(placement: OrderPlacementModel, db: Session) -> list[GiftOrderModel]:
    """Placed gifts that aren't paid yet, so they still need the order's card."""
    return [
        gift
        for gift in order_gifts(placement, db)
        if gift.payment_status in {"pending", "charging"}
        and gift.status in {"no_address", "ready", "needs_card"}
    ]


def _gifts_to_move(placement: OrderPlacementModel, db: Session) -> list[GiftOrderModel]:
    gifts = unfinished_gifts(placement, db)
    if any(gift.payment_status == "charging" for gift in gifts):
        raise HTTPException(
            status_code=409, detail="We're charging your card right now. Try again in a minute."
        )
    return gifts


def change_card(
    placement: OrderPlacementModel,
    *,
    card: PaymentCardModel,
    card_name: str,
    agreement: str,
    save_for_future: bool,
    source: str,
    db: Session,
) -> None:
    """Use another card for every gift in the order that isn't paid yet. Charges nothing."""
    for gift in _gifts_to_move(placement, db):
        _stop_waiting_for_approval(gift, db)
    # Look again: closing those took a moment, and the team may have pressed Charge card.
    _hold_card_choice(placement.id, db)
    db.expire_all()
    gifts = _gifts_to_move(placement, db)
    if not gifts:
        return
    check_agreement(agreement, change_card_agreement(gifts, card_name))

    placement.card_id = card.id
    db.add(placement)
    record_agreement(
        db,
        kind="change_card",
        source=source,
        text=agreement,
        card=card,
        amount_cents=sum(gift.price_cents for gift in gifts),
        currency=gifts[0].currency,
        placement=placement,
    )
    if save_for_future:
        save_card(card, source=source, db=db)
    db.commit()
    for gift in gifts:
        _move(
            gift,
            db,
            GiftOrderModel.status == "needs_card",
            status="ready",
            stripe_payment_intent_id=None,
            card_problem=None,
            card_problem_at=None,
        )


def waits_for_approval(gift: GiftOrderModel) -> bool:
    return gift.status == "needs_card" and gift.card_problem == APPROVAL


def _stop_waiting_for_approval(gift: GiftOrderModel, db: Session) -> None:
    """Close a charge the seller hasn't approved, unless they just did."""
    if not waits_for_approval(gift):
        return
    ensure_stripe_configured()
    try:
        payment = _cancel_payment(gift.stripe_payment_intent_id)
    except stripe.error.StripeError as exc:
        raise HTTPException(
            status_code=502, detail="We couldn't reach Stripe. Please try again."
        ) from exc
    if payment is not None:
        mark_paid(gift, payment, db)


def approval_details(gift: GiftOrderModel) -> dict[str, str]:
    """What the seller's browser needs to approve a charge we already started.

    https://docs.stripe.com/payments/save-and-reuse#handle-errors
    """
    card = _usable_card(gift)
    if not waits_for_approval(gift) or card is None:
        raise HTTPException(status_code=409, detail="This gift isn't waiting for your approval.")
    ensure_stripe_configured()
    try:
        payment = stripe.PaymentIntent.retrieve(gift.stripe_payment_intent_id)
    except stripe.error.StripeError as exc:
        raise HTTPException(
            status_code=502, detail="We couldn't reach Stripe. Please try again."
        ) from exc
    return {
        "client_secret": str(_field(payment, "client_secret")),
        "payment_method_id": card.payment_method_id,
        "publishable_key": settings.stripe_publishable_key,
    }


def check_approval(gift: GiftOrderModel, db: Session) -> None:
    """After the seller's bank step, see whether the charge went through."""
    if not waits_for_approval(gift):
        return
    ensure_stripe_configured()
    try:
        payment = stripe.PaymentIntent.retrieve(gift.stripe_payment_intent_id)
    except stripe.error.StripeError:
        logger.exception("Could not check the approval for order_id=%s", gift.id)
        return
    if _field(payment, "status") == "succeeded":
        mark_paid(gift, payment, db)


def cancel_unpaid_gift(gift: GiftOrderModel, db: Session, *conditions) -> None:
    """Cancel a gift, making sure it can't be charged afterwards."""
    _stop_waiting_for_approval(gift, db)
    canceled = _move(
        gift,
        db,
        GiftOrderModel.payment_status.not_in(["charging", "paid"]),
        *conditions,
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


def cancel_gifts_with_no_new_card(db: Session) -> int:
    """Cancel gifts whose card problem wasn't fixed in time."""
    late = db.scalars(
        select(GiftOrderModel).where(
            GiftOrderModel.status == "needs_card",
            GiftOrderModel.card_problem_at <= _now() - CARD_PROBLEM_TTL,
        )
    ).all()
    canceled = 0
    for gift in late:
        try:
            # The seller may fix the card while we work through the list.
            cancel_unpaid_gift(gift, db, GiftOrderModel.status == "needs_card")
            canceled += 1
        except HTTPException:
            logger.warning("order_id=%s was just fixed or paid, so it isn't canceled", gift.id)
    return canceled
