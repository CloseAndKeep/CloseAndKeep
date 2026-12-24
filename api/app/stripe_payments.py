"""Stripe Checkout, SetupIntent, and off-session charges for gift orders."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from urllib.parse import urlparse

import stripe
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import GIFT_CATALOG, settings, stripe_price_for_gift
from .models import GiftOrderModel, ProspectModel, UserModel
from .order_email import (
    send_monthly_billing_receipt,
    send_monthly_charge_failed,
    send_orderer_receipt,
    send_recipient_address_request,
    send_seller_address_hold_expired,
    send_spending_limit_reached,
)

logger = logging.getLogger(__name__)

BILLING_MODE_PER_ORDER = "per_order"
BILLING_MODE_MONTHLY = "monthly"
AUTO_ORDER_GIFT_IDS = frozenset({"cookies-4", "cookies-12"})


def current_billing_period(now: datetime | None = None) -> str:
    """Return YYYY-MM for grouping monthly owed orders."""
    stamp = now or datetime.now(UTC)
    return stamp.strftime("%Y-%m")


def user_uses_monthly_billing(user: UserModel) -> bool:
    return (user.billing_mode or BILLING_MODE_PER_ORDER) == BILLING_MODE_MONTHLY


def user_has_saved_payment_method(user: UserModel) -> bool:
    return bool((user.stripe_default_payment_method_id or "").strip())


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


def _redeem_page_url() -> str:
    return f"{settings.web_base_url.rstrip('/')}/redeem"


def _gift_label(gift_id: str) -> str:
    for item in GIFT_CATALOG:
        if str(item["id"]) == gift_id:
            count = int(item["cookie_count"])
            return "1 cookie" if count == 1 else f"{count} cookies"
    return gift_id


def _payment_intent_id_from_session(session: object) -> str | None:
    pi = _field(session, "payment_intent")
    if isinstance(pi, str) and pi:
        return pi
    if pi is not None:
        pi_id = _field(pi, "id")
        if isinstance(pi_id, str) and pi_id:
            return pi_id
    return None


def _session_defers_capture(session: object, order: GiftOrderModel) -> bool:
    """True when this checkout only authorized funds (manual capture)."""
    metadata = _field(session, "metadata", {}) or {}
    if _field(metadata, "defer_capture") == "true":
        return True
    # Fallback: address-request / redeem orders always use authorize-then-capture.
    return (
        order.status == "no_address"
        and not (order.shipping_address or "").strip()
        and bool(order.address_request_token or order.redeem_code)
    )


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
    """Email the recipient an address-request link (once) for authorize or monthly owed."""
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


def queue_owed_order_for_fulfillment(
    order: GiftOrderModel,
    db: Session,
    *,
    notify_ops: bool = True,
) -> GiftOrderModel:
    """Move a monthly owed order to queued and notify ops (payment stays owed)."""
    if order.payment_status != "owed":
        raise HTTPException(status_code=400, detail="Order is not on monthly billing.")
    if not (order.shipping_address or "").strip():
        raise HTTPException(
            status_code=400,
            detail="A shipping address is required before queuing fulfillment.",
        )

    already_notified = order.status in {"queued", "ordered", "shipped", "delivered"}
    order.status = "queued"
    if not order.billing_period:
        order.billing_period = current_billing_period()
    if not order.stripe_price_id:
        order.stripe_price_id = resolve_stripe_price_id(order.gift_id)
    db.add(order)
    db.commit()
    db.refresh(order)

    if already_notified:
        return order

    prospect = db.get(ProspectModel, order.prospect_id)
    owner = db.get(UserModel, order.owner_user_id)
    if prospect and owner and notify_ops:
        from .fulfillment import dispatch_queued_fulfillment

        dispatch_queued_fulfillment(order, prospect=prospect, owner=owner, db=db)
    return order


def _gift_unit_amounts_cents(gift_ids: list[str]) -> tuple[int, str]:
    """Sum catalog unit amounts for gift ids. Returns (cents, currency)."""
    if not gift_ids:
        return 0, "usd"
    ensure_stripe_configured()
    total = 0
    currency: str | None = None
    for gift_id in gift_ids:
        price_id = resolve_stripe_price_id(gift_id)
        try:
            unit_amount, price_currency = _price_amount(price_id)
        except Exception as exc:
            logger.exception("Price lookup failed for gift_id=%s", gift_id)
            raise HTTPException(
                status_code=502,
                detail="Unable to verify gift price against the catalog.",
            ) from exc
        if unit_amount is None or not price_currency:
            raise HTTPException(
                status_code=502,
                detail="Unable to verify gift price against the catalog.",
            )
        if currency is None:
            currency = str(price_currency).lower()
        elif str(price_currency).lower() != currency:
            raise HTTPException(
                status_code=400,
                detail="Checkout currency mismatch across gift catalog prices.",
            )
        total += int(unit_amount)
    return total, currency or "usd"


def clear_spending_limit_notification(user: UserModel, db: Session) -> None:
    if user.spending_limit_notified_at is None:
        return
    user.spending_limit_notified_at = None
    db.add(user)
    db.commit()
    db.refresh(user)


def assert_spending_limit_allows(
    user: UserModel,
    db: Session,
    *,
    additional_gift_ids: list[str],
    blocked_recipient_names: list[str] | None = None,
) -> None:
    """Block when open owed balance + new gifts would exceed the user's max spending limit.

    Emails the user once when the limit is hit until they pay down or change the limit.
    """
    limit = user.max_spending_cents
    if limit is None or limit <= 0:
        return

    additional_cents, currency = _gift_unit_amounts_cents(additional_gift_ids)
    balance_cents, balance_currency, _count = monthly_balance_for_user(user.id, db)
    if balance_currency and currency and balance_currency != currency and balance_cents > 0:
        raise HTTPException(
            status_code=400,
            detail="Checkout currency mismatch across gift catalog prices.",
        )
    projected = balance_cents + additional_cents
    if projected <= limit:
        if user.spending_limit_notified_at is not None and balance_cents < limit:
            clear_spending_limit_notification(user, db)
        return

    if user.spending_limit_notified_at is None:
        send_spending_limit_reached(
            orderer_email=user.email,
            limit_cents=limit,
            balance_cents=max(balance_cents, projected),
            currency=currency or balance_currency or "usd",
            profile_url=_profile_billing_url(),
            blocked_recipient_names=blocked_recipient_names,
        )
        user.spending_limit_notified_at = datetime.now(UTC)
        db.add(user)
        db.commit()
        db.refresh(user)

    raise HTTPException(
        status_code=402,
        detail=(
            "Max spending limit reached. Log in to pay your balance or raise "
            "the limit on your profile."
        ),
    )


def prepare_monthly_owed_order(
    order: GiftOrderModel,
    db: Session,
    *,
    notify_ops: bool = True,
) -> GiftOrderModel:
    """Stamp an order as monthly owed and send the address request when needed."""
    owner = db.get(UserModel, order.owner_user_id)
    if owner is not None:
        assert_spending_limit_allows(
            owner,
            db,
            additional_gift_ids=[order.gift_id],
            blocked_recipient_names=[order.recipient_name],
        )

    order.payment_status = "owed"
    order.billing_period = order.billing_period or current_billing_period()
    order.stripe_price_id = order.stripe_price_id or resolve_stripe_price_id(order.gift_id)
    db.add(order)
    db.commit()
    db.refresh(order)

    if order.status == "no_address" and not (order.shipping_address or "").strip():
        order = send_address_request_for_order(order, db)
        if notify_ops and owner is not None:
            prospect = db.get(ProspectModel, order.prospect_id)
            if prospect is not None:
                from .fulfillment import dispatch_queued_fulfillment

                dispatch_queued_fulfillment(
                    order, prospect=prospect, owner=owner, db=db
                )
        return order

    if (order.shipping_address or "").strip():
        return queue_owed_order_for_fulfillment(
            order, db, notify_ops=notify_ops
        )
    return order


def mark_order_authorized(
    order: GiftOrderModel,
    db: Session,
    *,
    payment_intent_id: str | None = None,
    notify_ops: bool = True,
) -> GiftOrderModel:
    """Record a successful card authorization (funds held, not captured yet)."""
    if order.payment_status == "paid":
        return order
    # Stripe keeps the Checkout Session "complete" after a hold is released, so a page
    # view or repeated webhook can land here for a canceled order. Don't bring it back.
    if "canceled" in {order.status, order.payment_status}:
        if payment_intent_id and payment_intent_id != order.stripe_payment_intent_id:
            logger.warning(
                "Checkout completed for canceled order_id=%s; hold not recorded pi=%s",
                order.id,
                payment_intent_id,
            )
        return order

    already_authorized = order.payment_status == "authorized"
    if payment_intent_id:
        order.stripe_payment_intent_id = payment_intent_id
    order.payment_status = "authorized"
    # Stay on no_address until the recipient submits a ship-to.
    if order.status != "no_address" and not (order.shipping_address or "").strip():
        order.status = "no_address"
    db.add(order)
    db.commit()
    db.refresh(order)

    # Email the recipient only after authorization succeeds (and only once).
    order = send_address_request_for_order(order, db)

    # Ops still needs a heads-up when money is held but we have no address yet.
    if notify_ops and not already_authorized:
        prospect = db.get(ProspectModel, order.prospect_id)
        owner = db.get(UserModel, order.owner_user_id)
        if prospect is not None and owner is not None:
            from .fulfillment import dispatch_queued_fulfillment

            dispatch_queued_fulfillment(
                order, prospect=prospect, owner=owner, db=db
            )
    return order


def capture_authorized_order(order: GiftOrderModel, db: Session) -> GiftOrderModel:
    """Capture a previously authorized PaymentIntent and queue the order."""
    if order.payment_status == "paid":
        return order
    if order.payment_status != "authorized":
        raise HTTPException(
            status_code=400,
            detail="Payment has not been authorized for this order yet.",
        )
    if not (order.shipping_address or "").strip():
        raise HTTPException(
            status_code=400,
            detail="A shipping address is required before capturing payment.",
        )

    ensure_stripe_configured()

    pi_id = order.stripe_payment_intent_id
    if not pi_id and order.stripe_checkout_session_id:
        session = stripe.checkout.Session.retrieve(order.stripe_checkout_session_id)
        pi_id = _payment_intent_id_from_session(session)
        if pi_id:
            order.stripe_payment_intent_id = pi_id
            db.add(order)
            db.commit()

    if not pi_id:
        raise HTTPException(
            status_code=503,
            detail="Unable to capture payment: missing Stripe payment intent.",
        )

    try:
        intent = stripe.PaymentIntent.retrieve(pi_id)
        status = _field(intent, "status")
        if status == "canceled":
            expire_authorization_for_payment_intent(intent, db)
            db.refresh(order)
            raise HTTPException(
                status_code=400,
                detail="The card authorization has expired. Ask the sender to place a new order.",
            )
        assert_payment_intent_amount_matches(order, intent)
        if status == "requires_capture":
            stripe.PaymentIntent.capture(pi_id)
        elif status == "succeeded":
            pass
        else:
            raise HTTPException(
                status_code=400,
                detail=f"Payment cannot be captured (status: {status}).",
            )
    except HTTPException:
        raise
    except stripe.error.StripeError as exc:
        logger.exception("Stripe capture failed for order_id=%s", order.id)
        raise HTTPException(status_code=502, detail="Unable to capture payment.") from exc

    return mark_order_paid(order, db)


def cancel_payment_authorization(order: GiftOrderModel) -> None:
    """Release an uncaptured authorization when an order is canceled.

    Raises HTTPException if Stripe cannot cancel a still-open hold so local
    state never diverges from an active card authorization.
    """
    if order.payment_status != "authorized" or not order.stripe_payment_intent_id:
        return
    try:
        ensure_stripe_configured()
        intent = stripe.PaymentIntent.retrieve(order.stripe_payment_intent_id)
        status = _field(intent, "status")
        if status == "requires_capture":
            stripe.PaymentIntent.cancel(order.stripe_payment_intent_id)
        elif status in {"canceled", "succeeded"}:
            # Already terminal on Stripe — safe to mirror locally.
            return
        else:
            raise HTTPException(
                status_code=502,
                detail=(
                    f"Unable to cancel payment authorization "
                    f"(Stripe status: {status}). Try again shortly."
                ),
            )
    except HTTPException:
        raise
    except stripe.error.StripeError as exc:
        logger.exception(
            "Failed to cancel authorization for order_id=%s pi=%s",
            order.id,
            order.stripe_payment_intent_id,
        )
        raise HTTPException(
            status_code=502,
            detail="Unable to cancel payment authorization with Stripe.",
        ) from exc


def close_checkout_before_cancel(order: GiftOrderModel, db: Session) -> None:
    """Make sure an unpaid order can't still be paid for once it is canceled.

    Call before canceling. If the seller finished checkout first, a card hold is
    recorded on the order (``authorized``) for the caller to release. A charge is
    recorded as paid and stops the cancel, because we never refund automatically.
    Raises HTTPException if Stripe can't confirm the checkout is closed.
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
        if _field(session, "payment_status") == "paid":
            db.refresh(order)
            sync_order_payment_from_stripe(order, db)
            raise HTTPException(
                status_code=409,
                detail=(
                    "This order was already paid for, so it was not canceled. "
                    "No refund was made."
                ),
            )
        pi_id = _payment_intent_id_from_session(session)
        if pi_id:
            order.stripe_payment_intent_id = pi_id
            order.payment_status = "authorized"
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
        create_checkout_session_for_orders(others, owner, db)
    except (HTTPException, stripe.error.StripeError):
        # Not fatal: Pay on each remaining order still starts a new checkout.
        logger.exception("Failed to replace shared checkout session=%s", session_id)


def expire_address_request_hold(order: GiftOrderModel, db: Session) -> bool:
    """Cancel an expired deferred-address hold and clear the public links.

    Approach B (no schema): returns True only when this call transitions
    ``no_address`` + (``authorized`` | ``owed``) → ``canceled``. Later expire
    paths see an already-canceled order and skip the seller email.
    """
    active_hold = (
        order.status == "no_address"
        and order.payment_status in {"authorized", "owed"}
    )
    order.address_request_token = None
    order.address_request_expires_at = None
    order.redeem_code = None
    if order.payment_status == "authorized":
        # Best-effort release; ignore Stripe failures so the link still dies.
        try:
            cancel_payment_authorization(order)
        except HTTPException:
            pass
        order.payment_status = "canceled"
        if order.status == "no_address":
            order.status = "canceled"
    elif order.payment_status == "owed" and order.status == "no_address":
        order.payment_status = "canceled"
        order.status = "canceled"
    db.add(order)
    db.commit()
    return active_hold


def notify_seller_address_hold_expired(order: GiftOrderModel, db: Session) -> None:
    """Email the AE after a deferred-address hold is canceled. Never the prospect.

    Email failure is logged and does not raise, so cancel stays committed.
    """
    owner = db.get(UserModel, order.owner_user_id)
    seller_email = (owner.email if owner else "") or ""
    if not seller_email.strip():
        logger.warning(
            "No seller email for order_id=%s; skipping hold-expiry notice.",
            order.id,
        )
        return
    try:
        send_seller_address_hold_expired(
            order_id=order.id,
            seller_email=seller_email,
            recipient_name=order.recipient_name,
            gift_label=_gift_label(order.gift_id),
            order_url=f"{settings.web_base_url.rstrip('/')}/orders/{order.id}",
        )
    except Exception:
        logger.exception(
            "Seller address-hold expiry email failed for order_id=%s", order.id
        )


def expire_authorization_for_payment_intent(
    payment_intent: dict | object,
    db: Session,
) -> None:
    """Reconcile local orders when Stripe cancels/expires an auth hold."""
    pi_id = _field(payment_intent, "id")
    if not isinstance(pi_id, str) or not pi_id:
        return
    status = _field(payment_intent, "status")
    if status != "canceled":
        return

    orders = list(
        db.scalars(
            select(GiftOrderModel).where(GiftOrderModel.stripe_payment_intent_id == pi_id)
        ).all()
    )
    if not orders:
        return

    to_notify: list[GiftOrderModel] = []
    for order in orders:
        if order.payment_status not in {"authorized", "pending"}:
            continue
        # Approach B: only the no_address authorized → canceled transition emails.
        should_notify = (
            order.status == "no_address" and order.payment_status == "authorized"
        )
        order.payment_status = "canceled"
        if order.status == "no_address":
            order.status = "canceled"
        # Invalidate the ship / redeem links so PII is no longer fetchable.
        order.address_request_token = None
        order.address_request_expires_at = None
        order.redeem_code = None
        db.add(order)
        if should_notify:
            to_notify.append(order)
    db.commit()
    for order in to_notify:
        notify_seller_address_hold_expired(order, db)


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
    """Reject fulfillment when charged/authorized amount exceeds catalog prices.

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


def assert_payment_intent_amount_matches(order: GiftOrderModel, intent: object) -> None:
    """Verify a PaymentIntent amount does not exceed the order's catalog price."""
    amount = _field(intent, "amount")
    currency = _field(intent, "currency")
    if amount is None:
        raise HTTPException(status_code=400, detail="PaymentIntent is missing amount.")
    expected_total, expected_currency = _expected_amount_for_orders([order])
    if currency and str(currency).lower() != expected_currency:
        raise HTTPException(status_code=400, detail="Payment currency does not match catalog.")
    try:
        charged = int(amount)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid PaymentIntent amount.") from exc
    if charged < 0 or charged > expected_total:
        raise HTTPException(
            status_code=400,
            detail="Payment amount does not match gift catalog prices.",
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
    session = stripe.checkout.Session.retrieve(
        order.stripe_checkout_session_id,
        expand=["payment_intent"],
    )

    if _field(session, "payment_status") == "paid":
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

    if order.payment_status == "authorized":
        return order

    if _session_defers_capture(session, order):
        try:
            assert_checkout_amount_matches_catalog(session, [order])
        except HTTPException:
            logger.exception(
                "Refusing to authorize order_id=%s due to amount mismatch",
                order.id,
            )
            return order
        pi = _field(session, "payment_intent")
        pi_status = _field(pi, "status") if pi is not None and not isinstance(pi, str) else None
        if isinstance(pi, str):
            try:
                intent = stripe.PaymentIntent.retrieve(pi)
                pi_status = _field(intent, "status")
            except stripe.error.StripeError:
                pi_status = None
        # "complete" only means checkout was finished; it stays that way after the hold is
        # released. Trust it only when there is no payment to check (nothing was owed).
        no_payment = pi is None and _field(session, "status") == "complete"
        if pi_status in {"requires_capture", "succeeded"} or no_payment:
            return mark_order_authorized(
                order,
                db,
                payment_intent_id=_payment_intent_id_from_session(session),
            )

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


def create_checkout_session_for_order(
    order: GiftOrderModel,
    current_user: UserModel,
    db: Session,
    *,
    origin: str | None = None,
) -> str:
    if order.payment_status == "paid":
        raise HTTPException(status_code=400, detail="This order is already paid.")
    if order.payment_status == "owed":
        raise HTTPException(
            status_code=400,
            detail="This order is on monthly billing. Use Pay now on your profile to settle the balance.",
        )
    if order.payment_status == "authorized":
        raise HTTPException(
            status_code=400,
            detail="Payment is already authorized. Waiting for the recipient's shipping address.",
        )

    defer_capture = (
        order.status == "no_address"
        and bool(order.address_request_token or order.redeem_code)
        and not (order.shipping_address or "").strip()
    )

    if defer_capture:
        if order.status != "no_address":
            raise HTTPException(status_code=400, detail="This order cannot be paid.")
        ensure_stripe_configured()

        reusable_url = _reuse_open_checkout_session(order)
        if reusable_url:
            return reusable_url

        price_id = resolve_stripe_price_id(order.gift_id)
        customer_id = _ensure_stripe_customer(current_user, db)
        success_url, cancel_url = orders_list_return_urls(origin)
        session_params: dict = {
            "mode": "payment",
            "line_items": [{"price": price_id, "quantity": 1}],
            "success_url": success_url,
            "cancel_url": cancel_url,
            "metadata": {
                "gift_order_id": str(order.id),
                "gift_order_ids": str(order.id),
                "user_id": str(current_user.id),
                "defer_capture": "true",
            },
            "customer": customer_id,
            "allow_promotion_codes": True,
            # Authorize now; capture only after the recipient submits an address.
            "payment_intent_data": {"capture_method": "manual"},
        }
        session = stripe.checkout.Session.create(**session_params)
        order.stripe_checkout_session_id = session["id"]
        order.stripe_price_id = price_id
        db.add(order)
        db.commit()
        db.refresh(order)
        return session["url"]

    return create_checkout_session_for_orders(
        [order], current_user, db, origin=origin
    )


def create_checkout_session_for_orders(
    orders: list[GiftOrderModel],
    current_user: UserModel,
    db: Session,
    *,
    origin: str | None = None,
) -> str:
    """One Checkout Session covering one or more known-address orders.

    Used by CSV import so the buyer enters their card once for every row that
    already has a shipping address. Address-request orders must stay on their
    own authorize-then-capture sessions and must not be passed here.
    """
    if not orders:
        raise HTTPException(status_code=400, detail="No orders to check out.")

    for order in orders:
        if order.payment_status == "paid":
            raise HTTPException(status_code=400, detail="This order is already paid.")
        if order.payment_status == "owed":
            raise HTTPException(
                status_code=400,
                detail="This order is on monthly billing. Use Pay now on your profile to settle the balance.",
            )
        if order.payment_status == "authorized":
            raise HTTPException(
                status_code=400,
                detail="Payment is already authorized. Waiting for the recipient's shipping address.",
            )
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
            "defer_capture": "false",
        },
        "customer": customer_id,
        "allow_promotion_codes": True,
    }

    session = stripe.checkout.Session.create(**session_params)
    session_id = session["id"]
    for order in orders:
        order.stripe_checkout_session_id = session_id
        db.add(order)
    db.commit()
    for order in orders:
        db.refresh(order)
    return session["url"]


def create_setup_checkout_session(current_user: UserModel, db: Session) -> str:
    """Stripe Checkout in setup mode to save a card for monthly billing."""
    ensure_stripe_configured()
    customer_id = _ensure_stripe_customer(current_user, db)
    session = stripe.checkout.Session.create(
        mode="setup",
        customer=customer_id,
        success_url=f"{settings.web_base_url.rstrip('/')}/profile?billing=setup_success",
        cancel_url=f"{settings.web_base_url.rstrip('/')}/profile?billing=setup_cancel",
        metadata={
            "user_id": str(current_user.id),
            "purpose": "save_payment_method",
        },
    )
    url = _field(session, "url")
    if not isinstance(url, str) or not url:
        raise HTTPException(status_code=502, detail="Unable to start card setup.")
    return url


def fulfill_setup_checkout_session(session: dict | object, db: Session) -> None:
    """Persist the payment method from a completed setup-mode Checkout Session."""
    if _field(session, "mode") != "setup":
        return
    metadata = _field(session, "metadata", {}) or {}
    user_id_raw = _field(metadata, "user_id")
    if not user_id_raw:
        return
    try:
        user_id = int(str(user_id_raw))
    except ValueError:
        return
    user = db.get(UserModel, user_id)
    if not user:
        return

    setup_intent = _field(session, "setup_intent")
    setup_intent_id: str | None = None
    if isinstance(setup_intent, str):
        setup_intent_id = setup_intent
    elif setup_intent is not None:
        sid = _field(setup_intent, "id")
        if isinstance(sid, str):
            setup_intent_id = sid

    payment_method_id: str | None = None
    if setup_intent_id:
        try:
            intent = stripe.SetupIntent.retrieve(setup_intent_id)
            pm = _field(intent, "payment_method")
            if isinstance(pm, str):
                payment_method_id = pm
            elif pm is not None:
                pmid = _field(pm, "id")
                if isinstance(pmid, str):
                    payment_method_id = pmid
        except stripe.error.StripeError:
            logger.exception("Failed to retrieve SetupIntent %s", setup_intent_id)

    if not payment_method_id:
        logger.warning(
            "Setup checkout completed without payment_method user_id=%s session=%s",
            user_id,
            _field(session, "id"),
        )
        return

    customer_id = _ensure_stripe_customer(user, db)
    try:
        stripe.Customer.modify(
            customer_id,
            invoice_settings={"default_payment_method": payment_method_id},
        )
    except stripe.error.StripeError:
        logger.exception(
            "Failed to set default payment method for user_id=%s", user_id
        )

    user.stripe_default_payment_method_id = payment_method_id
    if not user.stripe_customer_id:
        user.stripe_customer_id = customer_id
    db.add(user)
    db.commit()


def list_owed_orders_for_user(user_id: int, db: Session) -> list[GiftOrderModel]:
    return list(
        db.scalars(
            select(GiftOrderModel)
            .where(
                GiftOrderModel.owner_user_id == user_id,
                GiftOrderModel.payment_status == "owed",
            )
            .order_by(GiftOrderModel.requested_at.asc())
        ).all()
    )


def monthly_balance_for_user(user_id: int, db: Session) -> tuple[int, str, int]:
    """Return (amount_cents, currency, order_count) for owed orders."""
    orders = list_owed_orders_for_user(user_id, db)
    if not orders:
        return 0, "usd", 0
    amount, currency = _expected_amount_for_orders(orders)
    return amount, currency, len(orders)


def _profile_billing_url() -> str:
    return f"{settings.web_base_url.rstrip('/')}/profile"


def charge_owed_balance(
    user: UserModel,
    db: Session,
    *,
    notify_on_failure: bool = True,
) -> dict:
    """Charge the user's saved card for all owed orders (Pay now / month-end)."""
    orders = list_owed_orders_for_user(user.id, db)
    if not orders:
        return {
            "status": "noop",
            "charged_cents": 0,
            "order_ids": [],
            "order_count": 0,
        }

    ensure_stripe_configured()
    amount, currency = _expected_amount_for_orders(orders)
    pm_id = (user.stripe_default_payment_method_id or "").strip()
    if not pm_id:
        if notify_on_failure:
            send_monthly_charge_failed(
                orderer_email=user.email,
                amount_cents=amount,
                currency=currency,
                order_count=len(orders),
                profile_url=_profile_billing_url(),
            )
        raise HTTPException(
            status_code=400,
            detail="Add a payment method before paying your monthly balance.",
        )

    customer_id = _ensure_stripe_customer(user, db)
    order_ids = [o.id for o in orders]
    metadata_ids = ",".join(str(i) for i in order_ids)
    if len(metadata_ids) > 500:
        metadata_ids = metadata_ids[:497] + "..."

    # Capture pre-charge fulfillment state so we do not re-email ops.
    already_in_fulfillment = {
        o.id
        for o in orders
        if o.status in {"queued", "ordered", "shipped", "delivered"}
    }

    try:
        intent = stripe.PaymentIntent.create(
            amount=amount,
            currency=currency,
            customer=customer_id,
            payment_method=pm_id,
            off_session=True,
            confirm=True,
            metadata={
                "user_id": str(user.id),
                "purpose": "monthly_balance",
                "gift_order_ids": metadata_ids,
            },
        )
    except stripe.error.CardError as exc:
        logger.warning("Monthly charge card error user_id=%s: %s", user.id, exc)
        if notify_on_failure:
            send_monthly_charge_failed(
                orderer_email=user.email,
                amount_cents=amount,
                currency=currency,
                order_count=len(orders),
                profile_url=_profile_billing_url(),
            )
        raise HTTPException(
            status_code=402,
            detail="Card was declined. Update your card or try Pay now again.",
        ) from exc
    except stripe.error.StripeError as exc:
        logger.exception("Monthly charge failed user_id=%s", user.id)
        if notify_on_failure:
            send_monthly_charge_failed(
                orderer_email=user.email,
                amount_cents=amount,
                currency=currency,
                order_count=len(orders),
                profile_url=_profile_billing_url(),
            )
        raise HTTPException(
            status_code=502,
            detail="Unable to charge your saved card. Please try again or update your card.",
        ) from exc

    status = _field(intent, "status")
    pi_id = _field(intent, "id")
    if status != "succeeded":
        if notify_on_failure:
            send_monthly_charge_failed(
                orderer_email=user.email,
                amount_cents=amount,
                currency=currency,
                order_count=len(orders),
                profile_url=_profile_billing_url(),
            )
        raise HTTPException(
            status_code=402,
            detail="Card payment did not complete. Update your card or try again.",
        )

    summaries: list[dict[str, str | int]] = []
    for order in orders:
        order.payment_status = "paid"
        if isinstance(pi_id, str):
            order.stripe_payment_intent_id = pi_id
        if (
            order.id not in already_in_fulfillment
            and order.status not in {"canceled"}
            and (order.shipping_address or "").strip()
        ):
            order.status = "queued"
        db.add(order)
        summaries.append(
            {
                "order_id": order.id,
                "gift_label": _gift_label(order.gift_id),
                "recipient_name": order.recipient_name,
            }
        )
    db.commit()
    for order in orders:
        db.refresh(order)

    for order in orders:
        if order.id in already_in_fulfillment or order.status != "queued":
            continue
        if not (order.shipping_address or "").strip():
            continue
        prospect = db.get(ProspectModel, order.prospect_id)
        if prospect:
            from .fulfillment import dispatch_queued_fulfillment

            dispatch_queued_fulfillment(order, prospect=prospect, owner=user, db=db)

    send_monthly_billing_receipt(
        orderer_email=user.email,
        order_summaries=summaries,
        amount_cents=amount,
        currency=currency,
        profile_url=_profile_billing_url(),
    )
    clear_spending_limit_notification(user, db)

    return {
        "status": "paid",
        "charged_cents": amount,
        "currency": currency,
        "order_ids": order_ids,
        "order_count": len(order_ids),
        "payment_intent_id": pi_id if isinstance(pi_id, str) else None,
    }


def fulfill_order_from_checkout_session(session: dict, db: Session) -> None:
    mode = _field(session, "mode")
    if mode == "setup":
        fulfill_setup_checkout_session(session, db)
        return
    if mode != "payment":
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

    metadata = _field(session, "metadata", {}) or {}
    pi_id = _payment_intent_id_from_session(session)
    defer = _field(metadata, "defer_capture") == "true"
    payment_status = _field(session, "payment_status")

    # CSV / multi-order Checkout: one ops email listing every address (or
    # missing-address marker) instead of one email per line item.
    batch_notify = len(orders) > 1
    paid_for_ops: list[tuple[GiftOrderModel, ProspectModel]] = []
    authorized_for_ops: list[tuple[GiftOrderModel, ProspectModel]] = []
    owner_for_batch: UserModel | None = None

    for order in orders:
        use_defer = defer or _session_defers_capture(session, order)
        if use_defer:
            # Manual capture: Checkout reports unpaid until capture. If the
            # session is already paid, treat it as a completed charge.
            if payment_status == "paid":
                already_queued = order.status in {
                    "queued",
                    "ordered",
                    "shipped",
                    "delivered",
                }
                mark_order_paid(order, db, notify_ops=not batch_notify)
                if batch_notify and not already_queued:
                    prospect = db.get(ProspectModel, order.prospect_id)
                    owner = db.get(UserModel, order.owner_user_id)
                    if prospect is not None and owner is not None:
                        owner_for_batch = owner
                        paid_for_ops.append((order, prospect))
                continue
            if payment_status not in ("unpaid", "no_payment_required"):
                continue
            pi = _field(session, "payment_intent")
            if pi is not None and not isinstance(pi, str):
                pi_status = _field(pi, "status")
                if pi_status and pi_status not in ("requires_capture", "succeeded"):
                    continue
            # Funds are held; ops still gets a "no address yet" email.
            already_authorized = order.payment_status == "authorized"
            mark_order_authorized(
                order, db, payment_intent_id=pi_id, notify_ops=not batch_notify
            )
            if batch_notify and not already_authorized:
                prospect = db.get(ProspectModel, order.prospect_id)
                owner = db.get(UserModel, order.owner_user_id)
                if prospect is not None and owner is not None:
                    owner_for_batch = owner
                    authorized_for_ops.append((order, prospect))
        else:
            if payment_status != "paid":
                # Defense in depth: do not queue fulfillment on incomplete payment.
                continue
            already_queued = order.status in {
                "queued",
                "ordered",
                "shipped",
                "delivered",
            }
            mark_order_paid(order, db, notify_ops=not batch_notify)
            if batch_notify and not already_queued:
                prospect = db.get(ProspectModel, order.prospect_id)
                owner = db.get(UserModel, order.owner_user_id)
                if prospect is not None and owner is not None:
                    owner_for_batch = owner
                    paid_for_ops.append((order, prospect))

    batch_items = paid_for_ops or authorized_for_ops
    if batch_notify and batch_items and owner_for_batch is not None:
        from .fulfillment import dispatch_queued_fulfillment_batch

        dispatch_queued_fulfillment_batch(
            batch_items, owner=owner_for_batch, db=db
        )
