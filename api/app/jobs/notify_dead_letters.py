"""Retry "Ready to fulfill" emails to the team that failed.

Run via cron:
  python -m app.jobs.notify_dead_letters

Or POST /internal/jobs/notify-dead-letters with CRON_SECRET.
GET the same path for a tiny pending/failed list (ops only).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..db import SessionLocal
from ..models import GiftOrderModel, NotifyDeadLetterModel
from ..notify_dead_letter import (
    ERROR_MAX,
    MAX_NOTIFY_ATTEMPTS,
    READY_CONTEXT,
    send_ready_email,
    still_needs_ready_email,
)

logger = logging.getLogger(__name__)


def retry_notify_dead_letters(
    db: Session,
    *,
    min_interval: timedelta = timedelta(minutes=5),
    max_attempts: int = MAX_NOTIFY_ATTEMPTS,
) -> dict[str, int]:
    """Re-send pending emails and mark each sent, or count the attempt."""
    now = datetime.now(UTC)
    cap = max(1, int(max_attempts))
    candidates = db.scalars(
        select(NotifyDeadLetterModel).where(
            NotifyDeadLetterModel.status == "pending",
            NotifyDeadLetterModel.context == READY_CONTEXT,
            NotifyDeadLetterModel.attempt_count < cap,
        )
    ).all()

    retried = 0
    sent = 0
    failed = 0
    skipped = 0

    for row in candidates:
        last = row.last_attempt_at
        if last is not None and min_interval.total_seconds() > 0:
            if last.tzinfo is None:
                last = last.replace(tzinfo=UTC)
            if last > now - min_interval:
                skipped += 1
                continue

        result = db.execute(
            update(NotifyDeadLetterModel)
            .where(
                NotifyDeadLetterModel.id == row.id,
                NotifyDeadLetterModel.status == "pending",
                NotifyDeadLetterModel.attempt_count < cap,
            )
            .values(
                attempt_count=NotifyDeadLetterModel.attempt_count + 1,
                last_attempt_at=now,
            )
        )
        db.commit()
        if result.rowcount == 0:
            skipped += 1
            continue

        db.refresh(row)
        retried += 1
        error: str | None = None
        ok = False
        try:
            order = db.get(GiftOrderModel, row.order_id)
            if order is None or not still_needs_ready_email(order):
                row.status = "skipped"
                db.add(row)
                db.commit()
                skipped += 1
                continue
            ok = send_ready_email(order, db)
        except Exception as exc:
            logger.exception(
                "Ready-to-fulfill retry failed for order_id=%s", row.order_id
            )
            ok = False
            error = f"{type(exc).__name__}: {exc}"

        if ok is True:
            row.status = "sent"
            row.last_error = None
            sent += 1
        else:
            row.last_error = (error or "Ready-to-fulfill email was not accepted")[:ERROR_MAX]
            if row.attempt_count >= cap:
                row.status = "failed"
                failed += 1
        db.add(row)
        db.commit()

    pending = db.scalar(
        select(func.count(NotifyDeadLetterModel.id)).where(
            NotifyDeadLetterModel.status == "pending",
            NotifyDeadLetterModel.context == READY_CONTEXT,
        )
    )
    return {
        "retried": retried,
        "sent": sent,
        "failed": failed,
        "skipped": skipped,
        "candidates": len(candidates),
        "pending": int(pending or 0),
    }


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    with SessionLocal() as db:
        result = retry_notify_dead_letters(db)
    logger.info("Notify dead letters: %s", result)


if __name__ == "__main__":
    main()
