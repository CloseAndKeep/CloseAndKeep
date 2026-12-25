"""Copy of the payment emails: auto-order Checkout kinds and the ops refund alert."""

from __future__ import annotations

import pytest


@pytest.fixture
def sent(monkeypatch) -> list[dict]:
    import app.order_email as order_email

    calls: list[dict] = []
    monkeypatch.setattr(order_email, "_send", lambda **kwargs: calls.append(kwargs) or True)
    return calls


def _auto_order_email(kind: str) -> None:
    from app.order_email import send_auto_order_checkout

    send_auto_order_checkout(
        to_email="Seller@Example.com",
        prospect_name="Dana",
        gift_label="4 cookies",
        checkout_url="https://checkout.stripe.test/pay/cs_test",
        order_url="https://example.com/orders/7",
        kind=kind,
    )


@pytest.mark.parametrize(
    ("kind", "subject", "says"),
    [
        ("pay", "Complete payment — cookies for Dana", "Complete payment to send this gift."),
        ("add_card", "Add your card — cookies for Dana", "Add your card so we can send this gift."),
        ("declined", "Payment needed — cookies for Dana", "Your card on file couldn't be charged."),
    ],
)
def test_auto_order_checkout_email_says_why_the_seller_is_needed(sent, kind, subject, says):
    _auto_order_email(kind)

    (email,) = sent
    assert email["to"] == "seller@example.com"
    assert email["subject"] == subject
    assert says in email["text_body"]
    assert "https://checkout.stripe.test/pay/cs_test" in email["html_body"]


def test_paid_after_cancel_alert_goes_to_ops(sent, monkeypatch):
    from app.config import settings
    from app.order_email import send_ops_paid_after_cancel

    monkeypatch.setattr(settings, "order_notification_to", ["ops@example.com"])

    assert send_ops_paid_after_cancel(
        order_id=7, placed_by_email="seller@example.com", payment_intent_id="pi_test_late"
    )

    (email,) = sent
    assert email["to"] == ["ops@example.com"]
    assert email["subject"] == "Refund needed — order #7 was paid after it was canceled"
    assert "pi_test_late" in email["text_body"]


def test_legacy_checkout_alert_goes_to_ops(sent, monkeypatch):
    from app.config import settings
    from app.order_email import send_ops_legacy_checkout_completed

    monkeypatch.setattr(settings, "order_notification_to", ["ops@example.com"])

    assert send_ops_legacy_checkout_completed(
        session_id="cs_test_old",
        payment_intent_id="pi_test_old",
        gift_order_ids=[7, 8],
        amount_total=2400,
        currency="usd",
        payment_status="unpaid",
    )

    (email,) = sent
    assert email["to"] == ["ops@example.com"]
    assert email["subject"] == "Action needed — an old Stripe Checkout was completed (cs_test_old)"
    for text in ("pi_test_old", "7, 8", "24.00 USD", "unpaid"):
        assert text in email["text_body"]
    # Only steps ops can take: there is no way to mark an order paid in admin.
    assert "Mark them paid" not in email["text_body"]
    assert (
        "In the Stripe Dashboard, refund the payment, or cancel it if it is an uncaptured hold. "
        "Then cancel the orders in admin and ask the seller to place them again."
    ) in email["text_body"]
