"""Gift prices, Stripe customers and address-request emails."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime

import stripe
from fastapi import HTTPException
from sqlalchemy import or_, update
from sqlalchemy.orm import Session

from .config import GIFT_CATALOG, settings, stripe_price_for_gift
from .models import GiftOrderModel, UserModel
from .order_email import send_ops_payment_alert, send_recipient_address_request

logger = logging.getLogger(__name__)

AUTO_ORDER_GIFT_IDS = frozenset({"cookies-4", "cookies-12"})


def _field(obj: object, key: str, default: object | None = None) -> object | None:
    """Read a field from a Stripe object or plain dict.

    stripe-python 15's ``StripeObject`` no longer supports dict-style ``.get()``,
    so this reads via subscript and falls back to ``default`` when the key is
    absent (works for both ``StripeObject`` and plain ``dict``).
    """
    try:
        return obj[key]  # type: ignore[index]
    except (KeyError, TypeError):
        return default


def ensure_stripe_configured() -> None:
    if not settings.stripe_secret_key:
        raise HTTPException(status_code=503, detail="Payments are not configured.")
    stripe.api_key = settings.stripe_secret_key


def ensure_stripe_webhook_configured() -> None:
    if not settings.stripe_secret_key or not settings.stripe_webhook_secret:
        raise HTTPException(status_code=503, detail="Payment webhooks are not configured.")
    stripe.api_key = settings.stripe_secret_key


# Cache live Stripe price lookups so the public /gifts endpoint does not hit
# Stripe on every page load. (price_id -> (fetched_at_monotonic, unit_amount, currency))
_PRICE_CACHE: dict[str, tuple[float, int | None, str | None]] = {}
_PRICE_CACHE_TTL_SECONDS = 300


def _price_amount(price_id: str) -> tuple[int | None, str | None]:
    now = time.monotonic()
    cached = _PRICE_CACHE.get(price_id)
    if cached and now - cached[0] < _PRICE_CACHE_TTL_SECONDS:
        return cached[1], cached[2]
    price = stripe.Price.retrieve(price_id)
    unit_amount = _field(price, "unit_amount")
    currency = _field(price, "currency")
    _PRICE_CACHE[price_id] = (now, unit_amount, currency)
    return unit_amount, currency


def list_gift_prices() -> list[dict]:
    """Return the catalog with live Stripe unit amounts.

    Amounts are `None` when Stripe is not configured or a price lookup fails, so
    the UI can fall back gracefully instead of showing a hardcoded number.
    """
    stripe_ready = bool(settings.stripe_secret_key)
    if stripe_ready:
        stripe.api_key = settings.stripe_secret_key

    amount_by_price: dict[str, tuple[int | None, str | None]] = {}
    results: list[dict] = []
    for item in GIFT_CATALOG:
        gift_id = str(item["id"])
        price_id = stripe_price_for_gift(gift_id)
        unit_amount: int | None = None
        currency: str | None = None
        if stripe_ready and price_id:
            if price_id not in amount_by_price:
                try:
                    amount_by_price[price_id] = _price_amount(price_id)
                except Exception:
                    amount_by_price[price_id] = (None, None)
            unit_amount, currency = amount_by_price[price_id]
        results.append(
            {
                "gift_id": gift_id,
                "cookie_count": int(item["cookie_count"]),
                "unit_amount": unit_amount,
                "currency": currency,
            }
        )
    return results


def resolve_stripe_price_id(gift_id: str) -> str:
    price_id = stripe_price_for_gift(gift_id)
    if not price_id:
        raise HTTPException(
            status_code=503,
            detail=f"No Stripe price configured for gift '{gift_id}'.",
        )
    return price_id


def gift_price(gift_id: str) -> tuple[int, str]:
    """Today's price of a gift, in cents, and its currency."""
    ensure_stripe_configured()
    try:
        cents, currency = _price_amount(resolve_stripe_price_id(gift_id))
    except stripe.error.StripeError:
        logger.exception("Could not read the price of %s", gift_id)
        cents = currency = None
    if cents is None or currency is None:
        raise HTTPException(status_code=503, detail="Prices aren't available. Please try again.")
    return cents, currency


def _address_form_url(token: str) -> str:
    return f"{settings.web_base_url.rstrip('/')}/ship/{token}"


def _redeem_page_url() -> str:
    return f"{settings.web_base_url.rstrip('/')}/redeem"


def _gift_label(gift_id: str) -> str:
    for item in GIFT_CATALOG:
        if str(item["id"]) == gift_id:
            count = int(item["cookie_count"])
            return "1 cookie" if count == 1 else f"{count} cookies"
    return gift_id


def send_address_request_for_order(order: GiftOrderModel, db: Session) -> GiftOrderModel:
    """Email the recipient an address-request link (once, even if called twice at the same time)."""
    if (
        not order.address_request_token
        or not order.redeem_code
        or not order.recipient_email
        or order.address_request_sent_at is not None
    ):
        return order
    if not _mark_address_request(order, db, datetime.now(UTC)):
        return order

    owner = db.get(UserModel, order.owner_user_id)
    try:
        sent = _send_address_request(order, owner)
    except Exception:
        _mark_address_request(order, db, None)
        raise
    if not sent:
        # Back to unsent, so the payments job tries again.
        _mark_address_request(order, db, None)
    return order


def _mark_address_request(
    order: GiftOrderModel, db: Session, sent_at: datetime | None
) -> bool:
    """Change when we emailed the recipient, unless someone else just did."""
    column = GiftOrderModel.address_request_sent_at
    marked = db.execute(
        update(GiftOrderModel)
        .where(
            GiftOrderModel.id == order.id,
            column.is_(None) if sent_at else column.is_not(None),
        )
        .values(address_request_sent_at=sent_at)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    db.refresh(order)
    return marked.rowcount == 1


def _send_address_request(order: GiftOrderModel, owner: UserModel | None) -> bool:
    return send_recipient_address_request(
        recipient_name=order.recipient_name,
        recipient_email=order.recipient_email,
        address_form_url=_address_form_url(order.address_request_token),
        redeem_url=_redeem_page_url(),
        redeem_code=order.redeem_code,
        gift_label=_gift_label(order.gift_id),
        note=order.note,
        sender_name=owner.name if owner else None,
        sender_company=owner.company if owner else None,
        sender_avatar_data=owner.avatar_data if owner else None,
        sender_avatar_content_type=owner.avatar_content_type if owner else None,
    )

def _ensure_stripe_customer(current_user: UserModel, db: Session) -> str:
    """Return the user's Stripe customer id, creating and persisting one if needed.

    Reusing a single customer per user keeps their orders grouped in the Stripe
    dashboard instead of creating a new customer for every order.
    """
    if current_user.stripe_customer_id:
        # Verify the stored id still resolves in the current Stripe mode. A
        # customer created under test keys does not exist once live keys are in
        # use (Stripe returns "No such customer"), so fall through and mint a
        # fresh one instead of failing.
        try:
            existing = stripe.Customer.retrieve(current_user.stripe_customer_id)
            if not _field(existing, "deleted"):
                return current_user.stripe_customer_id
        except stripe.error.InvalidRequestError:
            pass

    customer_kwargs: dict = {
        "email": current_user.email,
        "metadata": {"user_id": str(current_user.id)},
    }
    if current_user.name:
        customer_kwargs["name"] = current_user.name
    if current_user.company:
        customer_kwargs["metadata"]["company"] = current_user.company
    customer = stripe.Customer.create(**customer_kwargs)
    # If two card forms opened at once, both use whichever customer was stored first.
    known = UserModel.stripe_customer_id
    db.execute(
        update(UserModel)
        .where(
            UserModel.id == current_user.id,
            or_(known.is_(None), known == current_user.stripe_customer_id),
        )
        .values(stripe_customer_id=customer["id"])
        .execution_options(synchronize_session=False)
    )
    db.commit()
    db.refresh(current_user)
    return current_user.stripe_customer_id


def alert_late_checkout_payment(session: object) -> None:
    """Tell the team that money arrived through a checkout from before saved cards.

    Nothing is marked paid here: the gift may have been placed again since, so a
    person decides whether to send it or refund it.
    """
    if _field(session, "mode") != "payment" or _field(session, "payment_status") != "paid":
        return
    metadata = _field(session, "metadata", {}) or {}
    order_ids = _field(metadata, "gift_order_ids") or _field(metadata, "gift_order_id") or "unknown"
    session_id = _field(session, "id")
    logger.error("Late payment on an old checkout session=%s orders=%s", session_id, order_ids)
    send_ops_payment_alert(
        subject="A payment arrived from an old checkout",
        details={
            "Checkout": str(session_id),
            "Gift orders": str(order_ids),
            "Amount (cents)": str(_field(session, "amount_total")),
            "What to do": "Refund it in Stripe. The seller can place the order again.",
        },
        context=f"late-checkout-payment session={session_id}",
    )
