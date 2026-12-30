"""Hands a gift to the people (or, later, the service) that send it.

This module is the only place that should talk to a gift vendor later
(e.g. a bakery API). Today it only notifies ops by email.

When you add a bakery integration, implement a new provider that submits the
order to the vendor, stores their id (e.g. on ``admin_notes`` or a dedicated
column), and advances ``status`` toward ``ordered`` / ``shipped``. Keep that
logic out of payments and out of the public order API.
"""

from __future__ import annotations

import logging
from typing import Protocol

from sqlalchemy.orm import Session

from .models import GiftOrderModel, ProspectModel, UserModel
from .notify_dead_letter import ops_new_order_kwargs, record_ops_notify_dead_letter
from .order_email import (
    send_new_order_notification,
    send_new_orders_batch_notification,
)

logger = logging.getLogger(__name__)


class FulfillmentProvider(Protocol):
    def submit_queued_order(
        self,
        order: GiftOrderModel,
        *,
        prospect: ProspectModel,
        owner: UserModel,
        db: Session,
    ) -> None: ...

    def submit_queued_orders_batch(
        self,
        items: list[tuple[GiftOrderModel, ProspectModel]],
        *,
        owner: UserModel,
        db: Session,
    ) -> None: ...


def _send_one_ops_notify(
    order: GiftOrderModel,
    *,
    prospect: ProspectModel,
    owner: UserModel,
    db: Session,
) -> None:
    last_error: str | None = None
    try:
        ok = send_new_order_notification(
            **ops_new_order_kwargs(order, prospect, owner)
        )
    except Exception as exc:
        logger.exception("Ops new-order notify raised for order %s", order.id)
        ok = False
        last_error = f"{type(exc).__name__}: {exc}"
    if ok is False:
        record_ops_notify_dead_letter(
            db,
            order,
            last_error=last_error or "Ops new-order email was not accepted",
        )


def _send_batch_ops_notify(
    items: list[tuple[GiftOrderModel, ProspectModel]],
    *,
    owner: UserModel,
    db: Session,
) -> None:
    if not items:
        return
    if len(items) == 1:
        order, prospect = items[0]
        _send_one_ops_notify(order, prospect=prospect, owner=owner, db=db)
        return

    payload = [
        ops_new_order_kwargs(order, prospect, owner) for order, prospect in items
    ]
    last_error: str | None = None
    try:
        ok = send_new_orders_batch_notification(
            placed_by_email=owner.email,
            orders=payload,
        )
    except Exception as exc:
        logger.exception(
            "Ops batch new-order notify raised for order_ids=%s",
            [order.id for order, _prospect in items],
        )
        ok = False
        last_error = f"{type(exc).__name__}: {exc}"
    if ok is False:
        error = last_error or "Ops batch new-order email was not accepted"
        for order, _prospect in items:
            record_ops_notify_dead_letter(db, order, last_error=error)


class ManualEmailFulfillment:
    """MVP provider: email ops so a human can place the bakery order."""

    def submit_queued_order(
        self,
        order: GiftOrderModel,
        *,
        prospect: ProspectModel,
        owner: UserModel,
        db: Session,
    ) -> None:
        # Always notify so ops sees every placed order. Missing addresses are
        # marked clearly in the email body.
        _send_one_ops_notify(order, prospect=prospect, owner=owner, db=db)

    def submit_queued_orders_batch(
        self,
        items: list[tuple[GiftOrderModel, ProspectModel]],
        *,
        owner: UserModel,
        db: Session,
    ) -> None:
        _send_batch_ops_notify(items, owner=owner, db=db)


def get_fulfillment_provider() -> FulfillmentProvider:
    # Later: choose BakeryApiFulfillment from settings when configured.
    return ManualEmailFulfillment()


def dispatch_queued_fulfillment(
    order: GiftOrderModel,
    *,
    prospect: ProspectModel,
    owner: UserModel,
    db: Session,
) -> None:
    """Invoke the configured provider after an order is placed or gets its address."""
    try:
        get_fulfillment_provider().submit_queued_order(
            order, prospect=prospect, owner=owner, db=db
        )
    except Exception:
        # Never roll back payment because fulfillment notify failed.
        logger.exception("Fulfillment provider failed for order %s", order.id)


def dispatch_queued_fulfillment_batch(
    items: list[tuple[GiftOrderModel, ProspectModel]],
    *,
    owner: UserModel,
    db: Session,
) -> None:
    """One ops email for a CSV/batch of orders that were placed together."""
    if not items:
        return
    try:
        get_fulfillment_provider().submit_queued_orders_batch(
            items, owner=owner, db=db
        )
    except Exception:
        logger.exception(
            "Fulfillment batch provider failed for order_ids=%s",
            [order.id for order, _prospect in items],
        )
