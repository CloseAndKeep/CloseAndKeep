"""Cards sellers give us: entered in our own form, charged later at fulfillment.

Nothing in this module charges a card. Stripe holds the card; we keep its ids,
brand and last 4 digits.

One rule decides how long we keep a card: a card that isn't saved for future
gifts, and isn't needed by a gift we still have to send, is deleted.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

import stripe
from fastapi import HTTPException
from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.orm import Session

from .config import settings
from .models import (
    GiftOrderModel,
    OrderPlacementModel,
    PaymentAgreementModel,
    PaymentCardModel,
    UserModel,
)
from .stripe_payments import _ensure_stripe_customer, _field, ensure_stripe_configured

logger = logging.getLogger(__name__)

SAVE_CARD_AGREEMENT = (
    "Save this card for future gifts I order here or through Claude. It's charged only for "
    "orders I confirm, when each gift is sent. I can remove it in Profile. You'll email me if "
    "these terms change."
)

# A card form that keeps failing is closed, so it can't be used to test stolen cards.
MAX_FAILED_ATTEMPTS = 5
# How long someone has to finish an order after entering a card.
UNUSED_CARD_AGE = timedelta(days=1)

_BRAND_NAMES = {
    "amex": "American Express",
    "diners": "Diners Club",
    "eftpos_au": "Eftpos",
    "jcb": "JCB",
    "unionpay": "UnionPay",
}
_WALLET_NAMES = {"apple_pay": "Apple Pay", "google_pay": "Google Pay"}


def _now() -> datetime:
    return datetime.now(UTC)


def card_label(card: PaymentCardModel) -> str:
    """How we name a card to its owner. Link doesn't always share the last 4 digits."""
    if not card.last4 or card.last4 == "0000":
        return "Link" if card.wallet == "link" else "your card"
    brand = _BRAND_NAMES.get(card.brand or "", (card.brand or "card").capitalize())
    label = f"{brand} ending in {card.last4}"
    wallet = _WALLET_NAMES.get(card.wallet or "")
    return f"{wallet} ({label})" if wallet else label


def saved_card(user: UserModel, db: Session) -> PaymentCardModel | None:
    return db.scalar(
        select(PaymentCardModel)
        .where(
            PaymentCardModel.owner_user_id == user.id,
            PaymentCardModel.saved.is_(True),
            PaymentCardModel.removed_at.is_(None),
        )
        .order_by(PaymentCardModel.id.desc())
        .limit(1)
    )


def _unfinished_gifts():
    """Gifts that are placed but not charged yet, so they still need their order's card."""
    return (
        select(GiftOrderModel.id)
        .join(OrderPlacementModel, GiftOrderModel.placement_id == OrderPlacementModel.id)
        .where(
            GiftOrderModel.status.not_in(["draft", "canceled"]),
            GiftOrderModel.payment_status.not_in(["paid", "canceled"]),
        )
    )


def count_gifts_needing(card: PaymentCardModel, db: Session) -> int:
    gifts = _unfinished_gifts().where(OrderPlacementModel.card_id == card.id).subquery()
    return db.scalar(select(func.count()).select_from(gifts)) or 0


def record_agreement(
    db: Session,
    *,
    kind: str,
    source: str,
    text: str,
    card: PaymentCardModel,
    amount_cents: int | None = None,
    currency: str | None = None,
    placement: OrderPlacementModel | None = None,
) -> None:
    """Keep what the seller agreed to, word for word. The caller commits."""
    db.add(
        PaymentAgreementModel(
            owner_user_id=card.owner_user_id,
            placement_id=placement.id if placement else None,
            kind=kind,
            source=source,
            text=text,
            amount_cents=amount_cents,
            currency=currency,
            card_brand=card.brand,
            card_last4=card.last4,
        )
    )


def start_card_setup(user: UserModel, db: Session) -> dict[str, str]:
    """Open Stripe's card form for this user. Makes no charge.

    https://docs.stripe.com/payments/save-and-reuse
    """
    ensure_stripe_configured()
    if not settings.stripe_publishable_key:
        raise HTTPException(status_code=503, detail="Payments are not configured.")
    try:
        intent = stripe.SetupIntent.create(
            customer=_ensure_stripe_customer(user, db),
            # Card covers Apple Pay, Google Pay and Link too. We charge later, while
            # the seller is away, so only offer what works for that.
            payment_method_types=["card"],
            usage="off_session",
            metadata={"user_id": str(user.id)},
        )
    except stripe.error.StripeError as exc:
        logger.exception("Could not open a card form for user_id=%s", user.id)
        raise HTTPException(
            status_code=502, detail="We couldn't open the card form. Please try again."
        ) from exc
    db.add(PaymentCardModel(owner_user_id=user.id, setup_intent_id=str(intent["id"])))
    db.commit()
    return {
        "client_secret": str(intent["client_secret"]),
        "publishable_key": settings.stripe_publishable_key,
    }


def confirm_card(user: UserModel, setup_intent_id: str, db: Session) -> PaymentCardModel:
    """Turn a finished card form into a card we can use. Safe to call twice."""
    card = db.scalar(
        select(PaymentCardModel).where(
            PaymentCardModel.setup_intent_id == setup_intent_id,
            PaymentCardModel.owner_user_id == user.id,
            PaymentCardModel.removed_at.is_(None),
        )
    )
    if card is None:
        raise HTTPException(status_code=400, detail="Please enter your card again.")
    if card.payment_method_id:
        return card

    ensure_stripe_configured()
    try:
        intent = stripe.SetupIntent.retrieve(setup_intent_id, expand=["payment_method"])
    except stripe.error.StripeError as exc:
        logger.exception("Could not read card setup %s", setup_intent_id)
        raise HTTPException(
            status_code=502, detail="We couldn't check your card. Please try again."
        ) from exc
    method = _field(intent, "payment_method")
    if _field(intent, "status") != "succeeded" or not method:
        raise HTTPException(
            status_code=400, detail="Your card wasn't accepted. Please try again or use another."
        )
    _copy_card_details(card, method)
    db.add(card)
    db.commit()
    db.refresh(card)
    return card


def _copy_card_details(card: PaymentCardModel, method: object) -> None:
    details = _field(method, "card") or {}
    card.payment_method_id = str(_field(method, "id"))
    card.brand = _field(details, "brand")
    card.last4 = _field(details, "last4")
    card.wallet = _field(_field(details, "wallet") or {}, "type")


def save_card(card: PaymentCardModel, *, source: str, db: Session) -> None:
    """Use this card for future gifts, in place of any other. The caller commits.

    A card it replaces stays only as long as gifts already ordered on it need it.
    """
    db.execute(
        update(PaymentCardModel)
        .where(
            PaymentCardModel.owner_user_id == card.owner_user_id,
            PaymentCardModel.id != card.id,
            PaymentCardModel.saved.is_(True),
        )
        .values(saved=False)
    )
    card.saved = True
    db.add(card)
    record_agreement(db, kind="save_card", source=source, text=SAVE_CARD_AGREEMENT, card=card)


def remove_card(card: PaymentCardModel, db: Session) -> None:
    """Stop using a card and delete it at Stripe. The job retries if Stripe fails."""
    card.saved = False
    card.removed_at = card.removed_at or _now()
    db.add(card)
    db.commit()
    _delete_at_stripe(card, db)


def _delete_at_stripe(card: PaymentCardModel, db: Session) -> bool:
    """https://docs.stripe.com/api/payment_methods/detach"""
    try:
        ensure_stripe_configured()
        if not card.payment_method_id:
            # The form may have been finished without us hearing about it. If not, close it.
            intent = stripe.SetupIntent.retrieve(card.setup_intent_id)
            if _field(intent, "status") == "succeeded":
                card.payment_method_id = str(_field(intent, "payment_method"))
            elif _field(intent, "status") != "canceled":
                stripe.SetupIntent.cancel(card.setup_intent_id)
        if card.payment_method_id:
            stripe.PaymentMethod.detach(card.payment_method_id)
    except stripe.error.InvalidRequestError:
        # Stripe no longer has it, which is what we wanted.
        logger.info("Card %s was already gone at Stripe", card.id)
    except Exception:
        logger.exception("Could not delete card %s at Stripe; will retry", card.id)
        return False
    card.deleted_at = _now()
    db.add(card)
    db.commit()
    return True


def delete_unneeded_cards(db: Session) -> dict[str, int]:
    """Delete cards nothing needs any more, and retry deletions that failed."""
    was_used = exists().where(OrderPlacementModel.card_id == PaymentCardModel.id)
    is_needed = (
        _unfinished_gifts()
        .where(OrderPlacementModel.card_id == PaymentCardModel.id)
        .correlate(PaymentCardModel)
        .exists()
    )
    unneeded = db.scalars(
        select(PaymentCardModel).where(
            PaymentCardModel.saved.is_(False),
            PaymentCardModel.removed_at.is_(None),
            or_(was_used, PaymentCardModel.created_at <= _now() - UNUSED_CARD_AGE),
            ~is_needed,
        )
    ).all()
    for card in unneeded:
        card.removed_at = _now()
        db.add(card)
    db.commit()

    waiting = db.scalars(
        select(PaymentCardModel).where(
            PaymentCardModel.removed_at.is_not(None), PaymentCardModel.deleted_at.is_(None)
        )
    ).all()
    deleted = sum(_delete_at_stripe(card, db) for card in waiting)
    return {"deleted": deleted, "failed": len(waiting) - deleted}


def card_form_failed(setup_intent: object, db: Session) -> None:
    """Close a card form after too many failed tries.

    https://docs.stripe.com/disputes/prevention/card-testing
    """
    setup_intent_id = str(_field(setup_intent, "id"))
    db.execute(
        update(PaymentCardModel)
        .where(PaymentCardModel.setup_intent_id == setup_intent_id)
        .values(failed_attempts=PaymentCardModel.failed_attempts + 1)
    )
    db.commit()
    card = db.scalar(
        select(PaymentCardModel).where(PaymentCardModel.setup_intent_id == setup_intent_id)
    )
    if card is None or card.removed_at or card.failed_attempts < MAX_FAILED_ATTEMPTS:
        return
    if card.payment_method_id:
        return  # They got a card in after all. This message is late.
    try:
        ensure_stripe_configured()
        stripe.SetupIntent.cancel(setup_intent_id)
    except stripe.error.InvalidRequestError:
        # Already closed, or a card just went in. Either way there's nothing to stop.
        logger.info("Card form %s was already closed", setup_intent_id)
        return
    card.removed_at = card.deleted_at = _now()
    db.add(card)
    db.commit()


def _card_for_method(method: object, db: Session) -> PaymentCardModel | None:
    return db.scalar(
        select(PaymentCardModel).where(
            PaymentCardModel.payment_method_id == str(_field(method, "id"))
        )
    )


def card_removed_at_stripe(method: object, db: Session) -> None:
    """Forget a card that was removed in Stripe. Also hears about our own deletions."""
    card = _card_for_method(method, db)
    if card is None:
        return
    card.saved = False
    card.removed_at = card.removed_at or _now()
    card.deleted_at = card.deleted_at or _now()
    db.add(card)
    db.commit()


def card_changed_brand(card: PaymentCardModel, method: object) -> bool:
    """A card under a new brand needs a new agreement before we can charge it."""
    return _field(_field(method, "card") or {}, "brand") != card.brand


def card_updated_at_stripe(method: object, db: Session) -> None:
    """Follow a reissued card, or forget it if its brand changed."""
    card = _card_for_method(method, db)
    if card is None or card.removed_at:
        return
    if card_changed_brand(card, method):
        remove_card(card, db)
        return
    _copy_card_details(card, method)
    db.add(card)
    db.commit()
