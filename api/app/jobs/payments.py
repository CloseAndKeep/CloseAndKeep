"""Payment housekeeping. Never charges a card.

Run via cron:
  python -m app.jobs.payments

Or POST /internal/jobs/payments with CRON_SECRET.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from ..cards import delete_unneeded_cards
from ..db import SessionLocal
from ..placements import cancel_expired_drafts, retry_unsent_address_requests

logger = logging.getLogger(__name__)


def run_payment_housekeeping(db: Session) -> dict:
    return {
        "expired_drafts": cancel_expired_drafts(db),
        "address_emails_retried": retry_unsent_address_requests(db),
        "cards": delete_unneeded_cards(db),
    }


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    with SessionLocal() as db:
        result = run_payment_housekeeping(db)
    logger.info("Payment housekeeping: %s", result)


if __name__ == "__main__":
    main()
