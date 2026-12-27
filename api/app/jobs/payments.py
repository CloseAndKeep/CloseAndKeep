"""Payment housekeeping. Never starts a charge.

Run via cron:
  python -m app.jobs.payments

Or POST /internal/jobs/payments with CRON_SECRET.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from ..cards import delete_unneeded_cards
from ..charges import (
    cancel_gifts_with_no_new_card,
    recheck_ready_gifts,
    retry_card_problem_emails,
    settle_stuck_charges,
)
from ..db import SessionLocal
from ..placements import cancel_expired_drafts, retry_unsent_address_requests

logger = logging.getLogger(__name__)


def run_payment_housekeeping(db: Session) -> dict:
    return {
        "charges_checked": settle_stuck_charges(db),
        "ready_gifts_rechecked": recheck_ready_gifts(db),
        "card_emails_retried": retry_card_problem_emails(db),
        "canceled_without_new_card": cancel_gifts_with_no_new_card(db),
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
