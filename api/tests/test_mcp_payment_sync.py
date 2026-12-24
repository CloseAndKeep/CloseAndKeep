"""MCP get_gift_order reconciles payment status from Stripe, like the website."""

from __future__ import annotations

import logging

import pytest
import stripe
from conftest import create_order, create_prospect, mark_order_paid_db, signup

PAID_SESSION = {
    "id": "cs_test_created",
    "status": "complete",
    "payment_status": "paid",
    "amount_total": 100,
    "currency": "usd",
}


@pytest.fixture
def session_retrieves(stripe_stub, monkeypatch) -> list[str]:
    """Record the Checkout Session ids looked up in Stripe."""
    calls: list[str] = []

    def _retrieve(session_id, **kwargs):
        calls.append(session_id)
        return stripe_stub._session_retrieve(session_id, **kwargs)

    monkeypatch.setattr(stripe.checkout.Session, "retrieve", staticmethod(_retrieve))
    return calls


def _api_key_headers(client) -> dict:
    created = client.post("/api-keys", json={"name": "MCP key"})
    assert created.status_code == 201, created.text
    return {"Authorization": f"Bearer {created.json()['api_key']}"}


@pytest.fixture
def mcp_headers(auth_client) -> dict:
    return _api_key_headers(auth_client)


def _call_message(order_id: int, req_id: int = 1) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "tools/call",
        "params": {"name": "get_gift_order", "arguments": {"order_id": order_id}},
    }


def _get_order(client, headers: dict, order_id: int) -> dict:
    res = client.post("/mcp", headers=headers, json=_call_message(order_id))
    assert res.status_code == 200, res.text
    return res.json()["result"]


def _saved_status(order_id: int) -> tuple[str, str]:
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        order = db.get(GiftOrderModel, order_id)
        return order.payment_status, order.status


def test_paid_in_stripe_but_pending_locally_is_reported_paid(
    auth_client, prospect_id, stripe_stub, mcp_headers
):
    order = create_order(auth_client, prospect_id)
    stripe_stub.retrieved_session = PAID_SESSION

    result = _get_order(auth_client, mcp_headers, order["id"])

    assert result["isError"] is False
    assert result["structuredContent"] == {
        "id": order["id"],
        "prospect_id": prospect_id,
        "gift_id": "cookies-4",
        "recipient_name": "Dana Buyer",
        "note": "Thanks for the great meeting!",
        "status": "queued",
        "payment_status": "paid",
        "recipient_email": order["recipient_email"],
    }
    assert _saved_status(order["id"]) == ("paid", "queued")


def test_unpaid_in_stripe_stays_pending(
    auth_client, prospect_id, mcp_headers, session_retrieves
):
    order = create_order(auth_client, prospect_id)

    result = _get_order(auth_client, mcp_headers, order["id"])

    assert session_retrieves == ["cs_test_created"]
    assert result["structuredContent"]["payment_status"] == "pending"
    assert result["structuredContent"]["status"] == "pending_payment"


def test_address_request_hold_is_reported_authorized(
    auth_client, prospect_id, stripe_stub, mcp_headers
):
    created = auth_client.post(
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
    assert created.status_code == 201, created.text
    order_id = created.json()["id"]
    assert _saved_status(order_id) == ("pending", "no_address")
    stripe_stub.retrieved_session = {
        "id": "cs_test_created",
        "status": "complete",
        "payment_status": "unpaid",
        "payment_intent": {"id": "pi_test_123", "status": "requires_capture"},
        "amount_total": 100,
        "currency": "usd",
        "metadata": {"defer_capture": "true"},
    }

    result = _get_order(auth_client, mcp_headers, order_id)

    assert result["structuredContent"]["payment_status"] == "authorized"
    assert result["structuredContent"]["status"] == "no_address"
    assert _saved_status(order_id) == ("authorized", "no_address")


def test_canceled_order_is_not_revived(
    auth_client, prospect_id, stripe_stub, mcp_headers, session_retrieves
):
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    order = create_order(auth_client, prospect_id)
    with SessionLocal() as db:
        record = db.get(GiftOrderModel, order["id"])
        record.payment_status = "canceled"
        record.status = "canceled"
        db.commit()
    # An expired address hold: checkout completed, then the hold was released.
    stripe_stub.retrieved_session = {
        "id": "cs_test_created",
        "status": "complete",
        "payment_status": "unpaid",
        "payment_intent": {"id": "pi_test_123", "status": "canceled"},
        "amount_total": 100,
        "currency": "usd",
        "metadata": {"defer_capture": "true"},
    }

    result = _get_order(auth_client, mcp_headers, order["id"])

    assert result["structuredContent"]["payment_status"] == "canceled"
    assert result["structuredContent"]["status"] == "canceled"
    assert session_retrieves == []
    assert _saved_status(order["id"]) == ("canceled", "canceled")


def test_already_paid_order_makes_no_stripe_call(
    auth_client, prospect_id, mcp_headers, session_retrieves
):
    order = create_order(auth_client, prospect_id)
    mark_order_paid_db(order["id"])

    result = _get_order(auth_client, mcp_headers, order["id"])

    assert result["structuredContent"]["payment_status"] == "paid"
    assert session_retrieves == []


def test_other_users_order_is_not_found_and_not_synced(
    auth_client, make_client, stripe_stub, mcp_headers, session_retrieves
):
    other = signup(make_client(), "other@example.com")
    prospect = create_prospect(other, email="other-buyer@example.com")
    order = create_order(other, prospect["id"])
    stripe_stub.retrieved_session = PAID_SESSION

    result = _get_order(auth_client, mcp_headers, order["id"])

    assert result["isError"] is True
    assert result["content"][0]["text"] == "Order not found."
    assert session_retrieves == []
    assert _saved_status(order["id"]) == ("pending", "pending_payment")


def test_stripe_error_falls_back_to_saved_status(
    auth_client, prospect_id, stripe_stub, mcp_headers, monkeypatch, caplog
):
    order = create_order(auth_client, prospect_id)
    stripe_stub.retrieved_session = PAID_SESSION
    attempts: list[str] = []

    def _fail_once(session_id, **kwargs):
        attempts.append(session_id)
        if len(attempts) == 1:
            raise stripe.error.APIConnectionError("Stripe is unreachable")
        return stripe_stub._session_retrieve(session_id, **kwargs)

    monkeypatch.setattr(stripe.checkout.Session, "retrieve", staticmethod(_fail_once))

    # A JSON-RPC batch shares one DB session, so the second call proves the
    # session still reads and writes after the failed sync.
    with caplog.at_level(logging.ERROR, logger="app.mcp_tools"):
        res = auth_client.post(
            "/mcp",
            headers=mcp_headers,
            json=[_call_message(order["id"], 1), _call_message(order["id"], 2)],
        )

    assert res.status_code == 200, res.text
    first, second = (message["result"] for message in res.json())
    assert first["isError"] is False
    assert first["structuredContent"]["payment_status"] == "pending"
    assert f"Stripe payment sync failed for order_id={order['id']}" in caplog.text
    assert second["structuredContent"]["payment_status"] == "paid"
    assert _saved_status(order["id"]) == ("paid", "queued")


def test_stripe_not_configured_falls_back_to_saved_status(
    auth_client, prospect_id, stripe_stub, mcp_headers, monkeypatch
):
    import app.stripe_payments as sp

    order = create_order(auth_client, prospect_id)
    monkeypatch.setattr(sp.settings, "stripe_secret_key", "")

    result = _get_order(auth_client, mcp_headers, order["id"])

    assert result["isError"] is False
    assert result["structuredContent"]["payment_status"] == "pending"
