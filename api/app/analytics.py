"""Privacy-safe gift analytics.

Address-page events record only the order, the sender, the event kind, the
channel (email link or redeem code), and the time. IP address, user agent,
device, and location are not stored.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .address_requests import is_expired_address_request
from .models import AddressLinkEventModel, GiftOrderModel

OPEN_DEBOUNCE = timedelta(seconds=30)
RECENT_LIMIT = 20
DAILY_OPEN_DAYS = 14
_CHANNELS = frozenset({"link", "redeem"})


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _percent(numerator: int, denominator: int) -> int | None:
    if denominator <= 0:
        return None
    return round((numerator / denominator) * 100)


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return round(ordered[mid], 2)
    return round((ordered[mid - 1] + ordered[mid]) / 2, 2)


def _hours_between(start: datetime | None, end: datetime | None) -> float | None:
    start_at = _aware(start)
    end_at = _aware(end)
    if start_at is None or end_at is None:
        return None
    seconds = (end_at - start_at).total_seconds()
    if seconds < 0:
        return None
    return seconds / 3600


def record_address_open(order: GiftOrderModel, channel: str, db: Session) -> bool:
    """Count one address-page open. Repeat loads within 30 seconds are ignored."""
    if channel not in _CHANNELS:
        return False
    now = datetime.now(UTC)
    latest = db.scalar(
        select(AddressLinkEventModel)
        .where(
            AddressLinkEventModel.order_id == order.id,
            AddressLinkEventModel.event_type == "open",
            AddressLinkEventModel.channel == channel,
        )
        .order_by(AddressLinkEventModel.created_at.desc())
        .limit(1)
    )
    if latest is not None:
        latest_at = _aware(latest.created_at)
        if latest_at is not None and latest_at > now - OPEN_DEBOUNCE:
            return False

    order.address_requested = True
    order.address_link_open_count = (order.address_link_open_count or 0) + 1
    if channel == "link":
        order.address_opens_via_link = (order.address_opens_via_link or 0) + 1
    else:
        order.address_opens_via_redeem = (order.address_opens_via_redeem or 0) + 1
    if order.address_link_first_opened_at is None:
        order.address_link_first_opened_at = now
    order.address_link_last_opened_at = now
    db.add(order)
    db.add(
        AddressLinkEventModel(
            order_id=order.id,
            owner_user_id=order.owner_user_id,
            event_type="open",
            channel=channel,
            created_at=now,
        )
    )
    db.commit()
    return True


def record_address_outcome(
    order: GiftOrderModel, event_type: str, channel: str, db: Session
) -> None:
    """Record a successful address submit or a gift decline."""
    if event_type not in {"submit", "decline"} or channel not in _CHANNELS:
        return
    now = datetime.now(UTC)
    order.address_requested = True
    if event_type == "submit":
        if order.address_submitted_at is not None:
            return
        order.address_submitted_at = now
        order.address_submitted_via = channel
    else:
        if order.address_declined_at is not None:
            return
        order.address_declined_at = now
    db.add(order)
    db.add(
        AddressLinkEventModel(
            order_id=order.id,
            owner_user_id=order.owner_user_id,
            event_type=event_type,
            channel=channel,
            created_at=now,
        )
    )
    db.commit()


def _in_window(value: datetime | None, cutoff: datetime | None) -> bool:
    if cutoff is None:
        return True
    aware = _aware(value)
    return aware is not None and aware >= cutoff


def summarize_analytics(
    db: Session,
    *,
    owner_user_id: int | None,
    days: int | None,
    include_names: bool,
) -> dict:
    """Aggregate gift and address-link activity.

    ``owner_user_id`` None means every sender (admin product view).
    """
    now = datetime.now(UTC)
    cutoff = now - timedelta(days=days) if days else None

    order_query = select(GiftOrderModel)
    if owner_user_id is not None:
        order_query = order_query.where(GiftOrderModel.owner_user_id == owner_user_id)
    orders = list(db.scalars(order_query).all())
    window_orders = [order for order in orders if _in_window(order.requested_at, cutoff)]

    event_query = select(AddressLinkEventModel)
    if owner_user_id is not None:
        event_query = event_query.where(AddressLinkEventModel.owner_user_id == owner_user_id)
    events = list(db.scalars(event_query.order_by(AddressLinkEventModel.created_at.desc())).all())
    window_events = [event for event in events if _in_window(event.created_at, cutoff)]

    open_events = [event for event in window_events if event.event_type == "open"]
    opened_order_ids = {event.order_id for event in open_events}

    address_orders = [order for order in window_orders if order.address_requested]
    offered = [
        order
        for order in address_orders
        if order.payment_status != "pending"
        or order.address_request_sent_at is not None
        or (order.address_link_open_count or 0) > 0
    ]
    opened_offered = [order for order in offered if (order.address_link_open_count or 0) > 0]

    submitted = [
        order
        for order in address_orders
        if order.address_submitted_at is not None
        or (
            bool((order.shipping_address or "").strip())
            and order.status not in {"canceled", "no_address"}
        )
    ]
    submitted_after_open = [
        order for order in opened_offered if order in submitted or order.address_submitted_at
    ]

    declined = [order for order in address_orders if order.address_declined_at is not None]
    waiting = [order for order in address_orders if order.status == "no_address"]
    opened_still_waiting = [
        order for order in waiting if (order.address_link_open_count or 0) > 0
    ]
    never_opened_waiting = [
        order
        for order in waiting
        if (order.address_link_open_count or 0) == 0
        and order.address_request_sent_at is not None
    ]
    expired_address_requests = [
        order for order in window_orders if is_expired_address_request(order)
    ]

    hours_to_open: list[float] = []
    hours_to_submit: list[float] = []
    for order in address_orders:
        start = order.address_request_sent_at or order.requested_at
        to_open = _hours_between(start, order.address_link_first_opened_at)
        if to_open is not None:
            hours_to_open.append(to_open)
        to_submit = _hours_between(
            order.address_link_first_opened_at, order.address_submitted_at
        )
        if to_submit is not None:
            hours_to_submit.append(to_submit)

    packs: dict[str, int] = {}
    for order in address_orders:
        packs[order.gift_id] = packs.get(order.gift_id, 0) + 1

    statuses: dict[str, int] = {}
    for order in window_orders:
        statuses[order.status] = statuses.get(order.status, 0) + 1

    daily_cutoff = now - timedelta(days=DAILY_OPEN_DAYS)
    daily_map: dict[str, dict[str, int | set[int]]] = {}
    for offset in range(DAILY_OPEN_DAYS - 1, -1, -1):
        day = (now - timedelta(days=offset)).date().isoformat()
        daily_map[day] = {"opens": 0, "orders": set()}
    for event in events:
        if event.event_type != "open":
            continue
        created = _aware(event.created_at)
        if created is None or created < daily_cutoff:
            continue
        day = created.date().isoformat()
        bucket = daily_map.get(day)
        if bucket is None:
            continue
        bucket["opens"] = int(bucket["opens"]) + 1
        orders_seen = bucket["orders"]
        assert isinstance(orders_seen, set)
        orders_seen.add(event.order_id)

    daily_opens = [
        {
            "date": day,
            "opens": int(bucket["opens"]),
            "gifts": len(bucket["orders"]) if isinstance(bucket["orders"], set) else 0,
        }
        for day, bucket in daily_map.items()
    ]

    names: dict[int, str] = {}
    if include_names:
        names = {order.id: order.recipient_name for order in orders}

    recent = []
    for event in window_events[:RECENT_LIMIT]:
        recent.append(
            {
                "order_id": event.order_id,
                "recipient_name": names.get(event.order_id) if include_names else None,
                "event_type": event.event_type,
                "channel": event.channel,
                "created_at": _aware(event.created_at),
            }
        )

    link_opens = len(open_events)
    gifts_opened = len(opened_order_ids)
    return {
        "days": days,
        "gifts_sent": len(window_orders),
        "address_requests": len(address_orders),
        "address_emails_sent": sum(
            1 for order in window_orders if order.address_request_sent_at is not None
        ),
        "followups_sent": sum(
            1 for order in window_orders if order.address_request_followup_sent_at is not None
        ),
        "link_opens": link_opens,
        "gifts_opened": gifts_opened,
        "repeat_opens": max(0, link_opens - gifts_opened),
        "opens_via_link": sum(1 for event in open_events if event.channel == "link"),
        "opens_via_redeem": sum(1 for event in open_events if event.channel == "redeem"),
        "address_links_offered": len(offered),
        "open_rate": _percent(len(opened_offered), len(offered)),
        "addresses_submitted": len(submitted),
        "submitted_via_link": sum(
            1 for order in address_orders if order.address_submitted_via == "link"
        ),
        "submitted_via_redeem": sum(
            1 for order in address_orders if order.address_submitted_via == "redeem"
        ),
        "submit_rate_of_opened": _percent(len(submitted_after_open), len(opened_offered)),
        "declined": len(declined),
        "opened_still_waiting": len(opened_still_waiting),
        "never_opened_waiting": len(never_opened_waiting),
        "expired_address_requests": len(expired_address_requests),
        "median_hours_to_first_open": _median(hours_to_open),
        "median_hours_open_to_submit": _median(hours_to_submit),
        "packs": packs,
        "statuses": statuses,
        "daily_opens": daily_opens,
        "recent": recent,
    }
