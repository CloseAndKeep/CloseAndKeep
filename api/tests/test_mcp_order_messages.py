"""What the AI is told about payment and the address email when an order is placed."""

from __future__ import annotations

import pytest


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


ASK = {"request_recipient_address": True}
SHIP = {
    "shipping_street": "123 Main St",
    "shipping_city": "Springfield",
    "shipping_state": "IL",
    "shipping_postal_code": "62704",
}


def test_address_request_is_emailed_and_paid_later(
    call, prospect_id, stripe_stub, address_emails
):
    summary, placed = _place(call, prospect_id, **ASK)

    assert "You pay after the address arrives. We'll email you a link." in summary.splitlines()
    assert placed["checkout_url"] is None
    assert placed["message"] == (
        "We emailed dana@example.com to ask for the shipping address. Nothing is charged yet. "
        "When the address arrives, we'll email the seller a link to pay, and the gift ships "
        "after that."
    )
    # The facts behind the message.
    assert address_emails == ["dana@example.com"]
    assert stripe_stub.session_create_calls == []


def test_full_address_returns_our_pay_link(call, prospect_id, stripe_stub, address_emails):
    summary, placed = _place(call, prospect_id, **SHIP)

    assert "/pay/" in placed["checkout_url"]
    assert "stripe" not in placed["checkout_url"]
    assert placed["message"] == (
        "The gift is not paid for yet. Paying at checkout_url charges the card right away, "
        "and the gift is then queued."
    )
    assert "After confirm you will get a link to pay on Stripe Checkout." in summary.splitlines()
    assert address_emails == []
