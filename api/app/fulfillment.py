"""Hands a gift to the people (or, later, the service) that send it.

This module is the only place that should talk to a gift vendor. Today it emails
the team, who charge the card and place the bakery order by hand.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from .models import GiftOrderModel
from .notify_dead_letter import record_ready_email_failure, send_ready_email
from .order_email import send_seller_order_delivered, send_seller_order_shipped

logger = logging.getLogger(__name__)


def notify_team_gift_is_ready(gift: GiftOrderModel, db: Session) -> None:
    """Email the team that a gift can be sent. Emails that fail are retried by a job."""
    error = "Ready-to-fulfill email was not accepted"
    try:
        accepted = send_ready_email(gift, db)
    except Exception as exc:
        logger.exception("Ready-to-fulfill email failed for order_id=%s", gift.id)
        accepted = False
        error = f"{type(exc).__name__}: {exc}"
    if not accepted:
        record_ready_email_failure(gift, error, db)


def notify_seller_status_change(
    *,
    previous_status: str,
    new_status: str,
    order_id: int,
    seller_email: str,
    recipient_name: str,
    gift_label: str,
    tracking_number: str | None,
    order_url: str,
) -> None:
    """Email the AE when admin first marks an order shipped or delivered."""
    try:
        if previous_status != "shipped" and new_status == "shipped":
            send_seller_order_shipped(
                order_id=order_id,
                seller_email=seller_email,
                recipient_name=recipient_name,
                gift_label=gift_label,
                tracking_number=tracking_number,
                order_url=order_url,
            )
        elif previous_status != "delivered" and new_status == "delivered":
            send_seller_order_delivered(
                order_id=order_id,
                seller_email=seller_email,
                recipient_name=recipient_name,
                gift_label=gift_label,
                tracking_number=tracking_number,
                order_url=order_url,
            )
    except Exception:
        logger.exception("Seller status email failed for order %s", order_id)
