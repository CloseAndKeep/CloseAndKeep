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


@pytest.fixture
def monthly_billing(auth_client) -> None:
    from app.db import SessionLocal
    from app.models import UserModel

    with SessionLocal() as db:
        user = db.get(UserModel, auth_client.get("/auth/me").json()["user_id"])
        user.billing_mode = "monthly"
        user.stripe_customer_id = "cus_test_123"
        user.stripe_default_payment_method_id = "pm_test_card"
        db.commit()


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


def test_address_request_with_checkout(call, prospect_id, stripe_stub, address_emails):
    summary, placed = _place(call, prospect_id, **ASK)

    assert placed["checkout_url"]
    assert placed["message"] == (
        "The recipient has not been emailed yet. They are emailed for a shipping address "
        "once the seller finishes Stripe Checkout. Checkout places a hold on the card, not "
        "a charge. The card is charged when the recipient gives an address. If they decline, "
        "the hold is released."
    )
    assert (
        "After confirm you will get a Stripe Checkout link. Checkout holds your card and then "
        "the address email goes out. Your card is charged when they give an address."
    ) in summary.splitlines()
    # The facts behind the message.
    assert address_emails == []
    params = stripe_stub.session_create_calls[-1]
    assert params["payment_intent_data"] == {"capture_method": "manual"}


def test_full_address_with_checkout(call, prospect_id, stripe_stub):
    summary, placed = _place(call, prospect_id, **SHIP)

    assert placed["checkout_url"]
    assert placed["message"] == (
        "The gift is not paid for yet. Paying on the Stripe Checkout link charges the card "
        "right away, and the gift is then queued."
    )
    assert "After confirm you will get a Stripe Checkout link to pay." in summary.splitlines()
    assert "payment_intent_data" not in stripe_stub.session_create_calls[-1]


def test_address_request_with_monthly_billing(call, prospect_id, address_emails, monthly_billing):
    summary, placed = _place(call, prospect_id, **ASK)

    assert placed["checkout_url"] is None
    assert placed["message"] == (
        "Monthly billing is on, so there is no Checkout link. The recipient has been emailed "
        "for a shipping address, and the gift is queued when they give one."
    )
    assert "confirming will email the recipient right away without a Stripe Checkout click" in summary
    assert address_emails == ["dana@example.com"]
    assert placed["order"]["status"] == "no_address"


def test_full_address_with_monthly_billing(call, prospect_id, monthly_billing):
    summary, placed = _place(call, prospect_id, **SHIP)

    assert placed["checkout_url"] is None
    assert placed["message"] == (
        "Monthly billing is on; the gift was queued without a Checkout link."
    )
    assert "confirming will queue the gift without a Stripe Checkout click" in summary
    assert placed["order"]["status"] == "queued"
