"""Orders: drafts until the seller presses Place order, then waiting to be sent.

The website, CSV import, API, Claude and CRM all create draft gifts here, grouped
into one order with one review link. Placing an order locks each gift's price and
the card, and charges nothing. The card is charged later, gift by gift, when our
team is about to send each one.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .address_requests import mint_address_request_token, mint_redeem_code
from .cards import card_label, record_agreement, save_card
from .config import settings
from .db import SessionLocal
from .models import GiftOrderModel, OrderPlacementModel, PaymentCardModel, UserModel
from .money import format_money
from .promo_codes import PromoCodeError, look_up_discount
from .stripe_payments import gift_price, send_address_request_for_order

logger = logging.getLogger(__name__)

REVIEW_LINK_TTL = timedelta(days=30)
SUPPORT_EMAIL = "Agent@closeandkeep.com"
# Long enough that the request that placed the order has finished sending its emails.
_UNSENT_EMAIL_AGE = timedelta(minutes=15)


def _now() -> datetime:
    return datetime.now(UTC)


# --- Drafts ----------------------------------------------------------------


def start_order(
    owner: UserModel, gifts: Sequence[GiftOrderModel], *, source: str, db: Session
) -> OrderPlacementModel:
    """Group gifts into one order for the seller to review. The caller commits."""
    placement = OrderPlacementModel(
        token=token_urlsafe(32),
        owner_user_id=owner.id,
        source=source,
        expires_at=_now() + REVIEW_LINK_TTL,
    )
    db.add(placement)
    for gift in gifts:
        gift.status = "draft"
        gift.payment_status = "pending"
        gift.placement = placement
        db.add(gift)
    db.flush()
    return placement


def order_review_url(placement: OrderPlacementModel) -> str:
    return f"{settings.web_base_url.rstrip('/')}/review/{placement.token}"


def review_url(gift: GiftOrderModel) -> str | None:
    """Where the seller goes next for this gift, if it needs them."""
    if gift.placement and gift.status in {"draft", "needs_card"}:
        return order_review_url(gift.placement)
    return None


def needs_address(gift: GiftOrderModel) -> bool:
    return not (gift.shipping_address or "").strip()


def is_placed(gift: GiftOrderModel) -> bool:
    return gift.placement is not None and gift.placement.placed_at is not None


def order_gifts(placement: OrderPlacementModel, db: Session) -> list[GiftOrderModel]:
    return list(
        db.scalars(
            select(GiftOrderModel)
            .where(GiftOrderModel.placement_id == placement.id)
            .order_by(GiftOrderModel.id)
        )
    )


def draft_gifts(placement: OrderPlacementModel, db: Session) -> list[GiftOrderModel]:
    return [gift for gift in order_gifts(placement, db) if gift.status == "draft"]


def get_owned_order(token: str, user: UserModel, db: Session) -> OrderPlacementModel:
    """The order behind a review link, for the person who made it. Anyone else gets a 404."""
    placement = db.scalar(select(OrderPlacementModel).where(OrderPlacementModel.token == token))
    if placement is None or placement.owner_user_id != user.id:
        raise HTTPException(status_code=404, detail="We couldn't find this order.")
    return placement


# --- Placing ---------------------------------------------------------------


@dataclass(frozen=True)
class Quote:
    """What an order costs right now, before it's placed."""

    gifts: list[GiftOrderModel]
    list_prices: list[int]
    currency: str
    # A promo code takes its discount off the order's only gift.
    promo_code: str | None = None
    discount_cents: int = 0
    # Why the code the seller entered isn't used.
    promo_problem: str | None = None

    @property
    def prices(self) -> list[int]:
        return [cents - self.discount_cents for cents in self.list_prices]

    @property
    def total_cents(self) -> int:
        return sum(self.prices)


def can_use_promo_code(placement: OrderPlacementModel, gifts: Sequence[GiftOrderModel]) -> bool:
    return len(gifts) == 1 and placement.source != "csv"


def quote_order(placement: OrderPlacementModel, gifts: list[GiftOrderModel]) -> Quote:
    """Today's prices for draft gifts, with the order's promo code if it still works."""
    prices = [gift_price(gift.gift_id) for gift in gifts]
    currencies = {currency for _, currency in prices}
    if len(currencies) != 1:
        raise HTTPException(status_code=503, detail="Prices aren't available. Please try again.")
    quote = Quote(gifts, [cents for cents, _ in prices], currencies.pop())
    if not placement.promo_code:
        return quote
    if not can_use_promo_code(placement, gifts):
        return replace(quote, promo_problem="Promo codes work on orders with one gift.")
    try:
        code, discount = look_up_discount(
            placement.promo_code, quote.list_prices[0], quote.currency
        )
    except PromoCodeError as exc:
        return replace(quote, promo_problem=str(exc))
    return replace(quote, promo_code=code, discount_cents=discount)


def set_promo_code(placement: OrderPlacementModel, code: str | None, db: Session) -> None:
    """Use a promo code on an order that isn't placed yet, or take it off."""
    if placement.placed_at:
        raise HTTPException(status_code=409, detail="This order is already placed.")
    previous, placement.promo_code = placement.promo_code, code
    if code:
        quote = quote_order(placement, draft_gifts(placement, db))
        if quote.promo_problem:
            placement.promo_code = previous
            raise HTTPException(status_code=400, detail=quote.promo_problem)
    db.add(placement)
    db.commit()


def place_order_agreement(quote: Quote, card_name: str) -> str:
    """What the seller agrees to by pressing Place order."""
    gifts, prices = quote.gifts, set(quote.prices)
    total, currency = quote.total_cents, quote.currency
    if len(gifts) == 1:
        charge = (
            f"You allow CloseAndKeep to charge {card_name} {format_money(total, currency)} for "
            "this gift when we send it, even if you're not here."
        )
        no_address = "If there's no address after 7 days, the gift is canceled and not charged."
    else:
        each = (
            f"{format_money(prices.pop(), currency)} for each gift"
            if len(prices) == 1
            else "the price shown for each gift"
        )
        charge = (
            f"You allow CloseAndKeep to charge {card_name} {each} when we send it, up to "
            f"{format_money(total, currency)}, even if you're not here. Each gift is a separate "
            "charge."
        )
        no_address = "Gifts with no address after 7 days are canceled and not charged."
    parts = ["You won't be charged now.", charge]
    if any(needs_address(gift) for gift in gifts):
        parts.append(no_address)
    parts.append(
        "You can cancel a gift for a full refund before it enters fulfillment, and we "
        f"replace or refund gifts that arrive damaged. Email {SUPPORT_EMAIL}."
    )
    return " ".join(parts)


def change_card_agreement(gifts: Sequence[GiftOrderModel], card_name: str) -> str:
    """What the seller agrees to by using another card for gifts they already ordered."""
    total = format_money(sum(gift.price_cents for gift in gifts), gifts[0].currency)
    if len(gifts) == 1:
        charge = f"{card_name} {total} for this gift when we send it"
    else:
        charge = (
            f"{card_name} the price shown for each unpaid gift when we send it, up to {total}"
        )
    return (
        f"You won't be charged now. You allow CloseAndKeep to charge {charge}, even if you're "
        "not here."
    )


def check_agreement(shown: str, current: str) -> None:
    """Refuse if what the seller read is no longer true: another card, or other gifts."""
    if shown != current:
        raise HTTPException(
            status_code=409,
            detail="Your card or this order changed since you opened it. Please check it again.",
        )


def place_order(
    placement: OrderPlacementModel,
    *,
    card: PaymentCardModel,
    card_name: str,
    expected_total_cents: int,
    agreement: str,
    save_for_future: bool,
    source: str,
    db: Session,
) -> None:
    """Place the order. Charges nothing, and does everything or nothing.

    Safe to call twice: an order that is already placed stays as it was. The
    caller emails recipients afterwards, with ``send_address_requests``.
    """
    if placement.placed_at:
        return
    gifts = draft_gifts(placement, db)
    if not gifts:
        raise HTTPException(status_code=409, detail="This order was canceled.")
    quote = quote_order(placement, gifts)
    total, currency = quote.total_cents, quote.currency
    if total != expected_total_cents:
        why = f"{quote.promo_problem} " if quote.promo_problem else ""
        raise HTTPException(
            status_code=409,
            detail=(
                f"{why}The total is now {format_money(total, currency)}. Please check it again."
            ),
        )
    check_agreement(agreement, place_order_agreement(quote, card_name))

    now = _now()
    # Atomic claim: only one of two simultaneous requests can place the order.
    claimed = db.execute(
        update(OrderPlacementModel)
        .where(
            OrderPlacementModel.id == placement.id,
            OrderPlacementModel.placed_at.is_(None),
            OrderPlacementModel.expires_at > now,
        )
        .values(placed_at=now, card_id=card.id, promo_code=quote.promo_code)
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount == 0:
        db.rollback()
        db.refresh(placement)
        if placement.placed_at:
            return
        raise HTTPException(status_code=410, detail="This link has expired. Please order again.")

    for gift, price_cents in zip(gifts, quote.prices, strict=True):
        values: dict = {"price_cents": price_cents, "currency": currency, "status": "ready"}
        if needs_address(gift):
            token, expires_at = mint_address_request_token()
            values.update(
                status="no_address",
                address_request_token=token,
                address_request_expires_at=expires_at,
                redeem_code=mint_redeem_code(db),
            )
        moved = db.execute(
            update(GiftOrderModel)
            .where(GiftOrderModel.id == gift.id, GiftOrderModel.status == "draft")
            .values(**values)
        )
        if moved.rowcount == 0:
            db.rollback()
            raise HTTPException(
                status_code=409, detail="This order just changed. Please check it again."
            )

    record_agreement(
        db,
        kind="place_order",
        source=source,
        text=agreement,
        card=card,
        amount_cents=total,
        currency=currency,
        placement=placement,
    )
    if save_for_future:
        save_card(card, source=source, db=db)
    db.commit()
    db.refresh(placement)


def send_address_requests(placement_id: int) -> None:
    """Email everyone in a placed order whose address we still need."""
    with SessionLocal() as db:
        gifts = db.scalars(
            select(GiftOrderModel).where(
                GiftOrderModel.placement_id == placement_id,
                GiftOrderModel.status == "no_address",
                GiftOrderModel.address_request_sent_at.is_(None),
            )
        ).all()
        for gift in gifts:
            try:
                send_address_request_for_order(gift, db)
            except Exception:
                db.rollback()
                logger.exception("Address email failed for order_id=%s; will retry", gift.id)


def retry_unsent_address_requests(db: Session) -> int:
    """Send address emails that a crash or an email outage lost."""
    placement_ids = db.scalars(
        select(OrderPlacementModel.id)
        .join(GiftOrderModel, GiftOrderModel.placement_id == OrderPlacementModel.id)
        .where(
            OrderPlacementModel.placed_at <= _now() - _UNSENT_EMAIL_AGE,
            GiftOrderModel.status == "no_address",
            GiftOrderModel.recipient_email.is_not(None),
            GiftOrderModel.address_request_sent_at.is_(None),
        )
        .distinct()
    ).all()
    for placement_id in placement_ids:
        send_address_requests(placement_id)
    return len(placement_ids)


# --- After placing ---------------------------------------------------------


def receive_address(gift: GiftOrderModel, db: Session) -> None:
    """Move a gift on once we know where to send it. Charges nothing. The caller commits."""
    if gift.payment_status == "paid":
        gift.status = "queued"
    elif is_placed(gift):
        gift.status = "ready"
    else:
        # An order from before saved cards: the seller still has to place it.
        start_order(db.get(UserModel, gift.owner_user_id), [gift], source="web", db=db)
    db.add(gift)


def cancel_expired_drafts(db: Session) -> int:
    """Cancel gifts whose review link ran out before the seller placed the order."""
    expired = select(OrderPlacementModel.id).where(
        OrderPlacementModel.placed_at.is_(None), OrderPlacementModel.expires_at <= _now()
    )
    result = db.execute(
        update(GiftOrderModel)
        .where(GiftOrderModel.status == "draft", GiftOrderModel.placement_id.in_(expired))
        .values(status="canceled", payment_status="canceled")
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return result.rowcount


def agreement_card_name(card: PaymentCardModel | None) -> str:
    """A saved card is named; one still being typed in is "this card"."""
    if card is None:
        return "this card"
    label = card_label(card)
    return label if label.startswith("your ") else f"your {label}"
