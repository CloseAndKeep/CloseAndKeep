"""Expired address links."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from conftest import order_with_unknown_address, signup

from app.db import SessionLocal
from app.models import GiftOrderModel, ProspectModel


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
    order = order_with_unknown_address(auth_client, stripe_stub, prospect_id)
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
    order = order_with_unknown_address(auth_client, stripe_stub, prospect_id)
    _expire_link(order["id"], auth_client)

    other = make_client()
    signup(other, "other-seller@example.com")
    other_queue = other.get("/gift-orders/expired-address-requests")
    assert other_queue.status_code == 200
    assert other_queue.json() == []


def _order_from_before_review_pages(prospect_id: int, **values) -> int:
    with SessionLocal() as db:
        gift = GiftOrderModel(
            owner_user_id=db.get(ProspectModel, prospect_id).owner_user_id,
            prospect_id=prospect_id,
            gift_id="cookies-4",
            recipient_name="Dana Buyer",
            recipient_email="dana@example.com",
            note="Thanks!",
            address_requested=True,
            **values,
        )
        db.add(gift)
        db.commit()
        return gift.id


def test_the_seller_hears_when_an_old_order_gets_its_address(
    auth_client, prospect_id, stripe_stub, outbox
):
    gift_id = _order_from_before_review_pages(
        prospect_id,
        status="no_address",
        payment_status="pending",
        address_request_token="old-token",
        address_request_expires_at=datetime.now(UTC) + timedelta(days=1),
        redeem_code="CK-00001",
    )
    resp = auth_client.post(
        "/public/address-requests/old-token",
        json={"shipping_address": "456 Oak Ave, Springfield, IL 62704"},
    )
    assert resp.status_code == 200, resp.text
    gift = auth_client.get(f"/gift-orders/{gift_id}").json()
    assert gift["status"] == "draft"
    [email] = outbox
    assert email["to"] == ["seller@example.com"]
    assert email["subject"].startswith("Place your order")
    assert gift["review_url"] in email["text"]
