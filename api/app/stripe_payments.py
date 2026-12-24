"""Stripe Checkout for gift orders."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from hashlib import sha256
from urllib.parse import urlparse

import stripe
from fastapi import HTTPException
from sqlalchemy import case, or_, select, update
from sqlalchemy.orm import Session

from .config import GIFT_CATALOG, settings, stripe_price_for_gift
from .models import GiftOrderModel, ProspectModel, UserModel
from .order_email import (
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
    payment at once send the receipt and ops email only once.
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


def close_checkout_before_cancel(order: GiftOrderModel, db: Session) -> None:
    """Make sure an unpaid order can't still be paid for once it is canceled.

    Call before canceling. If the seller already paid, the charge is recorded as
    paid and stops the cancel, because we never refund automatically. A payment
    that is still processing stops it too. Raises HTTPException if Stripe can't
    confirm the checkout is closed.
    """
    session_id = order.stripe_checkout_session_id
    if order.payment_status != "pending" or order.status == "canceled" or not session_id:
        return
    if not _has_shipping_address(order):
        # An order waiting on its address is never a Checkout line item.
        return
    try:
        ensure_stripe_configured()
        try:
            stripe.checkout.Session.expire(session_id)
        except stripe.error.InvalidRequestError as exc:
            # Stripe only expires open sessions, so this one is finished, expired or gone.
            if exc.code == "resource_missing":
                return
            session = stripe.checkout.Session.retrieve(session_id)
        else:
            _replace_shared_checkout(session_id, order, db)
            return

        status = _field(session, "status")
        if status == "expired":
            return
        if status != "complete":
            raise HTTPException(
                status_code=502,
                detail="Unable to close the Stripe checkout for this order. Try again shortly.",
            )
        payment_status = _field(session, "payment_status")
        if payment_status == "paid":
            db.refresh(order)
            sync_order_payment_from_stripe(order, db)
            raise HTTPException(
                status_code=409,
                detail=(
                    "This order was already paid for, so it was not canceled. "
                    "No refund was made."
                ),
            )
        if payment_status == "unpaid":
            raise HTTPException(
                status_code=502,
                detail="The payment for this order is still processing. Try again shortly.",
            )
    except stripe.error.StripeError as exc:
        logger.exception(
            "Failed to close checkout for order_id=%s session=%s", order.id, session_id
        )
        raise HTTPException(
            status_code=502,
            detail="Unable to close the Stripe checkout for this order.",
        ) from exc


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


def assert_checkout_amount_matches_catalog(session: object, orders: list[GiftOrderModel]) -> None:
    """Reject fulfillment when the charged amount exceeds catalog prices.

    Promotion codes may reduce ``amount_total`` below the catalog sum; amounts
    above the catalog sum are treated as tampering and block fulfillment.
    """
    if not orders:
        return
    amount_total = _field(session, "amount_total")
    session_currency = _field(session, "currency")
    if amount_total is None:
        logger.warning(
            "Checkout session missing amount_total; refusing to fulfill session_id=%s",
            _field(session, "id"),
        )
        raise HTTPException(
            status_code=400,
            detail="Checkout session is missing amount_total; cannot verify payment.",
        )

    expected_total, expected_currency = _expected_amount_for_orders(orders)
    if session_currency and str(session_currency).lower() != expected_currency:
        logger.warning(
            "Checkout currency mismatch session=%s expected=%s got=%s",
            _field(session, "id"),
            expected_currency,
            session_currency,
        )
        raise HTTPException(status_code=400, detail="Checkout currency does not match catalog.")

    try:
        charged = int(amount_total)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid checkout amount_total.") from exc

    if charged < 0 or charged > expected_total:
        logger.warning(
            "Checkout amount mismatch session=%s charged=%s expected_max=%s orders=%s",
            _field(session, "id"),
            charged,
            expected_total,
            [o.id for o in orders],
        )
        raise HTTPException(
            status_code=400,
            detail="Checkout amount does not match gift catalog prices.",
        )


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


def fulfill_checkout(session_id: str, db: Session) -> None:
    """Fulfill a completed Checkout Session. Safe to call repeatedly or concurrently.

    The webhook and the order page both call this. Address-known orders were the
    session's line items and are marked paid; orders waiting on an address get
    their address request. The card Checkout saved becomes the seller's card on file.
    Paid orders, sent address requests and the saved card record fulfillment.
    """
    ensure_stripe_configured()
    # Stripe: Fulfill orders > Create a fulfillment function
    # (expanding the intents: Set up future payments > Retrieve the SetupIntent)
    session = stripe.checkout.Session.retrieve(
        session_id,
        expand=["setup_intent.payment_method", "payment_intent.payment_method"],
    )
    # An open setup-mode session already reports no_payment_required, so check status too.
    if _field(session, "status") != "complete" or _field(session, "payment_status") == "unpaid":
        return

    orders = _orders_sharing_checkout_session(session_id, db)
    paid = (
        [order for order in orders if _has_shipping_address(order)]
        if _field(session, "mode") == "payment"
        else []
    )
    waiting = [order for order in orders if not _has_shipping_address(order)]
    try:
        assert_checkout_amount_matches_catalog(session, paid)
    except HTTPException:
        logger.exception("Refusing to fulfill checkout session_id=%s: amount mismatch", session_id)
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


# Marks the PaymentIntents charge_saved_card creates, so their webhooks can be told
# apart from the PaymentIntents Checkout creates.
_SAVED_CARD_CHARGE = "saved_card"


def _order_ids_key(index: int) -> str:
    return "gift_order_ids" if index == 1 else f"gift_order_ids_{index}"


def _payment_metadata(
    orders: list[GiftOrderModel], user: UserModel, **extra: str
) -> dict[str, str]:
    """Metadata naming the seller and every order a Checkout or charge covers.

    Stripe metadata values max out at 500 characters, so a long id list continues
    in gift_order_ids_2, gift_order_ids_3 and so on.
    """
    metadata = {"user_id": str(user.id), **extra}
    chunks: list[str] = []
    for order in orders:
        order_id = str(order.id)
        if chunks and len(chunks[-1]) + 1 + len(order_id) <= 500:
            chunks[-1] += f",{order_id}"
        else:
            chunks.append(order_id)
    for index, chunk in enumerate(chunks, start=1):
        metadata[_order_ids_key(index)] = chunk
    return metadata


def _order_ids_from_metadata(metadata: object) -> list[int]:
    order_ids: list[int] = []
    index = 1
    while chunk := _field(metadata, _order_ids_key(index)):
        order_ids.extend(int(order_id) for order_id in str(chunk).split(","))
        index += 1
    return order_ids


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
    card. Every order shares the session, so fulfillment emails waiting recipients.
    """
    for order in orders:
        if order.owner_user_id != user.id:
            raise HTTPException(status_code=404, detail="Order not found.")
        if order.payment_status == "paid":
            raise HTTPException(status_code=400, detail="This order is already paid.")
        if order.status not in _CHECKOUT_STATUSES:
            raise HTTPException(status_code=400, detail="This order cannot be paid.")

    ensure_stripe_configured()

    # Reuse when every order already points at the same still-open session.
    session_ids = {o.stripe_checkout_session_id for o in orders}
    if len(session_ids) == 1 and None not in session_ids:
        reusable_url = _reuse_open_checkout_session(orders[0])
        if reusable_url:
            return reusable_url

    paid = [o for o in orders if _has_shipping_address(o)]
    success_url, cancel_url = _checkout_return_urls(origin, return_path)
    terms_url = _web_url("/terms#saved-card")
    session_params: dict = {
        "customer": _ensure_stripe_customer(user, db),
        "success_url": success_url,
        "cancel_url": cancel_url,
        "metadata": _payment_metadata(orders, user),
        # Stripe: Extend checkout with custom components > Customize text and policies
        # (adds a link to our terms; Stripe's payment method reuse agreement still shows)
        "custom_text": {
            "submit": {"message": SAVED_CARD_TERMS_MESSAGE.format(terms_url=terms_url)}
        },
    }
    if paid:
        for order in paid:
            order.stripe_price_id = resolve_stripe_price_id(order.gift_id)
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

    for order in orders:
        order.stripe_checkout_session_id = session["id"]
    db.commit()
    return session["url"]


_CARD_DECLINED = "Your card on file was declined."


class SavedCardChargeFailed(Exception):
    """The card on file couldn't pay. ``message`` is safe to show the seller.

    ``first_report`` is False when the payment_intent.payment_failed webhook
    already reported this decline, so the seller isn't told twice.
    """

    def __init__(self, message: str, *, first_report: bool = True) -> None:
        super().__init__(message)
        self.message = message
        self.first_report = first_report


def _charge_idempotency_key(orders: list[GiftOrderModel], payment_method_id: str) -> str:
    # Stripe: API reference > Idempotent requests. One key names one request: these
    # orders charged to this card. Reusing a key with other parameters errors, so a
    # new card gets a new key.
    order_ids = ",".join(str(order_id) for order_id in sorted(o.id for o in orders))
    request = f"{order_ids}:{payment_method_id}"
    return f"saved-card-charge-{sha256(request.encode()).hexdigest()}"


def _record_saved_card_payment(
    orders: list[GiftOrderModel], payment_intent_id: str, db: Session
) -> None:
    """Mark the orders a succeeded saved-card PaymentIntent paid for as paid.

    The charge and its payment_intent.succeeded webhook both call this;
    mark_order_paid's claim makes the second call a no-op.
    """
    for order in orders:
        order.stripe_payment_intent_id = payment_intent_id
    db.commit()
    _mark_orders_paid(orders, db)


def _record_declined_charge(
    orders: list[GiftOrderModel], payment_intent_id: str | None, db: Session
) -> bool:
    """Record a declined saved-card PaymentIntent on its unpaid orders.

    The charge and its payment_intent.payment_failed webhook both call this. True
    only for the first of them, so the seller hears about the decline once.
    """
    if payment_intent_id is None:
        return True
    claimed = db.execute(
        update(GiftOrderModel)
        .where(
            GiftOrderModel.id.in_([o.id for o in orders]),
            GiftOrderModel.payment_status == "pending",
            or_(
                GiftOrderModel.stripe_payment_intent_id.is_(None),
                GiftOrderModel.stripe_payment_intent_id != payment_intent_id,
            ),
        )
        .values(stripe_payment_intent_id=payment_intent_id)
    ).rowcount
    db.commit()
    for order in orders:
        db.refresh(order)
    return bool(claimed)


def _tell_seller_payment_needed(orders: list[GiftOrderModel], reason: str, db: Session) -> None:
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


def charge_saved_card(orders: list[GiftOrderModel], user: UserModel, db: Session) -> None:
    """Charge the seller's card on file once for ``orders``; success marks them paid.

    Raises SavedCardChargeFailed when there is no card or it can't be charged. A
    failed charge is never retried automatically; the seller pays in Checkout. When
    Stripe's answer is lost, or the payment is still processing, the orders stay
    pending and settle_saved_card_charge settles them from the webhook.
    """
    amount, currency = _expected_amount_for_orders(orders)
    customer_id = _ensure_stripe_customer(user, db)
    payment_method_id = user.stripe_default_payment_method_id
    if not payment_method_id:
        raise SavedCardChargeFailed("There is no card on file.")
    order_ids = [o.id for o in orders]
    try:
        # Stripe: Set up future payments > Charge the payment method later
        intent = stripe.PaymentIntent.create(
            amount=amount,
            currency=currency,
            customer=customer_id,
            payment_method=payment_method_id,
            off_session=True,
            confirm=True,
            metadata=_payment_metadata(orders, user, payment=_SAVED_CARD_CHARGE),
            idempotency_key=_charge_idempotency_key(orders, payment_method_id),
        )
    except stripe.error.CardError as exc:
        # A failed attempt returns 402 and leaves the PaymentIntent requires_payment_method.
        logger.warning("Card on file declined orders=%s code=%s", order_ids, exc.code)
        payment_intent_id = _field(_field(exc.error, "payment_intent"), "id")
        first_report = _record_declined_charge(orders, payment_intent_id, db)
        raise SavedCardChargeFailed(_CARD_DECLINED, first_report=first_report) from exc
    except stripe.error.InvalidRequestError as exc:
        # For example, the card was detached in the Stripe Dashboard.
        logger.warning("Card on file can't be charged orders=%s code=%s", order_ids, exc.code)
        raise SavedCardChargeFailed("Your card on file can't be charged.") from exc
    except (stripe.error.APIConnectionError, stripe.error.APIError):
        # Stripe: Error handling. The charge may or may not have happened, and the SDK
        # already retried with the same idempotency key. The orders stay pending until
        # payment_intent.succeeded or payment_intent.payment_failed arrives
        # (Payment status updates > Monitor a PaymentIntent with webhooks).
        logger.exception("Card on file charge outcome unknown orders=%s", order_ids)
        return
    if _field(intent, "status") == "succeeded":
        _record_saved_card_payment(orders, intent["id"], db)
    else:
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
    orders = list(
        db.scalars(
            select(GiftOrderModel)
            .where(
                GiftOrderModel.id.in_(_order_ids_from_metadata(metadata)),
                GiftOrderModel.owner_user_id == int(str(_field(metadata, "user_id"))),
            )
            .order_by(GiftOrderModel.id)
        )
    )
    if not orders:
        return
    payment_intent_id = str(_field(payment_intent, "id"))
    if event_type == "payment_intent.succeeded":
        _record_saved_card_payment(orders, payment_intent_id, db)
    elif _record_declined_charge(orders, payment_intent_id, db):
        _tell_seller_payment_needed(orders, _CARD_DECLINED, db)


def place_orders(
    orders: list[GiftOrderModel],
    user: UserModel,
    db: Session,
    *,
    origin: str | None,
) -> str | None:
    """Pay for newly placed orders. Every way of placing an order comes through here.

    With a card on file, address-known orders are charged now and recipients
    waiting on an address are emailed now; their orders are charged when the
    address arrives. Without one, a single Checkout covers every order. Returns
    the Checkout URL, or None when nothing more is needed from the seller.
    """
    if not user.stripe_default_payment_method_id:
        return create_checkout_session(orders, user, db, origin=origin)

    for order in orders:
        if not _has_shipping_address(order):
            send_address_request_for_order(order, db)
    to_charge = [o for o in orders if _has_shipping_address(o)]
    if not to_charge:
        return None
    try:
        charge_saved_card(to_charge, user, db)
    except SavedCardChargeFailed:
        # The seller is here, so Checkout takes another card and saves it.
        return create_checkout_session(to_charge, user, db, origin=origin)
    return None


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
        charge_saved_card([order], owner, db)
    except SavedCardChargeFailed as exc:
        if exc.first_report:
            _tell_seller_payment_needed([order], exc.message, db)
    except (HTTPException, stripe.error.StripeError):
        # Stripe isn't configured or rejected our own request (for example, our key).
        # The recipient still sees success; the order stays pending for an admin.
        logger.exception("Charging the card on file failed for order_id=%s", order.id)


def saved_card_summary(user: UserModel) -> dict[str, str | None] | None:
    """Brand and last 4 digits of the card on file (not card data under PCI DSS)."""
    if not user.stripe_customer_id or not user.stripe_default_payment_method_id:
        return None
    try:
        ensure_stripe_configured()
        # Stripe: API reference > Retrieve a Customer's PaymentMethod
        payment_method = stripe.Customer.retrieve_payment_method(
            user.stripe_customer_id, user.stripe_default_payment_method_id
        )
    except (HTTPException, stripe.error.StripeError):
        logger.exception("Could not read the card on file for user_id=%s", user.id)
        return None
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
