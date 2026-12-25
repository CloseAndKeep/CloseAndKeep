"""Re-gift window (90 days) and retry of failed CRM auto-orders."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from fastapi import HTTPException

from conftest import create_order, create_prospect, mark_order_paid_db, save_card_db, signup
from app.db import SessionLocal
from app.integrations.crypto import encrypt_token
from app.models import (
    CrmReminderEventModel,
    GiftOrderModel,
    IntegrationConnectionModel,
    UserModel,
)


def _seed_crm(user_id: int) -> int:
    db = SessionLocal()
    try:
        row = IntegrationConnectionModel(
            owner_user_id=user_id,
            provider="salesforce",
            external_org_id="00DTESTORG",
            instance_url="https://example.my.salesforce.com",
            access_token_encrypted=encrypt_token("access-token"),
            refresh_token_encrypted=encrypt_token("refresh-token"),
            trigger_stage_name="Demo Completed",
            enabled=True,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return row.id
    finally:
        db.close()


def _enable_auto_order(user_id: int) -> None:
    db = SessionLocal()
    try:
        user = db.get(UserModel, user_id)
        assert user is not None
        user.auto_order_enabled = True
        user.auto_order_gift_id = "cookies-4"
        db.add(user)
        db.commit()
    finally:
        db.close()


# A usable CRM address, so the auto-order goes to Checkout.
SHIP_TO = {
    "cookie_street": "123 Main St",
    "cookie_city": "Springfield",
    "cookie_state": "IL",
    "cookie_postal_code": "62704",
}


def _post_stage(
    client,
    connection_id: int,
    opportunity_id: str,
    email: str = "alex@acme.com",
    **cookie_fields,
):
    with patch("app.main.sf.verify_webhook_secret", return_value=True):
        return client.post(
            "/integrations/salesforce/events",
            json={
                "connection_id": connection_id,
                "opportunity_id": opportunity_id,
                "stage_name": "Demo Completed",
                "contact_name": "Alex Buyer",
                "contact_email": email,
                **cookie_fields,
            },
            headers={"X-Webhook-Secret": "test-secret"},
        )


def test_regift_skips_second_opportunity_within_90_days(auth_client, stripe_stub, monkeypatch):
    me = auth_client.get("/auth/me").json()
    connection_id = _seed_crm(me["user_id"])
    _enable_auto_order(me["user_id"])
    monkeypatch.setattr(
        "app.stripe_payments.send_recipient_address_request",
        lambda **_kwargs: None,
    )

    first = _post_stage(auth_client, connection_id, "006REGIFT1")
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "auto_ordered"
    first_order_id = first.json()["order_id"]
    mark_order_paid_db(first_order_id)

    second = _post_stage(auth_client, connection_id, "006REGIFT2")
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["status"] == "skipped_regift"
    assert body["reason"] == "recent_gift"
    assert body["recent_order_id"] == first_order_id
    assert body["window_days"] == 90
    assert "order_id" not in body

    orders = auth_client.get("/gift-orders").json()
    assert len(orders) == 1
    assert orders[0]["id"] == first_order_id


def test_regift_allows_after_window(auth_client, stripe_stub, monkeypatch):
    me = auth_client.get("/auth/me").json()
    connection_id = _seed_crm(me["user_id"])
    _enable_auto_order(me["user_id"])
    monkeypatch.setattr(
        "app.stripe_payments.send_recipient_address_request",
        lambda **_kwargs: None,
    )

    first = _post_stage(auth_client, connection_id, "006WINDOW1")
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "auto_ordered"
    order_id = first.json()["order_id"]

    db = SessionLocal()
    try:
        order = db.get(GiftOrderModel, order_id)
        assert order is not None
        order.requested_at = datetime.now(UTC) - timedelta(days=91)
        db.add(order)
        db.commit()
    finally:
        db.close()

    second = _post_stage(auth_client, connection_id, "006WINDOW2")
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["status"] == "auto_ordered"
    assert body["order_id"] != order_id

    orders = auth_client.get("/gift-orders").json()
    assert len(orders) == 2


def test_regift_same_opportunity_refire_skips(auth_client, stripe_stub, monkeypatch):
    me = auth_client.get("/auth/me").json()
    connection_id = _seed_crm(me["user_id"])
    _enable_auto_order(me["user_id"])
    monkeypatch.setattr(
        "app.stripe_payments.send_recipient_address_request",
        lambda **_kwargs: None,
    )

    first = _post_stage(auth_client, connection_id, "006SAMEOPP")
    assert first.json()["status"] == "auto_ordered"
    mark_order_paid_db(first.json()["order_id"])
    second = _post_stage(auth_client, connection_id, "006SAMEOPP")
    assert second.status_code == 200
    assert second.json()["status"] == "skipped_regift"
    assert len(auth_client.get("/gift-orders").json()) == 1


def test_regift_matches_manual_gift_same_email(auth_client, stripe_stub, monkeypatch):
    me = auth_client.get("/auth/me").json()
    connection_id = _seed_crm(me["user_id"])
    _enable_auto_order(me["user_id"])
    monkeypatch.setattr(
        "app.stripe_payments.send_recipient_address_request",
        lambda **_kwargs: None,
    )

    prospect = create_prospect(auth_client, name="Alex Buyer", email="alex@acme.com")
    order = create_order(auth_client, prospect["id"])
    mark_order_paid_db(order["id"])

    resp = _post_stage(auth_client, connection_id, "006MANUAL1")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "skipped_regift"
    assert resp.json()["recent_order_id"] == order["id"]


def test_retry_error_event_creates_order(auth_client, stripe_stub, monkeypatch):
    me = auth_client.get("/auth/me").json()
    connection_id = _seed_crm(me["user_id"])
    _enable_auto_order(me["user_id"])
    monkeypatch.setattr("app.integrations.reminders.send_auto_order_checkout", lambda **_k: None)

    with patch(
        "app.integrations.reminders.place_orders",
        side_effect=HTTPException(status_code=502, detail="stripe down"),
    ):
        failed = _post_stage(auth_client, connection_id, "006RETRYERR", **SHIP_TO)
    assert failed.status_code == 200, failed.text
    assert failed.json()["status"] == "error"
    event_id = failed.json()["event_id"]
    assert auth_client.get("/gift-orders").json() == []

    listed = auth_client.get("/integrations/events?retryable=true")
    assert listed.status_code == 200
    assert any(row["id"] == event_id and row["retryable"] is True for row in listed.json())

    retried = auth_client.post(f"/integrations/events/{event_id}/retry")
    assert retried.status_code == 200, retried.text
    body = retried.json()
    assert body["status"] == "auto_ordered"
    assert body["order_id"]
    assert body["event_id"] == event_id
    assert len(auth_client.get("/gift-orders").json()) == 1


def test_retry_held_event_allowed(auth_client, stripe_stub, monkeypatch):
    me = auth_client.get("/auth/me").json()
    connection_id = _seed_crm(me["user_id"])
    _enable_auto_order(me["user_id"])
    monkeypatch.setattr(
        "app.stripe_payments.send_recipient_address_request",
        lambda **_kwargs: None,
    )

    prospect = create_prospect(auth_client, name="Alex Buyer", email="held@acme.com")
    db = SessionLocal()
    try:
        event = CrmReminderEventModel(
            connection_id=connection_id,
            owner_user_id=me["user_id"],
            prospect_id=prospect["id"],
            provider="salesforce",
            external_event_key="006HELD1",
            stage_name="Demo Completed",
            status="held",
        )
        db.add(event)
        db.commit()
        db.refresh(event)
        event_id = event.id
    finally:
        db.close()

    retried = auth_client.post(f"/integrations/events/{event_id}/retry")
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "auto_ordered"


def test_retry_success_event_rejected(auth_client, stripe_stub, monkeypatch):
    me = auth_client.get("/auth/me").json()
    connection_id = _seed_crm(me["user_id"])
    _enable_auto_order(me["user_id"])
    monkeypatch.setattr(
        "app.stripe_payments.send_recipient_address_request",
        lambda **_kwargs: None,
    )

    first = _post_stage(auth_client, connection_id, "006NOSUCCESSRETRY")
    assert first.json()["status"] == "auto_ordered"
    event_id = first.json()["event_id"]

    refused = auth_client.post(f"/integrations/events/{event_id}/retry")
    assert refused.status_code == 400
    assert "retried" in refused.json()["detail"].lower()
    assert len(auth_client.get("/gift-orders").json()) == 1


def test_retry_scoped_to_owner(auth_client, make_client, stripe_stub, monkeypatch):
    me = auth_client.get("/auth/me").json()
    connection_id = _seed_crm(me["user_id"])
    _enable_auto_order(me["user_id"])
    monkeypatch.setattr("app.integrations.reminders.send_auto_order_checkout", lambda **_k: None)

    with patch(
        "app.integrations.reminders.place_orders",
        side_effect=HTTPException(status_code=502, detail="stripe down"),
    ):
        failed = _post_stage(auth_client, connection_id, "006OWNERRETRY", **SHIP_TO)
    event_id = failed.json()["event_id"]

    other = signup(make_client(), "regift-other@example.com")
    assert other.get("/integrations/events").json() == []
    assert other.post(f"/integrations/events/{event_id}/retry").status_code == 404


def test_auto_order_with_card_on_file_is_charged_without_checkout_email(
    auth_client, stripe_stub, monkeypatch
):
    me = auth_client.get("/auth/me").json()
    connection_id = _seed_crm(me["user_id"])
    _enable_auto_order(me["user_id"])
    save_card_db("seller@example.com")
    checkout_emails: list[dict] = []
    monkeypatch.setattr(
        "app.integrations.reminders.send_auto_order_checkout",
        lambda **kw: checkout_emails.append(kw),
    )

    resp = _post_stage(auth_client, connection_id, "006CARDONFILE", **SHIP_TO)

    assert resp.json()["status"] == "auto_ordered"
    assert resp.json()["checkout_url"] is None
    assert checkout_emails == []
    assert len(stripe_stub.payment_intent_create_calls) == 1
    (order,) = auth_client.get("/gift-orders").json()
    assert order["payment_status"] == "paid"


def _pay_link(order_id: int) -> str:
    from app.config import settings
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        return f"{settings.web_base_url}/pay/{db.get(GiftOrderModel, order_id).pay_token}"


def test_auto_order_without_card_emails_checkout_link(auth_client, stripe_stub, monkeypatch):
    me = auth_client.get("/auth/me").json()
    connection_id = _seed_crm(me["user_id"])
    _enable_auto_order(me["user_id"])
    checkout_emails: list[dict] = []
    monkeypatch.setattr(
        "app.integrations.reminders.send_auto_order_checkout",
        lambda **kw: checkout_emails.append(kw),
    )

    resp = _post_stage(auth_client, connection_id, "006NOCARD")

    # No address yet: a setup Checkout saves the card that pays when the address arrives.
    assert resp.json()["checkout_url"] == stripe_stub.created_session["url"]
    # The email carries our /pay link, not Stripe's URL.
    assert [(kw["checkout_url"], kw["kind"]) for kw in checkout_emails] == [
        (_pay_link(resp.json()["order_id"]), "add_card")
    ]
    assert stripe_stub.session_create_calls[0]["mode"] == "setup"


def test_auto_order_without_card_with_address_emails_pay_link(
    auth_client, stripe_stub, monkeypatch
):
    me = auth_client.get("/auth/me").json()
    connection_id = _seed_crm(me["user_id"])
    _enable_auto_order(me["user_id"])
    checkout_emails: list[dict] = []
    monkeypatch.setattr(
        "app.integrations.reminders.send_auto_order_checkout",
        lambda **kw: checkout_emails.append(kw),
    )

    _post_stage(auth_client, connection_id, "006NOCARDADDR", **SHIP_TO)

    assert [kw["kind"] for kw in checkout_emails] == ["pay"]
    assert stripe_stub.session_create_calls[0]["mode"] == "payment"


def test_auto_order_declined_card_emails_payment_needed_link(
    auth_client, stripe_stub, monkeypatch
):
    me = auth_client.get("/auth/me").json()
    connection_id = _seed_crm(me["user_id"])
    _enable_auto_order(me["user_id"])
    save_card_db("seller@example.com")
    stripe_stub.decline_saved_card()
    checkout_emails: list[dict] = []
    monkeypatch.setattr(
        "app.integrations.reminders.send_auto_order_checkout",
        lambda **kw: checkout_emails.append(kw),
    )

    resp = _post_stage(auth_client, connection_id, "006DECLINED", **SHIP_TO)

    assert resp.json()["checkout_url"] == stripe_stub.created_session["url"]
    assert [kw["kind"] for kw in checkout_emails] == ["declined"]


def test_regift_counts_an_unpaid_order_whose_recipient_was_emailed(
    auth_client, stripe_stub, monkeypatch
):
    me = auth_client.get("/auth/me").json()
    connection_id = _seed_crm(me["user_id"])
    _enable_auto_order(me["user_id"])
    save_card_db("seller@example.com")
    monkeypatch.setattr(
        "app.stripe_payments.send_recipient_address_request", lambda **_kwargs: None
    )

    first = _post_stage(auth_client, connection_id, "006EMAILED1")
    assert first.json()["status"] == "auto_ordered"

    second = _post_stage(auth_client, connection_id, "006EMAILED2")
    assert second.json()["status"] == "skipped_regift"
    assert second.json()["recent_order_id"] == first.json()["order_id"]


def test_regift_ignores_an_order_still_waiting_on_checkout(auth_client, stripe_stub, monkeypatch):
    me = auth_client.get("/auth/me").json()
    connection_id = _seed_crm(me["user_id"])
    _enable_auto_order(me["user_id"])
    monkeypatch.setattr("app.integrations.reminders.send_auto_order_checkout", lambda **_k: None)

    first = _post_stage(auth_client, connection_id, "006UNPAID1")
    assert first.json()["status"] == "auto_ordered"

    second = _post_stage(auth_client, connection_id, "006UNPAID2")
    assert second.json()["status"] == "auto_ordered"


def test_auto_order_card_dropped_with_replaced_customer_asks_to_add_card(
    auth_client, stripe_stub, monkeypatch
):
    me = auth_client.get("/auth/me").json()
    connection_id = _seed_crm(me["user_id"])
    _enable_auto_order(me["user_id"])
    save_card_db("seller@example.com")
    stripe_stub.retrieved_customer = None  # the stored customer is gone, so a new one is made
    checkout_emails: list[dict] = []
    monkeypatch.setattr(
        "app.integrations.reminders.send_auto_order_checkout",
        lambda **kw: checkout_emails.append(kw),
    )

    _post_stage(auth_client, connection_id, "006NEWCUSTOMER", **SHIP_TO)

    assert [kw["kind"] for kw in checkout_emails] == ["add_card"]
    assert stripe_stub.payment_intent_create_calls == []
