"""Viewing an order records a paid Stripe Checkout, even when the order was canceled."""

from __future__ import annotations

import pytest
from conftest import create_order


@pytest.fixture
def sent(monkeypatch) -> list[str]:
    """Names of the emails sent, in order."""
    import app.fulfillment as fulfillment
    import app.stripe_payments as sp

    calls: list[str] = []
    monkeypatch.setattr(sp, "send_orderer_receipt", lambda **kw: calls.append("receipt"))
    monkeypatch.setattr(sp, "send_ops_paid_after_cancel", lambda **kw: calls.append("refund"))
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
def order(auth_client, prospect_id, stripe_stub) -> dict:
    return create_order(auth_client, prospect_id)


def _set_order(order_id: int, **values) -> None:
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order_id)
        for key, value in values.items():
            setattr(row, key, value)
        db.commit()


def _saved(order_id: int) -> tuple[str, str]:
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order_id)
        return row.payment_status, row.status


def test_money_taken_after_a_cancel_asks_ops_to_refund(order, stripe_stub, sent, view):
    _set_order(order["id"], payment_status="canceled", status="canceled")
    stripe_stub.complete_session()

    assert view(order["id"]) == ("paid", "canceled")
    # No receipt and no fulfillment for a canceled order: ops refunds it.
    assert sent == ["refund"]
    view(order["id"])
    assert sent == ["refund"]


def test_viewing_an_unpaid_order_still_syncs(order, stripe_stub, sent, view):
    stripe_stub.complete_session()

    assert view(order["id"]) == ("paid", "queued")
    assert _saved(order["id"]) == ("paid", "queued")
    assert sent == ["receipt", "ops"]
