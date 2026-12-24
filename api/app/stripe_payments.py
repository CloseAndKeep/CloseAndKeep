"""Stripe Checkout for gift orders."""

from __future__ import annotations

import logging
import time
from collections import Counter
from datetime import UTC, datetime
from hashlib import sha256
from urllib.parse import urlparse

import stripe
from fastapi import HTTPException
from sqlalchemy import case, select, update
from sqlalchemy.orm import Session

from .config import GIFT_CATALOG, settings, stripe_price_for_gift
from .models import GiftOrderModel, ProspectModel, UserModel
from .order_email import (
    send_ops_paid_after_cancel,
    send_orderer_receipt,
    send_recipient_address_request,
    send_seller_add_card_again,
    send_seller_payment_needed,
)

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


def _web_url(path: str) -> str:
    return f"{settings.web_base_url.rstrip('/')}{path}"


def _address_form_url(token: str) -> str:
    return _web_url(f"/ship/{token}")


def _redeem_page_url() -> str:
    return _web_url("/redeem")


def order_url(order_id: int) -> str:
    return _web_url(f"/orders/{order_id}")


def _gift_label(gift_id: str) -> str:
    for item in GIFT_CATALOG:
        if str(item["id"]) == gift_id:
            count = int(item["cookie_count"])
            return "1 cookie" if count == 1 else f"{count} cookies"
    return gift_id


_FULFILLMENT_STATUSES = ("queued", "ordered", "shipped", "delivered")


def mark_order_paid(
    order: GiftOrderModel,
    db: Session,
    *,
    notify_ops: bool = True,
) -> bool:
    """Record a payment for the order. True when this call newly queued it.

    The claim is one conditional UPDATE, so two calls fulfilling the same
    payment at once send the receipt and ops email only once. A canceled order
    stays canceled: no receipt or fulfillment, and ops is asked to refund.
    """
    already_queued = order.status in _FULFILLMENT_STATUSES
    claimed = db.execute(
        update(GiftOrderModel)
        .where(GiftOrderModel.id == order.id, GiftOrderModel.payment_status != "paid")
        .values(
            payment_status="paid",
            status=case(
                (
                    GiftOrderModel.status.in_((*_FULFILLMENT_STATUSES, "canceled")),
                    GiftOrderModel.status,
                ),
                else_="queued",
            ),
        )
    ).rowcount
    db.commit()
    db.refresh(order)
    if not claimed:
        return False

    prospect = db.get(ProspectModel, order.prospect_id)
    owner = db.get(UserModel, order.owner_user_id)
    if order.status == "canceled":
        logger.error("Order %s was paid after it was canceled; it needs a refund", order.id)
        send_ops_paid_after_cancel(
            order_id=order.id,
            placed_by_email=owner.email if owner else "",
            payment_intent_id=order.stripe_payment_intent_id,
        )
        return False
    if owner:
        send_orderer_receipt(
            order_id=order.id,
            orderer_email=owner.email,
            gift_label=_gift_label(order.gift_id),
            recipient_name=order.recipient_name,
            shipping_address=order.shipping_address,
            order_url=order_url(order.id),
        )
    if prospect and owner and not already_queued and notify_ops:
        # Payment is done; hand off to fulfillment (email today, bakery API later).
        from .fulfillment import dispatch_queued_fulfillment

        dispatch_queued_fulfillment(order, prospect=prospect, owner=owner, db=db)
    return not already_queued


def _mark_orders_paid(orders: list[GiftOrderModel], db: Session) -> None:
    """Mark every order one payment covered as paid, with one ops email for several."""
    if len(orders) == 1:
        mark_order_paid(orders[0], db)
        return
    newly_queued = [order for order in orders if mark_order_paid(order, db, notify_ops=False)]
    owner = db.get(UserModel, orders[0].owner_user_id)
    paid_for_ops = [
        (order, prospect)
        for order in newly_queued
        if (prospect := db.get(ProspectModel, order.prospect_id)) is not None
    ]
    if owner is not None and paid_for_ops:
        from .fulfillment import dispatch_queued_fulfillment_batch

        dispatch_queued_fulfillment_batch(paid_for_ops, owner=owner, db=db)


def send_address_request_for_order(order: GiftOrderModel, db: Session) -> GiftOrderModel:
    """Email the recipient an address-request link (once, even if called concurrently)."""
    if (
        not order.address_request_token
        or not order.redeem_code
        or not order.recipient_email
        or order.address_request_sent_at is not None
    ):
        return order

    claimed = db.execute(
        update(GiftOrderModel)
        .where(
            GiftOrderModel.id == order.id,
            GiftOrderModel.address_request_sent_at.is_(None),
        )
        .values(address_request_sent_at=datetime.now(UTC))
    ).rowcount
    db.commit()
    db.refresh(order)
    if not claimed:
        return order

    owner = db.get(UserModel, order.owner_user_id)
    send_recipient_address_request(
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
    return order


def _close_checkout(order: GiftOrderModel, db: Session) -> bool:
    """Close the order's Checkout so it can't be paid there any more.

    Returns True when that Checkout already paid for this order (it is fulfilled
    here). Otherwise the order leaves the session, and other orders on an expired
    batch Checkout get a new one. Raises HTTPException while a payment is still
    processing or when Stripe can't confirm the Checkout is closed.
    """
    session_id = order.stripe_checkout_session_id
    if not session_id:
        return False
    try:
        ensure_stripe_configured()
        try:
            stripe.checkout.Session.expire(session_id)
        except stripe.error.InvalidRequestError as exc:
            # Stripe only expires open sessions, so this one is finished, expired or gone.
            missing = exc.code == "resource_missing"
            session = None if missing else stripe.checkout.Session.retrieve(session_id)
        else:
            _replace_shared_checkout(session_id, order, db)
            session = None
        status = _field(session, "status")
        if status == "complete" and _field(session, "payment_status") != "unpaid":
            fulfill_checkout(session_id, db)
            line_items = _order_ids_from_metadata(_field(session, "metadata"), _LINE_ITEM_ORDER_IDS)
            return order.id in line_items
        if status == "complete":
            raise HTTPException(
                status_code=502,
                detail="The payment for this order is still processing. Try again shortly.",
            )
        if session is not None and status != "expired":
            raise HTTPException(
                status_code=502,
                detail="Unable to close the Stripe checkout for this order. Try again shortly.",
            )
    except stripe.error.StripeError as exc:
        logger.exception(
            "Failed to close checkout for order_id=%s session=%s", order.id, session_id
        )
        raise HTTPException(
            status_code=502,
            detail="Unable to close the Stripe checkout for this order.",
        ) from exc
    _unlink_from_checkout([order], session_id, db)
    return False


def close_checkout_before_cancel(order: GiftOrderModel, db: Session) -> None:
    """Make sure an unpaid order can't still be paid for once it is canceled.

    Call before canceling. If the seller already paid, the charge is recorded as
    paid and stops the cancel, because we never refund automatically. A payment
    that is still processing, or a saved-card charge awaiting Stripe, stops it too.
    """
    if order.payment_status != "pending" or order.status == "canceled":
        return
    _refuse_while_charging([order])
    if _close_checkout(order, db):
        raise HTTPException(
            status_code=409,
            detail=(
                "This order was already paid for, so it was not canceled. "
                "No refund was made."
            ),
        )


def _replace_shared_checkout(session_id: str, canceled: GiftOrderModel, db: Session) -> None:
    """Give the other unpaid orders on a just-expired batch checkout a new one."""
    others = [
        o
        for o in _orders_sharing_checkout_session(session_id, db)
        if o.id != canceled.id
        and o.payment_status == "pending"
        and o.status in _CHECKOUT_STATUSES
    ]
    owner = db.get(UserModel, canceled.owner_user_id)
    if not others or owner is None:
        return
    try:
        create_checkout_session(others, owner, db)
    except (HTTPException, stripe.error.StripeError):
        # Not fatal: Pay on each remaining order still starts a new checkout.
        logger.exception("Failed to replace shared checkout session=%s", session_id)


def _expected_amount_for_orders(orders: list[GiftOrderModel]) -> tuple[int, str]:
    """Sum catalog Stripe prices for the given orders.

    Raises HTTPException if any price cannot be resolved (fail closed).
    """
    ensure_stripe_configured()
    total = 0
    currency: str | None = None
    for order in orders:
        price_id = order.stripe_price_id or resolve_stripe_price_id(order.gift_id)
        try:
            unit_amount, price_currency = _price_amount(price_id)
        except Exception as exc:
            logger.exception("Price lookup failed for price_id=%s", price_id)
            raise HTTPException(
                status_code=502,
                detail="Unable to verify payment amount against catalog prices.",
            ) from exc
        if unit_amount is None or not price_currency:
            raise HTTPException(
                status_code=502,
                detail="Unable to verify payment amount against catalog prices.",
            )
        if currency is None:
            currency = str(price_currency).lower()
        elif str(price_currency).lower() != currency:
            raise HTTPException(
                status_code=400,
                detail="Checkout currency mismatch across gift catalog prices.",
            )
        total += int(unit_amount)
    if currency is None:
        raise HTTPException(status_code=400, detail="No orders to verify payment for.")
    return total, currency


def _orders_sharing_checkout_session(
    session_id: str | None, db: Session
) -> list[GiftOrderModel]:
    if not session_id:
        return []
    return list(
        db.scalars(
            select(GiftOrderModel).where(GiftOrderModel.stripe_checkout_session_id == session_id)
        ).all()
    )


def _has_shipping_address(order: GiftOrderModel) -> bool:
    return bool((order.shipping_address or "").strip())


def _session_line_items(session: object) -> list[object]:
    line_items = _field(session, "line_items")
    if _field(line_items, "has_more"):
        # Stripe: Fulfill orders > Create a fulfillment function (many line items:
        # API reference > Retrieve a Checkout Session's line items, with auto-pagination)
        return list(
            stripe.checkout.Session.list_line_items(_field(session, "id"), limit=100)
            .auto_paging_iter()
        )
    return list(_field(line_items, "data") or [])


def _line_items_match_orders(session: object, orders: list[GiftOrderModel]) -> bool:
    """True when the session charged exactly these orders' prices, before discounts."""
    session_id = _field(session, "id")
    charged = Counter(
        (_field(_field(item, "price"), "id"), _field(item, "quantity"))
        for item in _session_line_items(session)
    )
    if charged != Counter((order.stripe_price_id, 1) for order in orders):
        logger.error("Checkout line items don't match orders session_id=%s", session_id)
        return False
    try:
        amount, currency = _expected_amount_for_orders(orders)
    except HTTPException:
        logger.exception("Couldn't verify catalog prices for session_id=%s", session_id)
        return False
    # amount_subtotal is before discounts, so promotion codes still fulfill.
    if _field(session, "amount_subtotal") != amount or _field(session, "currency") != currency:
        logger.error("Checkout amount doesn't match catalog prices session_id=%s", session_id)
        return False
    return True


def _unlink_from_checkout(orders: list[GiftOrderModel], session_id: str, db: Session) -> int:
    """Detach unpaid orders from a finished session. Returns how many were still linked."""
    if not orders:
        return 0
    unlinked = db.execute(
        update(GiftOrderModel)
        .where(
            GiftOrderModel.id.in_([o.id for o in orders]),
            GiftOrderModel.stripe_checkout_session_id == session_id,
            GiftOrderModel.payment_status == "pending",
        )
        .values(stripe_checkout_session_id=None)
    ).rowcount
    db.commit()
    for order in orders:
        db.refresh(order)
    return unlinked


def fulfill_checkout(session_id: str, db: Session) -> None:
    """Fulfill a completed Checkout Session. Safe to call repeatedly or concurrently.

    The webhook, the Checkout landing page and the order page call this. The
    orders the session was created for come from its metadata: its line items are
    marked paid once they match the session exactly, and orders waiting on an
    address get their address request and leave the session. The card Checkout
    saved becomes the seller's card on file.
    """
    _fulfill_session(_retrieve_checkout_for_fulfillment(session_id), db)


def fulfill_returning_checkout(session_id: str, user: UserModel, db: Session) -> bool:
    """Fulfill the seller's Checkout from the page Checkout returned them to.

    True when the Checkout was a payment for orders, False when it only saved the
    card. The webhook still fulfills it if the seller never gets back to the page.
    """
    # Stripe: Fulfill orders > Trigger fulfillment on your landing page
    try:
        session = _retrieve_checkout_for_fulfillment(session_id)
    except stripe.error.InvalidRequestError as exc:
        raise HTTPException(status_code=404, detail="Checkout not found.") from exc
    except stripe.error.StripeError as exc:
        logger.exception("Couldn't retrieve Checkout session_id=%s", session_id)
        raise HTTPException(
            status_code=502, detail="Unable to confirm your checkout. Try again shortly."
        ) from exc
    if not user.stripe_customer_id or _field(session, "customer") != user.stripe_customer_id:
        raise HTTPException(status_code=404, detail="Checkout not found.")
    _fulfill_session(session, db)
    return _field(session, "mode") == "payment"


def _retrieve_checkout_for_fulfillment(session_id: str) -> object:
    ensure_stripe_configured()
    # Stripe: Fulfill orders > Create a fulfillment function (line_items expanded,
    # and the intents too: Set up future payments > Retrieve the SetupIntent)
    return stripe.checkout.Session.retrieve(
        session_id,
        expand=["line_items", "setup_intent.payment_method", "payment_intent.payment_method"],
    )


def _fulfill_session(session: object, db: Session) -> None:
    # An open setup-mode session already reports no_payment_required, so check status too.
    if _field(session, "status") != "complete" or _field(session, "payment_status") == "unpaid":
        return
    session_id = str(_field(session, "id"))

    metadata = _field(session, "metadata")
    paid = _orders_from_metadata(metadata, _LINE_ITEM_ORDER_IDS, db)
    waiting = _orders_from_metadata(metadata, _WAITING_ORDER_IDS, db)
    if paid and not _line_items_match_orders(session, paid):
        return

    payment_intent = _field(session, "payment_intent")
    intent = _field(session, "setup_intent") or payment_intent
    _save_payment_method(_field(intent, "payment_method"), _field(session, "customer"), db)
    if paid:
        for order in paid:
            order.stripe_payment_intent_id = _field(payment_intent, "id")
        db.commit()
        _mark_orders_paid(paid, db)
    for order in waiting:
        send_address_request_for_order(order, db)
    # The card is saved, so these orders no longer depend on the session.
    _unlink_from_checkout(waiting, session_id, db)


def checkout_payment_failed(session_id: str, db: Session) -> None:
    """A delayed payment method failed after Checkout: tell the seller once.

    The orders leave the dead session, so Complete checkout starts a new one.
    """
    ensure_stripe_configured()
    # Stripe: Fulfill orders > Create a payment event handler (async_payment_failed)
    session = stripe.checkout.Session.retrieve(session_id)
    if _field(session, "payment_status") != "unpaid":
        return
    metadata = _field(session, "metadata")
    orders = [
        *_orders_from_metadata(metadata, _LINE_ITEM_ORDER_IDS, db),
        *_orders_from_metadata(metadata, _WAITING_ORDER_IDS, db),
    ]
    if orders and _unlink_from_checkout(orders, session_id, db):
        _tell_seller_payment_needed(
            [o for o in orders if o.payment_status == "pending" and o.status != "canceled"],
            "Your payment didn't go through.",
            db,
        )


def _save_payment_method(payment_method: object, customer_id: object, db: Session) -> None:
    """Make the card Checkout saved the customer's card on file, replacing the old one.

    Only a card still attached to the customer counts, so a late retry of an older
    session can't bring back a card that was replaced or removed.
    """
    if not payment_method or not customer_id or _field(payment_method, "customer") != customer_id:
        return
    user = db.scalar(select(UserModel).where(UserModel.stripe_customer_id == customer_id))
    payment_method_id = _field(payment_method, "id")
    if user is None or user.stripe_default_payment_method_id == payment_method_id:
        return
    previous = user.stripe_default_payment_method_id
    user.stripe_default_payment_method_id = payment_method_id
    db.commit()
    if previous:
        _detach_payment_method(previous)


def _detach_payment_method(payment_method_id: str) -> None:
    try:
        # Stripe: API reference > Detach a PaymentMethod from a Customer
        stripe.PaymentMethod.detach(payment_method_id)
    except stripe.error.InvalidRequestError:
        # Already detached, for example from the Stripe Dashboard.
        logger.warning("Payment method %s was already detached", payment_method_id)


def sync_order_payment_from_stripe(order: GiftOrderModel, db: Session) -> GiftOrderModel:
    """Fulfill the order's Checkout from the order page, in case the webhook is late."""
    if order.payment_status == "paid" or not order.stripe_checkout_session_id:
        return order
    fulfill_checkout(order.stripe_checkout_session_id, db)
    db.refresh(order)
    return order


def _ensure_stripe_customer(current_user: UserModel, db: Session) -> str:
    """Return the user's Stripe customer id, creating and persisting one if needed.

    Reusing a single customer per user keeps their orders grouped in the Stripe
    dashboard instead of creating a fresh guest customer on every checkout.
    """
    if current_user.stripe_customer_id:
        # Verify the stored id still resolves in the current Stripe mode. A
        # customer created under test keys does not exist once live keys are in
        # use (Stripe returns "No such customer"), so fall through and mint a
        # fresh one instead of failing checkout.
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
    current_user.stripe_customer_id = customer["id"]
    # A saved card belongs to the old customer, so it can't be charged for this one.
    current_user.stripe_default_payment_method_id = None
    db.add(current_user)
    db.commit()
    db.refresh(current_user)
    return current_user.stripe_customer_id


def _reuse_open_checkout_session(order: GiftOrderModel) -> str | None:
    """Return the URL of the order's existing Checkout Session if it is still open.

    Prevents repeated checkout attempts from creating multiple payable sessions
    for the same order (which could let a user be charged more than once).
    """
    if not order.stripe_checkout_session_id:
        return None
    try:
        session = stripe.checkout.Session.retrieve(order.stripe_checkout_session_id)
    except stripe.error.StripeError:
        return None
    if _field(session, "status") == "open" and _field(session, "url"):
        return session["url"]
    return None


def checkout_return_base(origin: str | None) -> str:
    """App origin to send the buyer back to after Stripe Checkout.

    The session cookie is host-only. Returning to a different host (apex vs
    www) looks like a logout. Prefer the browser Origin when it is an allowed
    CloseAndKeep origin; otherwise use WEB_BASE_URL.
    """
    fallback = settings.web_base_url.rstrip("/")
    candidate = (origin or "").strip().rstrip("/")
    if not _is_http_origin(candidate):
        return fallback
    allowed = {item.rstrip("/") for item in settings.cors_origins}
    allowed.add(fallback)
    allowed.update(_closeandkeep_host_pair(fallback))
    if candidate in allowed:
        return candidate
    return fallback


def _checkout_return_urls(origin: str | None, path: str) -> tuple[str, str]:
    """Stay signed in on ``path`` after Checkout succeeds or is canceled.

    Stripe fills in the session id on success (Fulfill orders > Configure a
    landing page URL).
    """
    base = checkout_return_base(origin) + path
    return (
        f"{base}?payment=success&session_id={{CHECKOUT_SESSION_ID}}",
        f"{base}?payment=cancel",
    )


def _is_http_origin(value: str) -> bool:
    if not value:
        return False
    parsed = urlparse(value)
    return (
        parsed.scheme in {"http", "https"}
        and bool(parsed.netloc)
        and parsed.path in {"", "/"}
        and not parsed.query
        and not parsed.fragment
    )


def _closeandkeep_host_pair(base: str) -> set[str]:
    """Allow the other closeandkeep.com host so www and apex share a return."""
    parsed = urlparse(base)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"}:
        return set()
    if host == "closeandkeep.com":
        return {f"{parsed.scheme}://www.closeandkeep.com"}
    if host == "www.closeandkeep.com":
        return {f"{parsed.scheme}://closeandkeep.com"}
    return set()


_CHECKOUT_STATUSES = ("pending_payment", "no_address")

SAVED_CARD_TERMS_MESSAGE = (
    "We save your card to charge it for each gift order you place, including orders "
    "placed through connected AI tools or CRM auto-orders. See our [terms]({terms_url})."
)


# Metadata fields listing order ids. Values max out at 500 characters, so a long
# list continues in <field>_2, <field>_3 and so on.
_LINE_ITEM_ORDER_IDS = "line_item_order_ids"  # Checkout: the orders it charges
_WAITING_ORDER_IDS = "waiting_order_ids"  # Checkout: orders waiting on an address
_CHARGED_ORDER_IDS = "gift_order_ids"  # saved-card PaymentIntent: the orders it charges
# Marks the PaymentIntents charge_saved_card creates, so their webhooks can be told
# apart from the PaymentIntents Checkout creates.
_SAVED_CARD_CHARGE = "saved_card"


def _order_ids_key(field: str, index: int) -> str:
    return field if index == 1 else f"{field}_{index}"


def _order_ids_metadata(field: str, orders: list[GiftOrderModel]) -> dict[str, str]:
    chunks: list[str] = []
    for order in orders:
        order_id = str(order.id)
        if chunks and len(chunks[-1]) + 1 + len(order_id) <= 500:
            chunks[-1] += f",{order_id}"
        else:
            chunks.append(order_id)
    return {_order_ids_key(field, index): chunk for index, chunk in enumerate(chunks, start=1)}


def _order_ids_from_metadata(metadata: object, field: str) -> list[int]:
    order_ids: list[int] = []
    index = 1
    while chunk := _field(metadata, _order_ids_key(field, index)):
        order_ids.extend(int(order_id) for order_id in str(chunk).split(","))
        index += 1
    return order_ids


def _orders_from_metadata(metadata: object, field: str, db: Session) -> list[GiftOrderModel]:
    """The seller's orders a Checkout Session or PaymentIntent lists in ``field``."""
    order_ids = _order_ids_from_metadata(metadata, field)
    if not order_ids:
        return []
    return list(
        db.scalars(
            select(GiftOrderModel)
            .where(
                GiftOrderModel.id.in_(order_ids),
                GiftOrderModel.owner_user_id == int(str(_field(metadata, "user_id"))),
            )
            .order_by(GiftOrderModel.id)
        )
    )


_CHARGE_IN_FLIGHT = "We're confirming a payment for this order. Try again in a few minutes."


def _check_payable(orders: list[GiftOrderModel], user: UserModel) -> None:
    for order in orders:
        if order.owner_user_id != user.id:
            raise HTTPException(status_code=404, detail="Order not found.")
        if order.payment_status == "paid":
            raise HTTPException(status_code=400, detail="This order is already paid.")
        if order.status not in _CHECKOUT_STATUSES:
            raise HTTPException(status_code=400, detail="This order cannot be paid.")
    _refuse_while_charging(orders)


def _refuse_while_charging(orders: list[GiftOrderModel]) -> None:
    """A saved-card charge awaiting Stripe's outcome blocks paying again or canceling."""
    if any(order.saved_card_charge_started_at for order in orders):
        raise HTTPException(status_code=409, detail=_CHARGE_IN_FLIGHT)


def create_checkout_session(
    orders: list[GiftOrderModel],
    user: UserModel,
    db: Session,
    *,
    origin: str | None = None,
    return_path: str = "/orders",
) -> str:
    """One Checkout Session that saves the seller's card and pays for ``orders``.

    Address-known orders are the line items, in payment mode. With none (every
    order waits on an address, or there are no orders), setup mode only saves the
    card. The metadata records which orders are line items and which wait, so
    fulfillment pays exactly the line items and emails the waiting recipients.
    """
    _check_payable(orders, user)

    ensure_stripe_configured()

    # Reuse when every order already points at the same still-open session.
    session_ids = {o.stripe_checkout_session_id for o in orders}
    if len(session_ids) == 1 and None not in session_ids:
        reusable_url = _reuse_open_checkout_session(orders[0])
        if reusable_url:
            return reusable_url

    paid = [o for o in orders if _has_shipping_address(o)]
    waiting = [o for o in orders if not _has_shipping_address(o)]
    for order in paid:
        order.stripe_price_id = resolve_stripe_price_id(order.gift_id)
    success_url, cancel_url = _checkout_return_urls(origin, return_path)
    terms_url = _web_url("/terms#saved-card")
    try:
        session_params: dict = {
            "customer": _ensure_stripe_customer(user, db),
            "success_url": success_url,
            "cancel_url": cancel_url,
            "metadata": {
                "user_id": str(user.id),
                **_order_ids_metadata(_LINE_ITEM_ORDER_IDS, paid),
                **_order_ids_metadata(_WAITING_ORDER_IDS, waiting),
            },
            # Stripe: Extend checkout with custom components > Customize text and policies
            # (adds a link to our terms; Stripe's payment method reuse agreement still shows)
            "custom_text": {
                "submit": {"message": SAVED_CARD_TERMS_MESSAGE.format(terms_url=terms_url)}
            },
        }
        if paid:
            # Stripe: Save payment details during payment > Save payment methods to charge them off-session
            session = stripe.checkout.Session.create(
                mode="payment",
                line_items=[{"price": order.stripe_price_id, "quantity": 1} for order in paid],
                payment_intent_data={"setup_future_usage": "off_session"},
                allow_promotion_codes=True,
                **session_params,
            )
        else:
            # Stripe: Set up future payments > Create a Checkout Session
            session = stripe.checkout.Session.create(mode="setup", currency="usd", **session_params)
    except stripe.error.StripeError as exc:
        logger.exception("Couldn't create a Checkout Session for orders=%s", [o.id for o in orders])
        raise HTTPException(
            status_code=502, detail="Unable to start Stripe Checkout. Try again shortly."
        ) from exc

    for order in orders:
        order.stripe_checkout_session_id = session["id"]
    db.commit()
    return session["url"]


_CARD_DECLINED = "Your card on file was declined."
# Who hears about a failed saved-card charge: at placement the seller is on the
# page and goes to Checkout; after an address arrives they get an email.
_PLACEMENT = "placement"
_ADDRESS = "address"


class SavedCardChargeFailed(Exception):
    """The card on file couldn't pay, and nothing was charged.

    ``message`` is safe to show the seller. ``first_report`` is False when the
    payment_intent.payment_failed webhook settled this decline first.
    """

    def __init__(self, message: str, *, first_report: bool = True) -> None:
        super().__init__(message)
        self.message = message
        self.first_report = first_report


def _charge_idempotency_key(
    orders: list[GiftOrderModel], payment_method_id: str, amount: int, currency: str, context: str
) -> str:
    # Stripe: API reference > Idempotent requests. One key names one request: these
    # orders, this card, this amount, from this step. Reusing a key with other
    # parameters errors, so anything that changes the request changes the key.
    order_ids = ",".join(str(order_id) for order_id in sorted(o.id for o in orders))
    request = f"{order_ids}:{payment_method_id}:{amount}:{currency}:{context}"
    return f"saved-card-charge-{sha256(request.encode()).hexdigest()}"


def _start_charge(orders: list[GiftOrderModel], key: str, db: Session) -> None:
    for order in orders:
        order.saved_card_charge_started_at = datetime.now(UTC)
        order.saved_card_charge_key = key
        order.saved_card_declined_at = None
    db.commit()


def _settle_charge(
    orders: list[GiftOrderModel], key: str, db: Session, *, declined: bool = False
) -> bool:
    """Clear the charge's in-flight mark, noting a decline. True only for the first caller.

    The synchronous charge and its payment_intent webhook both call this, so
    whichever settles the charge second changes nothing.
    """
    settled = db.execute(
        update(GiftOrderModel)
        .where(
            GiftOrderModel.id.in_([o.id for o in orders]),
            GiftOrderModel.saved_card_charge_key == key,
        )
        .values(
            saved_card_charge_started_at=None,
            saved_card_charge_key=None,
            saved_card_declined_at=datetime.now(UTC) if declined else None,
        )
    ).rowcount
    db.commit()
    for order in orders:
        db.refresh(order)
    return bool(settled)


def _record_saved_card_payment(
    orders: list[GiftOrderModel], payment_intent_id: str, key: str, db: Session
) -> None:
    """Settle a succeeded saved-card charge and mark its orders paid (once)."""
    _settle_charge(orders, key, db)
    for order in orders:
        order.stripe_payment_intent_id = payment_intent_id
    db.commit()
    _mark_orders_paid(orders, db)


def _tell_seller_payment_needed(orders: list[GiftOrderModel], reason: str, db: Session) -> None:
    if not orders:
        return
    owner = db.get(UserModel, orders[0].owner_user_id)
    if owner is None:
        return
    send_seller_payment_needed(
        order_ids=[o.id for o in orders],
        seller_email=owner.email,
        recipient_names=[o.recipient_name for o in orders],
        reason=reason,
        url=order_url(orders[0].id) if len(orders) == 1 else _web_url("/orders"),
    )


def _charge_not_attempted(exc: stripe.error.StripeError) -> HTTPException:
    """Stripe didn't run the charge, so placing the order fails cleanly."""
    if isinstance(exc, stripe.error.RateLimitError):
        return HTTPException(
            status_code=503,
            detail="Payments are busy right now. Nothing was charged. Try again in a minute.",
        )
    return HTTPException(
        status_code=502,
        detail="We couldn't reach our payment processor. Nothing was charged. Try again shortly.",
    )


def charge_saved_card(
    orders: list[GiftOrderModel], user: UserModel, db: Session, *, context: str
) -> None:
    """Charge the seller's card on file once for ``orders``; success marks them paid.

    Raises SavedCardChargeFailed when there is no card or it can't be charged,
    and HTTPException when Stripe didn't run the charge. A failed charge is never
    retried automatically. When Stripe's answer is lost, or the payment is still
    processing, the orders keep their in-flight mark and settle_saved_card_charge
    settles them from the webhook.
    """
    if not user.stripe_default_payment_method_id:
        raise SavedCardChargeFailed("There is no card on file.")
    amount, currency = _expected_amount_for_orders(orders)
    try:
        customer_id = _ensure_stripe_customer(user, db)
    except stripe.error.StripeError as exc:
        logger.exception("Couldn't look up the Stripe customer for user_id=%s", user.id)
        raise _charge_not_attempted(exc) from exc
    # A replaced Stripe customer drops the card, which belonged to the old one.
    payment_method_id = user.stripe_default_payment_method_id
    if not payment_method_id:
        raise SavedCardChargeFailed("There is no card on file.")

    key = _charge_idempotency_key(orders, payment_method_id, amount, currency, context)
    order_ids = [o.id for o in orders]
    _start_charge(orders, key, db)
    try:
        # Stripe: Set up future payments > Charge the payment method later
        intent = stripe.PaymentIntent.create(
            amount=amount,
            currency=currency,
            customer=customer_id,
            payment_method=payment_method_id,
            off_session=True,
            confirm=True,
            metadata={
                "user_id": str(user.id),
                "payment": _SAVED_CARD_CHARGE,
                "charge_context": context,
                "saved_card_charge_key": key,
                **_order_ids_metadata(_CHARGED_ORDER_IDS, orders),
            },
            idempotency_key=key,
        )
    except stripe.error.CardError as exc:
        # A failed attempt returns 402 and leaves the PaymentIntent requires_payment_method.
        logger.warning("Card on file declined orders=%s code=%s", order_ids, exc.code)
        first_report = _settle_charge(orders, key, db, declined=True)
        raise SavedCardChargeFailed(_CARD_DECLINED, first_report=first_report) from exc
    except stripe.error.InvalidRequestError as exc:
        # For example, the card was detached in the Stripe Dashboard.
        logger.warning("Card on file can't be charged orders=%s code=%s", order_ids, exc.code)
        first_report = _settle_charge(orders, key, db, declined=True)
        raise SavedCardChargeFailed(
            "Your card on file can't be charged.", first_report=first_report
        ) from exc
    except (stripe.error.APIConnectionError, stripe.error.APIError):
        # Stripe: Error handling. The charge may or may not have happened, and the SDK
        # already retried with the same idempotency key. The orders stay marked until
        # payment_intent.succeeded or payment_intent.payment_failed arrives
        # (Payment status updates > Monitor a PaymentIntent with webhooks).
        logger.exception("Card on file charge outcome unknown orders=%s", order_ids)
        return
    except stripe.error.StripeError as exc:
        # Stripe: Error handling. Rate limit, authentication, permission and
        # idempotency errors mean Stripe didn't run the charge.
        logger.exception("Stripe didn't run the card on file charge orders=%s", order_ids)
        _settle_charge(orders, key, db)
        raise _charge_not_attempted(exc) from exc
    if _field(intent, "status") == "succeeded":
        _record_saved_card_payment(orders, intent["id"], key, db)
    else:
        # Payment status updates: a processing payment settles by webhook.
        logger.info("Card on file charge pending orders=%s status=%s", order_ids, intent["status"])


def settle_saved_card_charge(event_type: str, payment_intent: object, db: Session) -> None:
    """Settle a saved-card charge from its payment_intent webhook.

    Same outcome as the synchronous charge, through the same functions, so
    whichever arrives second changes nothing. PaymentIntents created by Checkout
    carry no saved-card marker; fulfill_checkout covers them.
    """
    metadata = _field(payment_intent, "metadata")
    if _field(metadata, "payment") != _SAVED_CARD_CHARGE:
        return
    orders = _orders_from_metadata(metadata, _CHARGED_ORDER_IDS, db)
    if not orders:
        return
    key = str(_field(metadata, "saved_card_charge_key"))
    if event_type == "payment_intent.succeeded":
        _record_saved_card_payment(orders, str(_field(payment_intent, "id")), key, db)
    elif _settle_charge(orders, key, db, declined=True):
        # At placement the seller is on the page, which opens Checkout for them.
        if _field(metadata, "charge_context") == _ADDRESS:
            _tell_seller_payment_needed(orders, _CARD_DECLINED, db)


def place_orders(
    orders: list[GiftOrderModel],
    user: UserModel,
    db: Session,
    *,
    origin: str | None,
) -> str | None:
    """Pay for newly placed orders. Every way of placing an order comes through here.

    With a card on file, address-known orders are charged now (a decline opens
    Checkout for them), then recipients waiting on an address are emailed; their
    orders are charged when the address arrives. Without a card, one Checkout
    covers every order. Returns the Checkout URL, or None when nothing more is
    needed from the seller. Raises HTTPException, having emailed no one, when the
    payment can't start.
    """
    if not user.stripe_default_payment_method_id:
        return create_checkout_session(orders, user, db, origin=origin)

    to_charge = [o for o in orders if _has_shipping_address(o)]
    checkout_url = None
    if to_charge:
        try:
            charge_saved_card(to_charge, user, db, context=_PLACEMENT)
        except SavedCardChargeFailed:
            # The seller is here, so Checkout takes another card and saves it.
            checkout_url = create_checkout_session(to_charge, user, db, origin=origin)
    for order in orders:
        if not _has_shipping_address(order):
            send_address_request_for_order(order, db)
    return checkout_url


def complete_checkout(
    order: GiftOrderModel, user: UserModel, db: Session, *, origin: str | None
) -> str | None:
    """The seller's Complete checkout on one unpaid order: it is placed again.

    With a card on file the order's earlier Checkout is closed, then the card is
    charged (or the recipient is asked for an address) as at placement. After a
    decline, or with no card, Checkout takes a card. Returns the Checkout URL, or
    None when nothing more is needed from the seller.
    """
    _check_payable([order], user)
    if order.saved_card_declined_at or not user.stripe_default_payment_method_id:
        return create_checkout_session([order], user, db, origin=origin)
    if _close_checkout(order, db):
        raise HTTPException(status_code=400, detail="This order is already paid.")
    return place_orders([order], user, db, origin=origin)


def order_payment_state(order: GiftOrderModel, owner: UserModel | None) -> str:
    """Where paying for the order stands, for the seller. Clients only render this.

    paid; confirming (a saved-card charge awaits Stripe); declined (the card on
    file was declined, so the seller pays in Checkout); awaiting_address (the
    recipient was asked for an address and the card on file is charged when it
    arrives); needs_checkout (the seller hasn't paid yet); canceled.
    """
    if order.status == "canceled" or order.payment_status == "canceled":
        return "canceled"
    if order.payment_status == "paid":
        return "paid"
    if order.saved_card_charge_started_at:
        return "confirming"
    if order.saved_card_declined_at:
        return "declined"
    if (
        order.status == "no_address"
        and not order.stripe_checkout_session_id
        and owner is not None
        and owner.stripe_default_payment_method_id
    ):
        return "awaiting_address"
    return "needs_checkout"


def charge_after_address(order: GiftOrderModel, db: Session) -> None:
    """Pay for an order whose recipient just gave a shipping address.

    The order leaves the Checkout it waited in (it was never a line item there)
    and is charged to the seller's card on file. If that fails, the seller gets
    one email linking to the order, where Complete checkout pays it.
    """
    order.stripe_checkout_session_id = None
    db.commit()
    owner = db.get(UserModel, order.owner_user_id)
    if owner is None or order.payment_status != "pending":
        return
    try:
        charge_saved_card([order], owner, db, context=_ADDRESS)
    except SavedCardChargeFailed as exc:
        if exc.first_report:
            _tell_seller_payment_needed([order], exc.message, db)
    except HTTPException:
        # Nothing was charged. The recipient still sees success.
        logger.exception("Couldn't charge the card on file for order_id=%s", order.id)
        _tell_seller_payment_needed([order], "Our payment processor didn't respond.", db)


def saved_card_summary(user: UserModel) -> dict[str, str | None] | None:
    """Brand and last 4 digits of the card on file, read from Stripe and never stored."""
    if not user.stripe_customer_id or not user.stripe_default_payment_method_id:
        return None
    ensure_stripe_configured()
    try:
        # Stripe: API reference > Retrieve a Customer's PaymentMethod
        payment_method = stripe.Customer.retrieve_payment_method(
            user.stripe_customer_id, user.stripe_default_payment_method_id
        )
    except stripe.error.StripeError as exc:
        logger.exception("Could not read the card on file for user_id=%s", user.id)
        raise HTTPException(
            status_code=502, detail="Unable to load your card. Try again shortly."
        ) from exc
    card = _field(payment_method, "card")
    if card is None:
        return {"brand": _field(payment_method, "type"), "last4": None}
    return {"brand": _field(card, "brand"), "last4": _field(card, "last4")}


def remove_saved_card(user: UserModel, db: Session) -> None:
    """Remove the card on file. The next order goes through Checkout again."""
    if not user.stripe_default_payment_method_id:
        return
    ensure_stripe_configured()
    try:
        _detach_payment_method(user.stripe_default_payment_method_id)
    except stripe.error.StripeError as exc:
        logger.exception("Could not remove the card on file for user_id=%s", user.id)
        raise HTTPException(
            status_code=502, detail="Unable to remove your card. Try again shortly."
        ) from exc
    user.stripe_default_payment_method_id = None
    db.commit()


def forget_card_after_brand_change(event_data: object, db: Session) -> None:
    """Stop charging a card whose brand the card account updater changed.

    ``event_data`` is a payment_method.automatically_updated event's data. A new
    brand needs a new cardholder agreement before merchant-initiated charges, so
    the card is forgotten and the seller is asked, once, to add it again.
    """
    payment_method = _field(event_data, "object")
    previous_brand = _field(_field(_field(event_data, "previous_attributes"), "card"), "brand")
    if previous_brand is None or previous_brand == _field(_field(payment_method, "card"), "brand"):
        return
    payment_method_id = _field(payment_method, "id")
    user = db.scalar(
        select(UserModel).where(UserModel.stripe_default_payment_method_id == payment_method_id)
    )
    if user is None:
        return
    claimed = db.execute(
        update(UserModel)
        .where(
            UserModel.id == user.id,
            UserModel.stripe_default_payment_method_id == payment_method_id,
        )
        .values(stripe_default_payment_method_id=None)
    ).rowcount
    db.commit()
    if claimed:
        send_seller_add_card_again(seller_email=user.email, profile_url=_web_url("/profile"))
