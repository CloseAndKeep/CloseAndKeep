"""Retry queue for "Ready to fulfill" emails to the team."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .models import GiftOrderModel, NotifyDeadLetterModel, UserModel
from .order_email import send_ready_to_fulfill
from .stripe_payments import _gift_label

READY_CONTEXT = "ready-to-fulfill"
MAX_NOTIFY_ATTEMPTS = 8
ERROR_MAX = 1000


def still_needs_ready_email(gift: GiftOrderModel) -> bool:
    """False once someone has charged the gift, sent it or canceled it."""
    if gift.status == "queued" and gift.paid_at and gift.ready_notified_at:
        return gift.ready_notified_at >= gift.paid_at
    return gift.status in {"ready", "queued"}


def send_ready_email(gift: GiftOrderModel, db: Session) -> bool:
    return send_ready_to_fulfill(
        order_id=gift.id,
        gift_label=_gift_label(gift.gift_id),
        recipient_name=gift.recipient_name,
        shipping_address=gift.shipping_address or "",
        note=gift.note,
        placed_by_email=db.get(UserModel, gift.owner_user_id).email,
        is_paid=gift.payment_status == "paid",
        admin_url=f"{settings.web_base_url.rstrip('/')}/admin/orders/{gift.id}",
    )


def record_ready_email_failure(gift: GiftOrderModel, error: str, db: Session) -> None:
    """Queue the email for the retry job."""
    row = db.scalar(
        select(NotifyDeadLetterModel).where(
            NotifyDeadLetterModel.order_id == gift.id,
            NotifyDeadLetterModel.context == READY_CONTEXT,
        )
    ) or NotifyDeadLetterModel(order_id=gift.id, context=READY_CONTEXT)
    # A gift can become ready again after its card is fixed, so start over.
    row.status = "pending"
    row.attempt_count = 1
    row.last_error = error[:ERROR_MAX]
    row.last_attempt_at = datetime.now(UTC)
    db.add(row)
    db.commit()


def list_ops_notify_dead_letters(db: Session, *, limit: int = 50) -> dict:
    """Tiny internal list of pending/failed ops notify rows (not a seller view)."""
    cap = max(1, min(int(limit), 200))
    rows = db.scalars(
        select(NotifyDeadLetterModel)
        .where(NotifyDeadLetterModel.status.in_(["pending", "failed"]))
        .order_by(NotifyDeadLetterModel.created_at.desc())
        .limit(cap)
    ).all()
    return {
        "items": [
            {
                "id": row.id,
                "order_id": row.order_id,
                "context": row.context,
                "status": row.status,
                "attempt_count": row.attempt_count,
                "last_error": row.last_error,
                "last_attempt_at": (
                    row.last_attempt_at.isoformat() if row.last_attempt_at else None
                ),
            }
            for row in rows
        ]
    }
