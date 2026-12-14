"""Privacy-safe address-link open counts, scoped to the gift owner's account."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from conftest import create_prospect, signup
from sqlalchemy import select

from app.db import SessionLocal
from app.models import AddressLinkEventModel, GiftOrderModel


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


def _authorize_order(order_id: int) -> None:
    import app.stripe_payments as sp

    with SessionLocal() as db:
        order = db.get(GiftOrderModel, order_id)
        session = {
            "id": order.stripe_checkout_session_id or "cs_test_created",
            "mode": "payment",
            "status": "complete",
            "payment_status": "unpaid",
            "payment_intent": "pi_test_123",
            "amount_total": 100,
            "currency": "usd",
            "metadata": {
                "gift_order_id": str(order_id),
                "defer_capture": "true",
            },
        }
        sp.fulfill_order_from_checkout_session(session, db)


def _token_for(order_id: int) -> str:
    with SessionLocal() as db:
        order = db.get(GiftOrderModel, order_id)
        assert order is not None
        assert order.address_request_token
        return order.address_request_token


def test_address_request_is_marked_requested(
    auth_client, prospect_id, stripe_stub, monkeypatch
):
    import app.stripe_payments as sp

    monkeypatch.setattr(sp, "send_recipient_address_request", lambda **kw: None)
    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    assert order["address_requested"] is True
    assert order["address_link_open_count"] == 0


def test_open_counts_link_visit_and_debounces_refresh(
    auth_client, prospect_id, stripe_stub, monkeypatch
):
    import app.stripe_payments as sp

    monkeypatch.setattr(sp, "send_recipient_address_request", lambda **kw: None)
    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    _authorize_order(order["id"])
    token = _token_for(order["id"])

    first = auth_client.post(f"/public/address-requests/{token}/opened")
    assert first.status_code == 204, first.text
    second = auth_client.post(f"/public/address-requests/{token}/opened")
    assert second.status_code == 204, second.text

    refreshed = auth_client.get(f"/gift-orders/{order['id']}").json()
    assert refreshed["address_link_open_count"] == 1
    assert refreshed["address_link_first_opened_at"]
    assert refreshed["address_link_last_opened_at"]

    with SessionLocal() as db:
        events = db.scalars(
            select(AddressLinkEventModel).where(AddressLinkEventModel.order_id == order["id"])
        ).all()
        assert len(events) == 1
        assert events[0].event_type == "open"
        assert events[0].channel == "link"
        assert not hasattr(events[0], "ip_address")

        later = events[0]
        later.created_at = datetime.now(UTC) - timedelta(seconds=45)
        db.add(later)
        db.commit()

    third = auth_client.post(f"/public/address-requests/{token}/opened")
    assert third.status_code == 204, third.text
    refreshed = auth_client.get(f"/gift-orders/{order['id']}").json()
    assert refreshed["address_link_open_count"] == 2

    summary = auth_client.get("/dashboard/analytics").json()
    assert summary["scope"] == "mine"
    assert summary["can_view_all"] is False
    assert summary["link_opens"] == 2
    assert summary["gifts_opened"] == 1
    assert summary["repeat_opens"] == 1
    assert summary["opens_via_link"] == 2
    assert summary["opens_via_redeem"] == 0
    assert summary["open_rate"] == 100
    assert summary["opened_still_waiting"] == 1
    assert summary["recent"][0]["recipient_name"] == "Dana Buyer"
    assert summary["recent"][0]["event_type"] == "open"
    assert "ip" not in summary["recent"][0]


def test_redeem_open_submit_and_decline_are_counted(
    auth_client, prospect_id, stripe_stub, monkeypatch
):
    import app.stripe_payments as sp

    monkeypatch.setattr(sp, "send_recipient_address_request", lambda **kw: None)
    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    _authorize_order(order["id"])
    code = order["redeem_code"]
    assert code

    opened = auth_client.post(f"/public/redeem/{code}/opened")
    assert opened.status_code == 204, opened.text

    submit = auth_client.post(
        f"/public/redeem/{code}",
        json={
            "shipping_address": "456 Oak Ave\nAustin, TX 78701",
            "recipient_name": "Dana Buyer",
        },
    )
    assert submit.status_code == 200, submit.text

    refreshed = auth_client.get(f"/gift-orders/{order['id']}").json()
    assert refreshed["address_link_open_count"] == 1
    assert refreshed["address_submitted_at"]
    assert refreshed["status"] == "queued"

    other = create_prospect(auth_client, name="Riley Stone", email="riley@example.com")
    declined_order = auth_client.post(
        "/gift-orders", json=_request_payload(other["id"], recipient_name="Riley Stone")
    ).json()
    _authorize_order(declined_order["id"])
    token = _token_for(declined_order["id"])
    decline = auth_client.post(f"/public/address-requests/{token}/decline")
    assert decline.status_code == 200, decline.text

    summary = auth_client.get("/dashboard/analytics").json()
    assert summary["opens_via_redeem"] == 1
    assert summary["addresses_submitted"] >= 1
    assert summary["submitted_via_redeem"] == 1
    assert summary["declined"] == 1
    assert summary["submit_rate_of_opened"] == 100


def test_analytics_stay_on_the_owners_gifts(
    auth_client, prospect_id, stripe_stub, monkeypatch, make_client, admin_client
):
    import app.stripe_payments as sp

    monkeypatch.setattr(sp, "send_recipient_address_request", lambda **kw: None)
    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    _authorize_order(order["id"])
    token = _token_for(order["id"])
    assert auth_client.post(f"/public/address-requests/{token}/opened").status_code == 204

    other = make_client()
    signup(other, "other-seller@example.com", "hunter2-correct-horse", name="Other Seller")
    other_summary = other.get("/dashboard/analytics").json()
    assert other_summary["link_opens"] == 0
    assert other_summary["gifts_sent"] == 0
    assert other_summary["recent"] == []
    assert other_summary["can_view_all"] is False

    forbidden = other.get("/dashboard/analytics?scope=all")
    assert forbidden.status_code == 403
    assert auth_client.get("/dashboard/analytics?scope=all").status_code == 403
    assert admin_client.get("/dashboard/analytics?scope=all").status_code == 403

    admin_summary = admin_client.get("/dashboard/analytics").json()
    assert admin_summary["scope"] == "mine"
    assert admin_summary["link_opens"] == 0
    assert admin_summary["gifts_sent"] == 0
    assert admin_summary["can_view_all"] is False

    other_order = admin_client.get(f"/admin/gift-orders/{order['id']}").json()
    assert other_order["address_requested"] is False
    assert other_order["address_link_open_count"] == 0
    assert other_order["address_link_first_opened_at"] is None

    bad_days = auth_client.get("/dashboard/analytics?days=14")
    assert bad_days.status_code == 400

    week = auth_client.get("/dashboard/analytics?days=7")
    assert week.status_code == 200
    assert week.json()["days"] == 7
    assert week.json()["link_opens"] == 1


def test_admin_sees_open_counts_only_for_own_orders(
    admin_client, stripe_stub, monkeypatch
):
    import app.stripe_payments as sp

    monkeypatch.setattr(sp, "send_recipient_address_request", lambda **kw: None)
    prospect = create_prospect(admin_client, name="Admin Prospect", email="admin-prospect@example.com")
    order = admin_client.post("/gift-orders", json=_request_payload(prospect["id"])).json()
    _authorize_order(order["id"])
    token = _token_for(order["id"])
    assert admin_client.post(f"/public/address-requests/{token}/opened").status_code == 204

    own = admin_client.get(f"/admin/gift-orders/{order['id']}").json()
    assert own["address_requested"] is True
    assert own["address_link_open_count"] == 1

    summary = admin_client.get("/dashboard/analytics").json()
    assert summary["link_opens"] == 1
    assert summary["recent"][0]["recipient_name"] == "Dana Buyer"


def test_invalid_address_token_does_not_record_open(auth_client):
    resp = auth_client.post("/public/address-requests/not-a-real-token/opened")
    assert resp.status_code == 404
    with SessionLocal() as db:
        assert db.scalars(select(AddressLinkEventModel)).all() == []


def test_analytics_requires_login(client):
    resp = client.get("/dashboard/analytics")
    assert resp.status_code == 401
