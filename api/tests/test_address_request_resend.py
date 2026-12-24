"""Expired address-link queue + one-click resend (in-app)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from conftest import signup

from app.db import SessionLocal
from app.models import GiftOrderModel


def _request_payload(prospect_id: int, **overrides) -> dict:
    payload = {
        "prospect_id": prospect_id,
        "gift_id": "cookies-4",
        "recipient_name": "Dana Buyer",
        "note": "Thanks for the great meeting!",
        "request_recipient_address": True,
        "recipient_email": "dana@example.com",
    }
    payload.update(overrides)
    return payload


def _expire_link(order_id: int, auth_client) -> None:
    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order_id)
        token = row.address_request_token
        row.address_request_expires_at = datetime.now(UTC) - timedelta(minutes=1)
        db.add(row)
        db.commit()
    assert auth_client.get(f"/public/address-requests/{token}").status_code == 404


def test_expired_address_requests_empty_for_fresh_seller(auth_client):
    resp = auth_client.get("/gift-orders/expired-address-requests")
    assert resp.status_code == 200
    assert resp.json() == []


def test_expired_address_requests_requires_auth(client):
    assert client.get("/gift-orders/expired-address-requests").status_code == 401


def test_list_includes_expired_link_and_links_order(auth_client, prospect_id, stripe_stub):
    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    _expire_link(order["id"], auth_client)

    listed = auth_client.get("/gift-orders")
    assert listed.status_code == 200
    assert any(row["id"] == order["id"] for row in listed.json())

    queue = auth_client.get("/gift-orders/expired-address-requests")
    assert queue.status_code == 200
    body = queue.json()
    assert len(body) == 1
    assert body[0]["id"] == order["id"]
    assert body[0]["recipient_name"] == "Dana Buyer"
    assert body[0]["status"] == "canceled"
    assert body[0]["payment_status"] == "canceled"


def test_list_excludes_canceled_order_that_had_an_address(
    auth_client, prospect_id, stripe_stub
):
    created = auth_client.post(
        "/gift-orders",
        json={
            "prospect_id": prospect_id,
            "gift_id": "cookies-4",
            "recipient_name": "Dana Buyer",
            "shipping_address": "123 Main St\nSpringfield, IL 62704",
            "note": "Thanks!",
        },
    )
    assert created.status_code == 201, created.text
    order_id = created.json()["id"]

    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order_id)
        row.status = "canceled"
        row.payment_status = "canceled"
        db.add(row)
        db.commit()

    queue = auth_client.get("/gift-orders/expired-address-requests")
    assert queue.status_code == 200
    assert queue.json() == []


def test_list_is_owner_only(auth_client, prospect_id, stripe_stub, make_client):
    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    _expire_link(order["id"], auth_client)

    other = make_client()
    signup(other, "other-seller@example.com")
    other_queue = other.get("/gift-orders/expired-address-requests")
    assert other_queue.status_code == 200
    assert other_queue.json() == []

    resend = other.post(f"/gift-orders/{order['id']}/resend-address")
    assert resend.status_code == 404


def test_resend_emails_a_new_link(auth_client, prospect_id, stripe_stub, monkeypatch):
    import app.stripe_payments as sp

    recipient_mail: dict = {}
    monkeypatch.setattr(
        sp, "send_recipient_address_request", lambda **kw: recipient_mail.update(kw)
    )

    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    old_code = order["redeem_code"]
    _expire_link(order["id"], auth_client)

    resp = auth_client.post(f"/gift-orders/{order['id']}/resend-address")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] == order["id"]
    assert body["status"] == "no_address"
    assert body["payment_status"] == "pending"
    assert body["redeem_code"]
    assert body["redeem_code"] != old_code
    # Only placing the order opened a Checkout; the resend doesn't.
    assert len(stripe_stub.session_create_calls) == 1

    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order["id"])
        assert row.address_request_token
        assert row.address_request_sent_at is not None
        assert recipient_mail["recipient_email"] == "dana@example.com"
        assert recipient_mail["address_form_url"].endswith(f"/ship/{row.address_request_token}")
        assert recipient_mail["redeem_code"] == row.redeem_code

    queue = auth_client.get("/gift-orders/expired-address-requests")
    assert queue.json() == []


def test_resend_rejects_live_link(auth_client, prospect_id, stripe_stub):
    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()

    resp = auth_client.post(f"/gift-orders/{order['id']}/resend-address")
    assert resp.status_code == 400
    assert "expired" in resp.json()["detail"].lower()


def test_resend_unknown_order_404(auth_client):
    resp = auth_client.post("/gift-orders/999999/resend-address")
    assert resp.status_code == 404
