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


def test_confirming_returns_the_review_link_and_emails_nobody(call, prospect_id, address_emails):
    _summary, saved = _place(call, prospect_id, **ASK)

    assert "/review/" in saved["review_url"]
    assert "Not placed yet" in saved["message"]
    assert saved["order"]["status"] == "draft"
    assert address_emails == []
