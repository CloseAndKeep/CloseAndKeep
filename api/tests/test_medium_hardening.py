"""Additional coverage for medium-severity hardening (CSV caps, amounts, link expiry)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import stripe


def test_csv_import_rejects_oversized_upload(auth_client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "csv_import_max_bytes", 64)
    resp = auth_client.post(
        "/gift-orders/import",
        files={
            "file": (
                "orders.csv",
                b"Name,Email,Cookies,Address\n" + b"x" * 200,
                "text/csv",
            )
        },
    )
    assert resp.status_code == 400
    assert "too large" in resp.json()["detail"].lower()


def test_csv_import_rejects_too_many_rows(auth_client, monkeypatch, stripe_stub):
    from app.config import settings

    monkeypatch.setattr(settings, "csv_import_max_rows", 2)
    lines = ["Name,Email,Cookies,Address"]
    for i in range(3):
        lines.append(f"Person {i},p{i}@example.com,1,123 Main St")
    csv_text = "\n".join(lines) + "\n"
    resp = auth_client.post(
        "/gift-orders/import",
        files={"file": ("orders.csv", csv_text.encode("utf-8"), "text/csv")},
    )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert detail["message"]
    assert any("maximum of 2" in e["message"] for e in detail["errors"])


def test_webhook_rejects_amount_above_catalog(
    auth_client, prospect_id, stripe_stub, monkeypatch
):
    order = auth_client.post(
        "/gift-orders",
        json={
            "prospect_id": prospect_id,
            "gift_id": "cookies-4",
            "recipient_name": "Dana Buyer",
            "shipping_address": "123 Main St",
            "note": "Thanks!",
        },
    ).json()

    event = {
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_test_created",
                "mode": "payment",
                "metadata": {"gift_order_id": str(order["id"])},
                "payment_status": "paid",
                "amount_total": 99999,
                "currency": "usd",
            }
        },
    }
    monkeypatch.setattr(
        stripe.Webhook,
        "construct_event",
        staticmethod(lambda payload, sig, secret: event),
    )
    resp = auth_client.post(
        "/billing/webhook",
        content=b"{}",
        headers={"Stripe-Signature": "t=1,v1=validsig"},
    )
    assert resp.status_code == 200
    fetched = auth_client.get(f"/gift-orders/{order['id']}").json()
    assert fetched["payment_status"] == "pending"


def test_webhook_accepts_amount_below_catalog(
    auth_client, prospect_id, stripe_stub, monkeypatch
):
    """Promo / 1¢ Checkout totals below catalog must still fulfill."""
    order = auth_client.post(
        "/gift-orders",
        json={
            "prospect_id": prospect_id,
            "gift_id": "cookies-4",
            "recipient_name": "Dana Buyer",
            "shipping_address": "123 Main St",
            "note": "Thanks!",
        },
    ).json()

    event = {
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_test_created",
                "mode": "payment",
                "metadata": {"gift_order_id": str(order["id"])},
                "payment_status": "paid",
                "amount_total": 1,
                "currency": "usd",
            }
        },
    }
    monkeypatch.setattr(
        stripe.Webhook,
        "construct_event",
        staticmethod(lambda payload, sig, secret: event),
    )
    resp = auth_client.post(
        "/billing/webhook",
        content=b"{}",
        headers={"Stripe-Signature": "t=1,v1=validsig"},
    )
    assert resp.status_code == 200
    fetched = auth_client.get(f"/gift-orders/{order['id']}").json()
    assert fetched["payment_status"] == "paid"
    assert fetched["status"] == "queued"


def test_checkout_session_create_allows_promotion_codes(auth_client, prospect_id, stripe_stub):
    """Checkout sessions must enable Stripe promotion codes."""
    known = auth_client.post(
        "/gift-orders",
        json={
            "prospect_id": prospect_id,
            "gift_id": "cookies-4",
            "recipient_name": "Dana Buyer",
            "shipping_address": "123 Main St",
            "note": "Thanks!",
        },
    )
    assert known.status_code == 201, known.text

    assert len(stripe_stub.session_create_calls) == 1
    assert stripe_stub.session_create_calls[0]["allow_promotion_codes"] is True


def test_address_token_expires(auth_client, prospect_id, stripe_stub):
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    order = auth_client.post(
        "/gift-orders",
        json={
            "prospect_id": prospect_id,
            "gift_id": "cookies-4",
            "recipient_name": "Dana Buyer",
            "note": "Thanks!",
            "request_recipient_address": True,
            "recipient_email": "dana@example.com",
        },
    ).json()

    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order["id"])
        token = row.address_request_token
        row.address_request_expires_at = datetime.now(UTC) - timedelta(minutes=1)
        db.add(row)
        db.commit()

    assert auth_client.get(f"/public/address-requests/{token}").status_code == 404


def test_session_cookie_secure_defaults_true_in_production(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("SESSION_COOKIE_SECURE", raising=False)
    # Re-evaluate default helper without reloading full Settings (pydantic already built).
    from app import config

    assert config._default_session_cookie_secure() == "true"
