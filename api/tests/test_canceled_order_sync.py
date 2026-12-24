"""A canceled order stays canceled when it is viewed or a Stripe webhook repeats."""

from __future__ import annotations

import logging

import pytest

HELD_SESSION = {
    "id": "cs_test_created",
    "mode": "payment",
    "status": "complete",
    "payment_status": "unpaid",
    "payment_intent": {"id": "pi_test_123", "status": "requires_capture"},
    "amount_total": 100,
    "currency": "usd",
    "metadata": {"defer_capture": "true"},
}
# Stripe keeps the session "complete" after the hold is released.
RELEASED_SESSION = {**HELD_SESSION, "payment_intent": {"id": "pi_test_123", "status": "canceled"}}
PAID_SESSION = {
    **HELD_SESSION,
    "payment_status": "paid",
    "payment_intent": {"id": "pi_test_123", "status": "succeeded"},
}


@pytest.fixture
def sent(monkeypatch) -> list[str]:
    """Names of the emails sent, in order."""
    import app.fulfillment as fulfillment
    import app.stripe_payments as sp

    calls: list[str] = []
    monkeypatch.setattr(
        sp, "send_recipient_address_request", lambda **kw: calls.append("recipient")
    )
    monkeypatch.setattr(sp, "send_orderer_receipt", lambda **kw: calls.append("receipt"))
    monkeypatch.setattr(
        fulfillment, "send_new_order_notification", lambda **kw: calls.append("ops") or True
    )
    return calls


@pytest.fixture(params=["website", "mcp"])
def view(request, auth_client):
    """Open an order the way the seller does and return (payment_status, status)."""
    created = auth_client.post("/api-keys", json={"name": "MCP key"})
    headers = {"Authorization": f"Bearer {created.json()['api_key']}"}

    def _view(order_id: int) -> tuple[str, str]:
        if request.param == "website":
            res = auth_client.get(f"/gift-orders/{order_id}")
            assert res.status_code == 200, res.text
            body = res.json()
        else:
            res = auth_client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "get_gift_order", "arguments": {"order_id": order_id}},
                },
            )
            assert res.status_code == 200, res.text
            body = res.json()["result"]["structuredContent"]
        return body["payment_status"], body["status"]

    return _view


@pytest.fixture
def address_order(auth_client, prospect_id, stripe_stub) -> dict:
    res = auth_client.post(
        "/gift-orders",
        json={
            "prospect_id": prospect_id,
            "gift_id": "cookies-4",
            "recipient_name": "Dana Buyer",
            "note": "Thanks for the great meeting!",
            "request_recipient_address": True,
            "recipient_email": "dana@example.com",
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def _webhook(session: dict) -> None:
    import app.stripe_payments as sp
    from app.db import SessionLocal

    with SessionLocal() as db:
        sp.fulfill_order_from_checkout_session(session, db)


def _set_order(order_id: int, **values) -> None:
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        order = db.get(GiftOrderModel, order_id)
        for key, value in values.items():
            setattr(order, key, value)
        db.commit()


def _saved(order_id: int) -> tuple[str, str]:
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        order = db.get(GiftOrderModel, order_id)
        return order.payment_status, order.status


def _decline(auth_client, order: dict) -> None:
    res = auth_client.post(f"/public/redeem/{order['redeem_code']}/decline")
    assert res.status_code == 200, res.text
    assert _saved(order["id"]) == ("canceled", "canceled")


def test_viewing_a_declined_order_leaves_it_canceled(
    auth_client, address_order, stripe_stub, sent, view, caplog
):
    _webhook(HELD_SESSION)
    assert sent == ["recipient", "ops"]
    _decline(auth_client, address_order)
    sent.clear()
    stripe_stub.retrieved_session = RELEASED_SESSION

    with caplog.at_level(logging.WARNING, logger="app.stripe_payments"):
        assert view(address_order["id"]) == ("canceled", "canceled")

    assert _saved(address_order["id"]) == ("canceled", "canceled")
    assert sent == []
    # The released hold is the one on record, so there is nothing to warn about.
    assert "canceled order" not in caplog.text


def test_viewing_an_order_canceled_before_checkout_does_not_email_the_recipient(
    admin_client, address_order, stripe_stub, sent, view
):
    res = admin_client.patch(
        f"/admin/gift-orders/{address_order['id']}", json={"status": "canceled"}
    )
    assert res.status_code == 200, res.text
    stripe_stub.retrieved_session = HELD_SESSION

    assert view(address_order["id"]) == ("pending", "canceled")
    assert sent == []


def test_repeated_webhook_leaves_a_declined_order_canceled(auth_client, address_order, sent):
    _webhook(HELD_SESSION)
    _decline(auth_client, address_order)
    sent.clear()

    _webhook(HELD_SESSION)

    assert _saved(address_order["id"]) == ("canceled", "canceled")
    assert sent == []


def test_late_webhook_leaves_a_canceled_order_canceled_and_logs_the_hold(
    admin_client, address_order, sent, caplog
):
    admin_client.patch(f"/admin/gift-orders/{address_order['id']}", json={"status": "canceled"})

    with caplog.at_level(logging.WARNING, logger="app.stripe_payments"):
        _webhook(HELD_SESSION)

    assert _saved(address_order["id"]) == ("pending", "canceled")
    assert sent == []
    assert f"canceled order_id={address_order['id']}" in caplog.text
    assert "pi_test_123" in caplog.text


@pytest.mark.parametrize(
    ("status", "status_after"),
    [
        ("canceled", "canceled"),
        # Hold expired but the order was not canceled: the seller can pay again.
        ("pending_payment", "queued"),
    ],
)
def test_money_taken_after_a_cancel_still_shows_as_paid(
    address_order, stripe_stub, sent, view, status, status_after
):
    _set_order(address_order["id"], payment_status="canceled", status=status)
    stripe_stub.retrieved_session = PAID_SESSION

    assert view(address_order["id"]) == ("paid", status_after)
    assert sent == ["receipt", "ops"]


@pytest.mark.parametrize(
    ("session", "expected", "emails"),
    [
        (HELD_SESSION, ("authorized", "no_address"), ["recipient", "ops"]),
        (PAID_SESSION, ("paid", "queued"), ["receipt", "ops"]),
    ],
)
def test_viewing_an_unpaid_order_still_syncs(
    address_order, stripe_stub, sent, view, session, expected, emails
):
    stripe_stub.retrieved_session = session

    assert view(address_order["id"]) == expected
    assert _saved(address_order["id"]) == expected
    assert sent == emails


@pytest.mark.parametrize("hold", ["canceled", "requires_payment_method"])
def test_finished_checkout_without_a_live_hold_is_not_authorized(
    address_order, stripe_stub, sent, view, hold
):
    stripe_stub.retrieved_session = {
        **HELD_SESSION,
        "payment_intent": {"id": "pi_test_123", "status": hold},
    }

    assert view(address_order["id"]) == ("pending", "no_address")
    assert _saved(address_order["id"]) == ("pending", "no_address")
    assert sent == []


def test_finished_checkout_with_nothing_to_pay_is_authorized(
    address_order, stripe_stub, sent, view
):
    stripe_stub.retrieved_session = {
        **HELD_SESSION,
        "payment_status": "no_payment_required",
        "payment_intent": None,
    }

    assert view(address_order["id"]) == ("authorized", "no_address")
    assert sent == ["recipient", "ops"]
