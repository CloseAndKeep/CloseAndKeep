"""Promo codes. Admins make them on the Promo codes page.

A code takes a percentage off every gift in an order. The lower price is saved on each
gift when the order is placed and the code isn't looked at again, so it can end before
the gift is sent.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .models import GiftOrderModel, PromoCodeModel, UserModel
from .money import format_money
from .rate_limit import limiter

# https://docs.stripe.com/currencies#minimum-and-maximum-charge-amounts
MINIMUM_CHARGE_CENTS = 50


def find_promo_code(code: str | None, user: UserModel, db: Session) -> PromoCodeModel | None:
    """Look up what the seller typed. None if they typed nothing, a 400 if it doesn't work."""
    code = (code or "").strip().upper()
    if not code:
        return None
    # Stops someone from guessing codes.
    limiter.check(f"promo-code:user:{user.id}", limit=60, window_seconds=3600)
    promo = db.scalar(
        select(PromoCodeModel).where(
            PromoCodeModel.code == code,
            or_(PromoCodeModel.expires_at.is_(None), PromoCodeModel.expires_at > datetime.now(UTC)),
        )
    )
    if promo is None:
        raise HTTPException(status_code=400, detail="That promo code isn't valid.")
    return promo


def discounted(price_cents: int, promo: PromoCodeModel | None) -> int:
    """What one gift costs with the code. Each gift is charged by itself, so each is rounded."""
    if promo is None:
        return price_cents
    cents = (price_cents * (100 - promo.discount_percentage) + 50) // 100
    if cents < MINIMUM_CHARGE_CENTS:
        raise HTTPException(
            status_code=400,
            detail=(
                "That promo code can't be used: a gift can't cost less than "
                f"{format_money(MINIMUM_CHARGE_CENTS)}."
            ),
        )
    return cents


def order_counts(db: Session) -> dict[int, int]:
    """How many gifts were ordered with each code, by its id."""
    return dict(
        db.execute(
            select(GiftOrderModel.promo_code_id, func.count())
            .where(GiftOrderModel.promo_code_id.is_not(None))
            .group_by(GiftOrderModel.promo_code_id)
        ).tuples().all()
    )
