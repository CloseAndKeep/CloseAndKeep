"""Promo codes. Created, expired and turned off in Stripe; checked here when an order is placed.

We lock the discounted price then and never look at the code again, so it can
expire before the gift is sent. Stripe doesn't count these uses, which is why
codes with use limits are refused.
"""

from __future__ import annotations

import logging
from decimal import ROUND_HALF_UP, Decimal

import stripe

from .money import format_money
from .stripe_payments import _field, ensure_stripe_configured

logger = logging.getLogger(__name__)

# https://docs.stripe.com/currencies#minimum-and-maximum-charge-amounts
MINIMUM_CHARGE_CENTS = 50


class PromoCodeError(Exception):
    """The code can't be used. The message is for the seller."""


def look_up_discount(code: str, price_cents: int, currency: str) -> tuple[str, int]:
    """The code as Stripe spells it, and how many cents it takes off this price.

    https://docs.stripe.com/api/promotion_codes/list
    """
    ensure_stripe_configured()
    try:
        found = stripe.PromotionCode.list(
            code=code, active=True, limit=1, expand=["data.promotion.coupon.applies_to"]
        )
    except stripe.error.InvalidRequestError as exc:
        raise PromoCodeError("That code isn't valid.") from exc
    except stripe.error.StripeError as exc:
        logger.exception("Could not look up a promo code")
        raise PromoCodeError("We couldn't check that code. Please try again.") from exc

    promo = next(iter(_field(found, "data") or []), None)
    coupon = _field(_field(promo, "promotion") or {}, "coupon") if promo else None
    if not coupon or not _field(coupon, "valid"):
        raise PromoCodeError("That code isn't valid.")
    if _has_special_rules(promo, coupon):
        raise PromoCodeError("That code can't be used for gifts.")

    percent_off, amount_off = _field(coupon, "percent_off"), _field(coupon, "amount_off")
    if percent_off:
        exact = Decimal(price_cents) * Decimal(str(percent_off)) / 100
        discount = int(exact.quantize(Decimal(1), rounding=ROUND_HALF_UP))
    elif amount_off and _field(coupon, "currency") == currency:
        discount = int(amount_off)
    else:
        raise PromoCodeError("That code can't be used for gifts.")
    if price_cents - discount < MINIMUM_CHARGE_CENTS:
        minimum = format_money(MINIMUM_CHARGE_CENTS, currency)
        raise PromoCodeError(f"That code can't be used: a gift can't cost less than {minimum}.")
    return str(_field(promo, "code")), discount


def _has_special_rules(promo: object, coupon: object) -> bool:
    """Rules Stripe would apply in its own checkout, which we don't have."""
    restrictions = _field(promo, "restrictions") or {}
    return any(
        (
            _field(promo, "max_redemptions"),
            _field(promo, "customer"),
            _field(promo, "customer_account"),
            _field(restrictions, "first_time_transaction"),
            _field(restrictions, "minimum_amount"),
            _field(coupon, "max_redemptions"),
            _field(coupon, "applies_to"),
        )
    )
