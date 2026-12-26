"""Stripe Checkout for gift orders."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from secrets import token_urlsafe
from urllib.parse import urlparse

import stripe
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import GIFT_CATALOG, settings, stripe_price_for_gift
from .db import SessionLocal
from .models import GiftOrderModel, ProspectModel, UserModel
from .order_email import (
    send_orderer_receipt,
    send_recipient_address_request,
    send_seller_payment_due,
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


def _address_form_url(token: str) -> str:
    return f"{settings.web_base_url.rstrip('/')}/ship/{token}"


def pay_url(order: GiftOrderModel) -> str:
    """Our link to the order's Checkout, for emails and AI tools (see open_pay_link)."""
    return f"{settings.web_base_url.rstrip('/')}/pay/{order.pay_token}"


def _redeem_page_url() -> str:
    return f"{settings.web_base_url.rstrip('/')}/redeem"


def _gift_label(gift_id: str) -> str:
    for item in GIFT_CATALOG:
        if str(item["id"]) == gift_id:
            count = int(item["cookie_count"])
            return "1 cookie" if count == 1 else f"{count} cookies"
    return gift_id


def mark_order_paid(
    order: GiftOrderModel,
    db: Session,
    *,
    notify_ops: bool = True,
) -> GiftOrderModel:
    if order.payment_status == "paid":
        return order

    already_queued = order.status in {"queued", "ordered", "shipped", "delivered"}
    order.payment_status = "paid"
    if order.status not in {"queued", "ordered", "shipped", "delivered", "canceled"}:
        order.status = "queued"
    db.add(order)
    db.commit()
    db.refresh(order)

    prospect = db.get(ProspectModel, order.prospect_id)
    owner = db.get(UserModel, order.owner_user_id)
    if owner:
        send_orderer_receipt(
            order_id=order.id,
            orderer_email=owner.email,
            gift_label=_gift_label(order.gift_id),
            recipient_name=order.recipient_name,
            shipping_address=order.shipping_address,
            order_url=f"{settings.web_base_url.rstrip('/')}/orders/{order.id}",
        )
    if prospect and owner and not already_queued and notify_ops:
        # Payment is done; hand off to fulfillment (email today, bakery API later).
        from .fulfillment import dispatch_queued_fulfillment

        dispatch_queued_fulfillment(order, prospect=prospect, owner=owner, db=db)
    return order


def send_address_request_for_order(order: GiftOrderModel, db: Session) -> GiftOrderModel:
    """Email the recipient an address-request link (once)."""
    if (
        not order.address_request_token
        or not order.redeem_code
        or not order.recipient_email
        or order.address_request_sent_at is not None
    ):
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
    order.address_request_sent_at = datetime.now(UTC)
    db.add(order)
    db.commit()
    db.refresh(order)
    return order


def send_address_requests(order_ids: list[int]) -> None:
    """Email the recipients of a CSV import. Runs after the response is sent."""
    with SessionLocal() as db:
        for index, order_id in enumerate(order_ids):
            if index:
                # Stay under Resend's per-second limit; a refused email is not retried.
                time.sleep(0.5)
            order = db.get(GiftOrderModel, order_id)
            if order is not None:
                send_address_request_for_order(order, db)


def request_payment_for_order(order: GiftOrderModel, db: Session) -> None:
    """The recipient's address arrived: email the seller a link to pay.

    No Checkout is created here. It would expire within 24 hours, so the link
    starts one when the seller opens it.
    """
    if order.pay_token is None:
        order.pay_token = token_urlsafe(32)
        db.commit()
    owner = db.get(UserModel, order.owner_user_id)
    if owner is None:
        return
    send_seller_payment_due(
        order_id=order.id,
        seller_email=owner.email,
        recipient_name=order.recipient_name,
        gift_label=_gift_label(order.gift_id),
        pay_url=pay_url(order),
        order_url=f"{settings.web_base_url.rstrip('/')}/orders/{order.id}",
    )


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
        and o.status == "pending_payment"
    ]
    owner = db.get(UserModel, canceled.owner_user_id)
    if not others or owner is None:
        return
    try:
        create_checkout_session_for_orders(others, owner, db, pay_token=canceled.pay_token)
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


def _orders_from_checkout_metadata(session: object, db: Session) -> list[GiftOrderModel]:
    """Resolve orders from Checkout metadata when session-id lookup finds none."""
    metadata = _field(session, "metadata", {}) or {}
    order_ids: list[int] = []
    multi = _field(metadata, "gift_order_ids")
    if multi:
        for part in str(multi).split(","):
            part = part.strip()
            if part.isdigit():
                order_ids.append(int(part))
    single = _field(metadata, "gift_order_id")
    if single:
        try:
            oid = int(str(single))
        except ValueError:
            oid = None
        if oid is not None and oid not in order_ids:
            order_ids.append(oid)

    orders: list[GiftOrderModel] = []
    for order_id in order_ids:
        order = db.get(GiftOrderModel, order_id)
        if order:
            orders.append(order)
    return orders


def sync_order_payment_from_stripe(order: GiftOrderModel, db: Session) -> GiftOrderModel:
    if order.payment_status == "paid" or not order.stripe_checkout_session_id:
        return order

    ensure_stripe_configured()
    session = stripe.checkout.Session.retrieve(order.stripe_checkout_session_id)
    if _field(session, "payment_status") != "paid":
        return order

    # Batch checkouts share one session — mark every linked order paid.
    siblings = _orders_sharing_checkout_session(order.stripe_checkout_session_id, db)
    targets = siblings or [order]
    try:
        assert_checkout_amount_matches_catalog(session, targets)
    except HTTPException:
        logger.exception(
            "Refusing to sync paid status for session_id=%s due to amount mismatch",
            order.stripe_checkout_session_id,
        )
        return order
    for sibling in targets:
        mark_order_paid(sibling, db)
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


def orders_list_return_urls(origin: str | None = None) -> tuple[str, str]:
    """Stay signed in on the orders list after Checkout succeeds or is canceled."""
    base = checkout_return_base(origin)
    return (
        f"{base}/orders?payment=success",
        f"{base}/orders?payment=cancel",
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


def _pay_token_for(orders: list[GiftOrderModel], db: Session) -> str:
    """The orders' pay token, or a new one if they don't have one to themselves.

    An order that gets its own Checkout after a batch must leave the batch's link.
    Otherwise that link would open a second Checkout for it.
    """
    tokens = {order.pay_token for order in orders}
    token = tokens.pop() if len(tokens) == 1 else None
    if token is None:
        return token_urlsafe(32)
    shared = db.scalar(
        select(GiftOrderModel.id)
        .where(
            GiftOrderModel.pay_token == token,
            GiftOrderModel.id.not_in([order.id for order in orders]),
            GiftOrderModel.payment_status == "pending",
            GiftOrderModel.status == "pending_payment",
        )
        .limit(1)
    )
    return token if shared is None else token_urlsafe(32)


def create_checkout_session_for_orders(
    orders: list[GiftOrderModel],
    current_user: UserModel,
    db: Session,
    *,
    origin: str | None = None,
    pay_token: str | None = None,
) -> str:
    """One Checkout Session covering one or more known-address orders.

    CSV import passes every row that already has a shipping address, so the
    buyer enters their card once. ``pay_token`` keeps an existing /pay link
    pointing at these orders.
    """
    if not orders:
        raise HTTPException(status_code=400, detail="No orders to check out.")

    for order in orders:
        if order.payment_status == "paid":
            raise HTTPException(status_code=400, detail="This order is already paid.")
        if not (order.shipping_address or "").strip():
            raise HTTPException(
                status_code=400,
                detail="Waiting for the recipient to submit a shipping address before payment.",
            )
        if order.status not in {"pending_payment"}:
            raise HTTPException(status_code=400, detail="This order cannot be paid.")
        if order.owner_user_id != current_user.id:
            raise HTTPException(status_code=404, detail="Order not found.")

    ensure_stripe_configured()

    # Reuse when every order already points at the same still-open session.
    shared_session_ids = {o.stripe_checkout_session_id for o in orders}
    if len(shared_session_ids) == 1:
        shared_id = next(iter(shared_session_ids))
        if shared_id:
            reusable_url = _reuse_open_checkout_session(orders[0])
            if reusable_url:
                return reusable_url

    line_items: list[dict] = []
    for order in orders:
        price_id = resolve_stripe_price_id(order.gift_id)
        order.stripe_price_id = price_id
        line_items.append({"price": price_id, "quantity": 1})

    customer_id = _ensure_stripe_customer(current_user, db)
    order_ids = ",".join(str(o.id) for o in orders)
    # Stripe metadata values max out at 500 chars; session-id lookup is the
    # primary fulfill path, so truncate ids in metadata if the batch is huge.
    metadata_ids = order_ids if len(order_ids) <= 500 else order_ids[:497] + "..."

    success_url, cancel_url = orders_list_return_urls(origin)

    session_params: dict = {
        "mode": "payment",
        "line_items": line_items,
        "success_url": success_url,
        "cancel_url": cancel_url,
        "metadata": {
            "gift_order_id": str(orders[0].id),
            "gift_order_ids": metadata_ids,
            "user_id": str(current_user.id),
        },
        "customer": customer_id,
        "allow_promotion_codes": True,
    }

    session = stripe.checkout.Session.create(**session_params)
    session_id = session["id"]
    pay_token = pay_token or _pay_token_for(orders, db)
    for order in orders:
        order.stripe_checkout_session_id = session_id
        order.pay_token = pay_token
        db.add(order)
    db.commit()
    for order in orders:
        db.refresh(order)
    return session["url"]


def open_pay_link(token: str, db: Session, *, origin: str | None) -> tuple[str, str | None]:
    """Where a /pay link leads: the orders' payment state, and a Checkout URL to pay at.

    The URL is None when there is nothing to pay. Opening the link only ever
    opens a Checkout, because email scanners open links too. It reuses the orders'
    open Checkout and starts a new one only once that has expired.
    """
    orders = _orders_with_pay_token(token, db)
    if not orders:
        raise HTTPException(status_code=404, detail="This payment link is invalid.")

    ensure_stripe_configured()
    session_ids = {
        o.stripe_checkout_session_id
        for o in orders
        if o.stripe_checkout_session_id and _payment_state(o) == "needs_checkout"
    }
    completed: set[str] = set()
    try:
        for session_id in session_ids:
            session = stripe.checkout.Session.retrieve(session_id)
            if _field(session, "status") == "complete":
                completed.add(session_id)
                fulfill_order_from_checkout_session(session, db)

        owner = db.get(UserModel, orders[0].owner_user_id)
        if any(_payment_state(o) == "needs_checkout" for o in orders):
            # Saving a new customer commits, which would release the lock below.
            _ensure_stripe_customer(owner, db)

        # Locked until create_checkout_session_for_orders commits, so two opens at
        # once can't each start a Checkout. The second waits, then reuses the first's.
        orders = _orders_with_pay_token(token, db, lock=True)
        due = [o for o in orders if _payment_state(o) == "needs_checkout"]
        if any(o.stripe_checkout_session_id in completed for o in due):
            # Checkout was completed but its payment hasn't settled. Don't take another.
            return "confirming", None
        if due:
            # An order that left the batch's Checkout is paid from its order page.
            in_checkout = [o for o in due if o.stripe_checkout_session_id] or due
            url = create_checkout_session_for_orders(
                in_checkout, owner, db, origin=origin, pay_token=token
            )
            return "needs_checkout", url
    except stripe.error.StripeError as exc:
        logger.exception("Couldn't open the Checkout behind a pay link")
        raise HTTPException(
            status_code=502, detail="Unable to open checkout. Try again shortly."
        ) from exc

    states = {_payment_state(o) for o in orders}
    for state in ("awaiting_address", "paid"):
        if state in states:
            return state, None
    return "canceled", None


def _payment_state(order: GiftOrderModel) -> str:
    if order.payment_status == "paid":
        return "paid"
    if order.status == "canceled":
        return "canceled"
    if order.status == "no_address":
        return "awaiting_address"
    return "needs_checkout"


def _orders_with_pay_token(
    token: str, db: Session, *, lock: bool = False
) -> list[GiftOrderModel]:
    query = (
        select(GiftOrderModel).where(GiftOrderModel.pay_token == token).order_by(GiftOrderModel.id)
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return list(db.scalars(query))


def fulfill_order_from_checkout_session(session: dict, db: Session) -> None:
    if _field(session, "mode") != "payment":
        return

    session_id = _field(session, "id")
    orders = _orders_sharing_checkout_session(
        session_id if isinstance(session_id, str) else None, db
    )
    if not orders:
        orders = _orders_from_checkout_metadata(session, db)
    if not orders:
        return

    if isinstance(session_id, str) and session_id:
        for order in orders:
            order.stripe_checkout_session_id = session_id
            db.add(order)
        db.commit()
        for order in orders:
            db.refresh(order)

    try:
        assert_checkout_amount_matches_catalog(session, orders)
    except HTTPException:
        logger.exception(
            "Refusing to fulfill checkout session_id=%s due to amount mismatch",
            session_id,
        )
        return

    if _field(session, "payment_status") != "paid":
        # Defense in depth: do not queue fulfillment on incomplete payment.
        return

    # CSV / multi-order Checkout: one ops email listing every address instead
    # of one email per line item.
    batch_notify = len(orders) > 1
    paid_for_ops: list[tuple[GiftOrderModel, ProspectModel]] = []
    owner_for_batch: UserModel | None = None

    for order in orders:
        already_queued = order.status in {"queued", "ordered", "shipped", "delivered"}
        mark_order_paid(order, db, notify_ops=not batch_notify)
        if batch_notify and not already_queued:
            prospect = db.get(ProspectModel, order.prospect_id)
            owner = db.get(UserModel, order.owner_user_id)
            if prospect is not None and owner is not None:
                owner_for_batch = owner
                paid_for_ops.append((order, prospect))

    if batch_notify and paid_for_ops and owner_for_batch is not None:
        from .fulfillment import dispatch_queued_fulfillment_batch

        dispatch_queued_fulfillment_batch(
            paid_for_ops, owner=owner_for_batch, db=db
        )
