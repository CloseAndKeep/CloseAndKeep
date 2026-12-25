"""What the AI is told about payment and the address email when an order is placed."""

from __future__ import annotations

import pytest
from conftest import save_card_db


@pytest.fixture
def call(auth_client, make_client, stripe_stub):
    created = auth_client.post("/api-keys", json={"name": "MCP key"})
    headers = {"Authorization": f"Bearer {created.json()['api_key']}"}
    mcp_client = make_client()

    def _call(name: str, arguments: dict) -> dict:
        res = mcp_client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )
        assert res.status_code == 200, res.text
        result = res.json()["result"]
        assert result["isError"] is False, result
        return result["structuredContent"]

    return _call


@pytest.fixture
def address_emails(monkeypatch) -> list[str]:
    import app.stripe_payments as sp

    sent: list[str] = []
    monkeypatch.setattr(
        sp, "send_recipient_address_request", lambda **kw: sent.append(kw["recipient_email"])
    )
    return sent


def _place(call, prospect_id: int, **details) -> tuple[str, dict]:
    """Draft and confirm; return the draft summary and the confirm result."""
    draft = call(
        "draft_gift_order",
        {
            "prospect_id": prospect_id,
            "gift_id": "cookies-4",
            "recipient_name": "Dana Buyer",
            "note": "Thanks for the demo!",
            **details,
        },
    )
    return draft["summary"], call("confirm_gift_order", {"draft_id": draft["draft_id"]})


def _pay_link(placed: dict) -> str:
    """The seller gets our /pay link, not Stripe's URL."""
    from app.config import settings
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        token = db.get(GiftOrderModel, placed["order"]["id"]).pay_token
    assert token
    return f"{settings.web_base_url}/pay/{token}"


ASK = {"request_recipient_address": True}
SHIP = {
    "shipping_street": "123 Main St",
    "shipping_city": "Springfield",
    "shipping_state": "IL",
    "shipping_postal_code": "62704",
}


def test_address_request_without_card_on_file(call, prospect_id, stripe_stub, address_emails):
    summary, placed = _place(call, prospect_id, **ASK)

    assert placed["checkout_url"] == _pay_link(placed)
    assert placed["message"] == (
        "Pay at checkout_url to save your card. The recipient is then emailed for their "
        "shipping address, and the card is charged when they give it."
    )
    assert (
        "After confirm you will get a Stripe Checkout link to pay and save your card."
        in summary.splitlines()
    )
    # The facts behind the message.
    assert address_emails == []
    assert stripe_stub.session_create_calls[0]["mode"] == "setup"


def test_full_address_without_card_on_file(call, prospect_id, stripe_stub):
    summary, placed = _place(call, prospect_id, **SHIP)

    assert placed["checkout_url"] == _pay_link(placed)
    assert placed["message"] == (
        "Pay at checkout_url. Checkout charges and saves your card, and the gift is then queued."
    )
    assert (
        "After confirm you will get a Stripe Checkout link to pay and save your card."
        in summary.splitlines()
    )
    assert stripe_stub.session_create_calls[0]["mode"] == "payment"


def test_full_address_with_card_on_file(call, prospect_id, stripe_stub):
    save_card_db("seller@example.com")
    summary, placed = _place(call, prospect_id, **SHIP)

    assert placed["checkout_url"] is None
    assert placed["message"] == "Charged to your card on file. The gift is queued."
    assert placed["order"]["payment_status"] == "paid"
    assert placed["order"]["status"] == "queued"
    assert "Your card on file is charged when you confirm." in summary.splitlines()
    assert stripe_stub.session_create_calls == []
    assert len(stripe_stub.payment_intent_create_calls) == 1


def test_address_request_with_card_on_file(call, prospect_id, stripe_stub, address_emails):
    save_card_db("seller@example.com")
    summary, placed = _place(call, prospect_id, **ASK)

    assert placed["checkout_url"] is None
    assert placed["message"] == (
        "The recipient was emailed for their shipping address. Your card on file is charged "
        "when they give it."
    )
    assert "Your card on file is charged when they give the address." in summary.splitlines()
    assert address_emails == ["dana@example.com"]
    assert stripe_stub.session_create_calls == []
    assert stripe_stub.payment_intent_create_calls == []


def test_charge_outcome_unknown_waits_for_stripe(call, prospect_id, stripe_stub):
    save_card_db("seller@example.com")
    stripe_stub.lose_charge_response()

    _summary, placed = _place(call, prospect_id, **SHIP)

    assert placed["checkout_url"] is None
    assert placed["order"]["payment_status"] == "pending"
    assert placed["message"] == (
        "Your card on file is being charged. The gift is queued once Stripe confirms the payment."
    )
