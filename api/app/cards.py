"""Cards sellers give us: entered in our own form, charged later at fulfillment.

Nothing in this module charges a card. Stripe holds the card and everything about
it. We keep only Stripe's id for the card a seller saved, in
``users.stripe_default_payment_method_id``, and ask Stripe for the rest.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import stripe
from fastapi import HTTPException
from sqlalchemy.orm import Session

from .config import settings
from .models import UserModel
from .stripe_payments import _ensure_stripe_customer, _field, ensure_stripe_configured

logger = logging.getLogger(__name__)

_BRAND_NAMES = {
    "amex": "American Express",
    "diners": "Diners Club",
    "eftpos_au": "Eftpos",
    "jcb": "JCB",
    "unionpay": "UnionPay",
}
_WALLET_NAMES = {"apple_pay": "Apple Pay", "google_pay": "Google Pay"}


@dataclass(frozen=True)
class Card:
    """A card as Stripe describes it."""

    id: str
    # How we name it to its owner, like "Visa ending in 4242".
    label: str


def _card(method: object) -> Card:
    return Card(id=str(_field(method, "id")), label=card_label(_field(method, "card") or {}))


def card_label(details: object) -> str:
    """Link doesn't always share the last 4 digits."""
    last4 = _field(details, "last4")
    wallet = _field(_field(details, "wallet") or {}, "type")
    if not last4 or last4 == "0000":
        return "Link" if wallet == "link" else "your card"
    brand = _field(details, "brand") or "card"
    label = f"{_BRAND_NAMES.get(brand, brand.capitalize())} ending in {last4}"
    return f"{_WALLET_NAMES[wallet]} ({label})" if wallet in _WALLET_NAMES else label


def _stripe_unreachable() -> HTTPException:
    return HTTPException(status_code=502, detail="We couldn't reach Stripe. Please try again.")


def find_card(user: UserModel, payment_method_id: str | None) -> Card | None:
    """The user's card with this Stripe id, or None if it was removed."""
    if not payment_method_id:
        return None
    ensure_stripe_configured()
    try:
        method = stripe.PaymentMethod.retrieve(payment_method_id)
    except stripe.error.InvalidRequestError:
        return None
    except stripe.error.StripeError as exc:
        logger.exception("Could not read card %s", payment_method_id)
        raise _stripe_unreachable() from exc
    # Stripe keeps a removed card, but no longer ties it to a customer.
    return _card(method) if _field(method, "customer") == user.stripe_customer_id else None


def saved_card(user: UserModel) -> Card | None:
    return find_card(user, user.stripe_default_payment_method_id)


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
        )
    except stripe.error.StripeError as exc:
        logger.exception("Could not open a card form for user_id=%s", user.id)
        raise HTTPException(
            status_code=502, detail="We couldn't open the card form. Please try again."
        ) from exc
    return {
        "client_secret": str(intent["client_secret"]),
        "publishable_key": settings.stripe_publishable_key,
    }


def confirm_card(user: UserModel, setup_intent_id: str) -> Card:
    """The card entered in a finished card form. Safe to call twice."""
    ensure_stripe_configured()
    try:
        intent = stripe.SetupIntent.retrieve(setup_intent_id, expand=["payment_method"])
    except stripe.error.InvalidRequestError:
        intent = None
    except stripe.error.StripeError as exc:
        logger.exception("Could not read card setup %s", setup_intent_id)
        raise _stripe_unreachable() from exc
    if intent is None or _field(intent, "customer") != user.stripe_customer_id:
        raise HTTPException(status_code=400, detail="Please enter your card again.")
    method = _field(intent, "payment_method")
    if _field(intent, "status") != "succeeded" or not method:
        raise HTTPException(
            status_code=400, detail="Your card wasn't accepted. Please try again or use another."
        )
    return _card(method)


def save_card(user: UserModel, card: Card, db: Session) -> None:
    """Use this card for future gifts, in place of any other."""
    replaced = user.stripe_default_payment_method_id
    user.stripe_default_payment_method_id = card.id
    db.add(user)
    db.commit()
    if replaced and replaced != card.id:
        try:
            _delete_at_stripe(replaced)
        except stripe.error.StripeError:
            # Harmless: nothing points to it any more, so it can't be charged.
            logger.exception("Could not delete replaced card %s at Stripe", replaced)


def remove_saved_card(user: UserModel, db: Session) -> None:
    """Delete the saved card at Stripe, then forget it."""
    if not user.stripe_default_payment_method_id:
        return
    try:
        _delete_at_stripe(user.stripe_default_payment_method_id)
    except stripe.error.StripeError as exc:
        logger.exception("Could not remove the saved card of user_id=%s", user.id)
        raise _stripe_unreachable() from exc
    user.stripe_default_payment_method_id = None
    db.add(user)
    db.commit()


def _delete_at_stripe(payment_method_id: str) -> None:
    """https://docs.stripe.com/api/payment_methods/detach"""
    ensure_stripe_configured()
    try:
        stripe.PaymentMethod.detach(payment_method_id)
    except stripe.error.InvalidRequestError:
        logger.info("Card %s was already gone at Stripe", payment_method_id)
