"""Saved-card charges whose answer never came.

The order page, Complete checkout, cancel and the MCP order lookup reconcile the
orders they touch. This sweep covers the charges nobody looks at, such as one made
when a recipient gave their address. It goes through the same throttled
reconcile_saved_card_charge, so it is safe alongside page views.

Run via cron:
  python -m app.jobs.saved_card_reconcile

Or POST /internal/jobs/saved-card-reconcile with CRON_SECRET.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import SessionLocal
from ..models import GiftOrderModel
from ..stripe_payments import reconcile_saved_card_charge

logger = logging.getLogger(__name__)


def reconcile_saved_card_charges(db: Session) -> dict[str, int]:
    """Reconcile every saved-card charge in flight, once per charge."""
    in_flight = GiftOrderModel.saved_card_charge_started_at.is_not(None)
    candidates = db.scalars(select(GiftOrderModel).where(in_flight).order_by(GiftOrderModel.id)).all()
    # One charge covers every order with its key, and reconciling one of them settles
    # the group, so each charge is reconciled through one order. A claim with no key
    # yet belongs to its order alone.
    charges: dict[object, GiftOrderModel] = {}
    for order in candidates:
        charges.setdefault(order.saved_card_charge_key or ("order", order.id), order)
    reconcile_saved_card_charge(list(charges.values()), db)
    candidate_ids = [o.id for o in candidates]
    still_in_flight = db.scalars(
        select(GiftOrderModel.id).where(GiftOrderModel.id.in_(candidate_ids), in_flight)
    ).all()
    return {
        "candidates": len(candidate_ids),
        "settled": len(candidate_ids) - len(still_in_flight),
    }


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    with SessionLocal() as db:
        result = reconcile_saved_card_charges(db)
    logger.info("Saved-card charge reconcile: %s", result)


if __name__ == "__main__":
    main()
