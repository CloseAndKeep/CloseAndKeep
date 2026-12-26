"""Stripe webhook: only genuine messages count, and old checkouts alert the team."""

from __future__ import annotations

import pytest
import stripe

from conftest import create_order


@pytest.fixture
def alerts(monkeypatch) -> list[dict]:
    sent: list[dict] = []
    monkeypatch.setattr(
        "app.stripe_payments.send_ops_payment_alert", lambda **kw: sent.append(kw) or True
    )
    return sent


def _send(client, monkeypatch, event) -> int:
    def construct(payload, sig, secret):
        if isinstance(event, Exception):
            raise event
        return event

    monkeypatch.setattr(stripe.Webhook, "construct_event", staticmethod(construct))
    return client.post(
        "/billing/webhook", content=b"{}", headers={"Stripe-Signature": "t=1,v1=sig"}
    ).status_code


def _old_checkout(order_id: int, **overrides) -> dict:
    session = {
        "id": "cs_old",
        "mode": "payment",
        "payment_status": "paid",
        "amount_total": 6400,
        "metadata": {"gift_order_id": str(order_id)},
        **overrides,
    }
    return {"type": "checkout.session.completed", "data": {"object": session}}


@pytest.mark.parametrize(
    "error",
    [
        stripe.error.SignatureVerificationError("bad signature", "sig"),
        ValueError("Invalid payload"),
    ],
)
def test_message_that_is_not_genuine_is_refused(client, monkeypatch, alerts, error):
    assert _send(client, monkeypatch, error) == 400
    assert alerts == []


def test_missing_signature_is_refused(client):
    assert client.post("/billing/webhook", content=b"{}").status_code == 400


def test_signature_check_sees_the_raw_body(client, monkeypatch):
    seen: list = []

    def construct(payload, sig, secret):
        seen.extend([payload, sig])
        return {"type": "customer.created", "data": {"object": {"id": "cus_x"}}}

    monkeypatch.setattr(stripe.Webhook, "construct_event", staticmethod(construct))
    raw = b'{"id":"evt_raw"}'
    resp = client.post("/billing/webhook", content=raw, headers={"Stripe-Signature": "t=1,v1=s"})
    assert resp.status_code == 200
    assert seen == [raw, "t=1,v1=s"]


def test_late_payment_on_an_old_checkout_alerts_the_team(
    auth_client, prospect_id, stripe_stub, monkeypatch, alerts
):
    order = create_order(auth_client, prospect_id)

    assert _send(auth_client, monkeypatch, _old_checkout(order["id"])) == 200

    assert len(alerts) == 1
    assert alerts[0]["details"]["Gift orders"] == str(order["id"])
    assert alerts[0]["details"]["Amount (cents)"] == "6400"
    # A person decides what to do with the money; the gift itself is untouched.
    after = auth_client.get(f"/gift-orders/{order['id']}").json()
    assert (after["status"], after["payment_status"]) == (order["status"], order["payment_status"])


def test_old_checkout_without_money_does_not_alert(client, monkeypatch, alerts):
    assert _send(client, monkeypatch, _old_checkout(1, payment_status="unpaid")) == 200
    assert _send(client, monkeypatch, _old_checkout(1, mode="setup")) == 200
    assert alerts == []
