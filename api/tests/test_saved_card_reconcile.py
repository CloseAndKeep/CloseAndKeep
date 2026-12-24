"""A saved-card charge whose answer never came is re-sent or reconciled (Stripe: Error handling)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import stripe
from conftest import save_card_db
from test_saved_card import SELLER, _ask_for_address, _payment_intent_event, _post_event, _row

ADDRESS = "456 Oak Ave\nAustin, TX 78701"


def _place(client, prospect_id: int) -> dict:
    resp = client.post(
        "/gift-orders",
        json={
            "prospect_id": prospect_id,
            "gift_id": "cookies-4",
            "recipient_name": "Dana Buyer",
            "note": "Thanks!",
            "shipping_address": ADDRESS,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _lost_charge(client, prospect_id: int, stripe_stub) -> dict:
    """An order whose saved-card charge got no answer (connection error after retries)."""
    save_card_db(SELLER)
    stripe_stub.lose_charge_response()
    order = _place(client, prospect_id)
    assert order["payment_state"] == "confirming"
    stripe_stub.payment_intent_error = None
    return order


def _age_charge(order_id: int, age: timedelta, **values) -> None:
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order_id)
        row.saved_card_charge_started_at = datetime.now(UTC) - age
        for key, value in values.items():
            setattr(row, key, value)
        db.commit()


def _view(client, order_id: int) -> dict:
    resp = client.get(f"/gift-orders/{order_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


# --- Not yet: a fresh charge is left to its webhook -------------------------------------


def test_fresh_lost_charge_is_not_resent_and_blocks_paying_and_canceling(
    auth_client, admin_client, prospect_id, stripe_stub, mail
):
    order = _lost_charge(auth_client, prospect_id, stripe_stub)

    pay = auth_client.post(f"/gift-orders/{order['id']}/checkout")
    cancel = admin_client.patch(f"/admin/gift-orders/{order['id']}", json={"status": "canceled"})

    assert (pay.status_code, cancel.status_code) == (409, 409)
    assert _view(auth_client, order["id"])["payment_state"] == "confirming"
    assert len(stripe_stub.payment_intent_create_calls) == 1


# --- Within 23 hours: re-send the same request with the same key -------------------------


def test_lost_charge_is_resent_unchanged_and_settles(auth_client, prospect_id, stripe_stub, mail):
    order = _lost_charge(auth_client, prospect_id, stripe_stub)
    _age_charge(order["id"], timedelta(minutes=5))

    fetched = _view(auth_client, order["id"])

    first, resent = stripe_stub.payment_intent_create_calls
    assert resent == first
    assert fetched["payment_state"] == "paid"
    row = _row(order["id"])
    assert (row.stripe_payment_intent_id, row.saved_card_charge_key) == ("pi_test_2", None)


def test_resend_is_throttled_to_once_a_minute(auth_client, prospect_id, stripe_stub, mail):
    order = _lost_charge(auth_client, prospect_id, stripe_stub)
    _age_charge(order["id"], timedelta(minutes=5))
    stripe_stub.lose_charge_response()

    for _ in range(3):
        assert _view(auth_client, order["id"])["payment_state"] == "confirming"
    assert len(stripe_stub.payment_intent_create_calls) == 2

    _age_charge(
        order["id"],
        timedelta(minutes=5),
        saved_card_charge_reconciled_at=datetime.now(UTC) - timedelta(minutes=2),
    )
    _view(auth_client, order["id"])
    assert len(stripe_stub.payment_intent_create_calls) == 3


def test_resent_charge_declined_emails_the_seller(auth_client, prospect_id, stripe_stub, mail):
    order = _lost_charge(auth_client, prospect_id, stripe_stub)
    _age_charge(order["id"], timedelta(minutes=5))
    stripe_stub.decline_saved_card()

    assert _view(auth_client, order["id"])["payment_state"] == "declined"
    (sent,) = mail["payment_needed"]
    assert sent["order_ids"] == [order["id"]]


def test_complete_checkout_reconciles_first(auth_client, prospect_id, stripe_stub, mail):
    order = _lost_charge(auth_client, prospect_id, stripe_stub)
    _age_charge(order["id"], timedelta(minutes=5))

    resp = auth_client.post(f"/gift-orders/{order['id']}/checkout")

    # The re-sent charge went through, so there is nothing left to pay.
    assert resp.status_code == 400
    assert _row(order["id"]).payment_status == "paid"
    assert stripe_stub.session_create_calls == []


def test_cancel_reconciles_first(auth_client, admin_client, prospect_id, stripe_stub, mail):
    order = _lost_charge(auth_client, prospect_id, stripe_stub)
    _age_charge(order["id"], timedelta(minutes=5))

    resp = admin_client.patch(f"/admin/gift-orders/{order['id']}", json={"status": "canceled"})

    assert resp.status_code == 409
    assert "already paid" in resp.json()["detail"]
    assert (_row(order["id"]).status, _row(order["id"]).payment_status) == ("queued", "paid")


def test_mcp_order_lookup_reconciles(auth_client, prospect_id, stripe_stub, mail):
    order = _lost_charge(auth_client, prospect_id, stripe_stub)
    _age_charge(order["id"], timedelta(minutes=5))
    key = auth_client.post("/api-keys", json={"name": "MCP key"}).json()["api_key"]

    resp = auth_client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {key}"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "get_gift_order", "arguments": {"order_id": order["id"]}},
        },
    )

    assert resp.json()["result"]["structuredContent"]["payment_state"] == "paid"


# --- After 23 hours: reconcile against the customer's PaymentIntents ---------------------


def test_old_lost_charge_found_in_stripe_settles_by_its_status(
    auth_client, prospect_id, stripe_stub, mail
):
    order = _lost_charge(auth_client, prospect_id, stripe_stub)
    key = _row(order["id"]).saved_card_charge_key
    _age_charge(order["id"], timedelta(hours=24))
    started_at = _row(order["id"]).saved_card_charge_started_at
    stripe_stub.listed_payment_intents = [
        {"id": "pi_test_other", "status": "succeeded", "metadata": {}},
        {
            "id": "pi_test_found",
            "status": "succeeded",
            "metadata": {"saved_card_charge_key": key},
        },
    ]

    assert _view(auth_client, order["id"])["payment_state"] == "paid"
    assert len(stripe_stub.payment_intent_create_calls) == 1
    (listed,) = stripe_stub.payment_intent_list_calls
    assert listed["customer"] == "cus_test_123"
    assert listed["created"] == {"gte": int(started_at.replace(tzinfo=UTC).timestamp())}
    assert _row(order["id"]).stripe_payment_intent_id == "pi_test_found"


def test_old_lost_charge_not_in_stripe_was_not_charged(auth_client, prospect_id, stripe_stub, mail):
    order = _lost_charge(auth_client, prospect_id, stripe_stub)
    _age_charge(order["id"], timedelta(hours=24))

    assert _view(auth_client, order["id"])["payment_state"] == "needs_checkout"
    _view(auth_client, order["id"])

    (sent,) = mail["payment_needed"]
    assert sent["order_ids"] == [order["id"]]
    assert _row(order["id"]).payment_status == "pending"


def test_old_lost_charge_declined_in_stripe_is_declined(auth_client, prospect_id, stripe_stub, mail):
    order = _lost_charge(auth_client, prospect_id, stripe_stub)
    key = _row(order["id"]).saved_card_charge_key
    _age_charge(order["id"], timedelta(hours=24))
    stripe_stub.listed_payment_intents = [
        {
            "id": "pi_test_failed",
            "status": "requires_payment_method",
            "metadata": {"saved_card_charge_key": key},
        }
    ]

    assert _view(auth_client, order["id"])["payment_state"] == "declined"
    assert len(mail["payment_needed"]) == 1


# --- Claiming the charge ------------------------------------------------------------------


def test_second_charge_of_an_order_in_flight_is_refused_and_leaves_the_mark(
    auth_client, prospect_id, stripe_stub, mail
):
    import app.stripe_payments as sp
    import pytest
    from app.db import SessionLocal
    from app.models import GiftOrderModel, UserModel
    from fastapi import HTTPException

    order = _lost_charge(auth_client, prospect_id, stripe_stub)
    key = _row(order["id"]).saved_card_charge_key

    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order["id"])
        with pytest.raises(HTTPException) as refused:
            sp.charge_saved_card([row], db.get(UserModel, row.owner_user_id), db, context="placement")

    assert refused.value.status_code == 409
    assert _row(order["id"]).saved_card_charge_key == key
    assert len(stripe_stub.payment_intent_create_calls) == 1


def test_orders_are_marked_before_any_stripe_call(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch
):
    from app.db import SessionLocal
    from app.models import GiftOrderModel
    from sqlalchemy import select

    save_card_db(SELLER)
    marked_at_lookup: list[bool] = []
    retrieve = stripe.Customer.retrieve

    def customer_retrieve(customer_id, **kwargs):
        with SessionLocal() as db:
            row = db.scalars(select(GiftOrderModel)).one()
            marked_at_lookup.append(row.saved_card_charge_started_at is not None)
        return retrieve(customer_id, **kwargs)

    monkeypatch.setattr(stripe.Customer, "retrieve", staticmethod(customer_retrieve))

    _place(auth_client, prospect_id)

    assert marked_at_lookup == [True]


def test_idempotency_error_keeps_the_order_in_flight(auth_client, prospect_id, stripe_stub, mail):
    save_card_db(SELLER)
    stripe_stub.payment_intent_error = stripe.error.IdempotencyError(
        "There is currently another in-progress request using this Idempotent Key"
    )

    resp = auth_client.post(
        "/gift-orders",
        json={
            "prospect_id": prospect_id,
            "gift_id": "cookies-4",
            "recipient_name": "Dana Buyer",
            "note": "Thanks!",
            "shipping_address": ADDRESS,
        },
    )

    assert resp.status_code == 409
    assert "Nothing was charged" not in resp.json()["detail"]
    (order,) = auth_client.get("/gift-orders").json()
    assert order["payment_state"] == "confirming"
    assert _row(order["id"]).saved_card_charge_key


# --- Webhook-settled declines reach the seller ----------------------------------------


def test_lost_placement_charge_declined_by_webhook_emails_the_seller(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch
):
    order = _lost_charge(auth_client, prospect_id, stripe_stub)

    _post_event(
        auth_client,
        monkeypatch,
        _payment_intent_event("payment_intent.payment_failed", stripe_stub, "pi_test_x"),
    )

    assert _view(auth_client, order["id"])["payment_state"] == "declined"
    assert [sent["order_ids"] for sent in mail["payment_needed"]] == [[order["id"]]]


def test_waiting_order_charge_stays_in_one_group(auth_client, prospect_id, stripe_stub, mail):
    """The address-step charge is reconciled too."""
    save_card_db(SELLER)
    order = _ask_for_address(auth_client, prospect_id)
    stripe_stub.lose_charge_response()
    resp = auth_client.post(
        f"/public/address-requests/{_row(order['id']).address_request_token}",
        json={"shipping_address": ADDRESS, "recipient_name": "Dana Buyer"},
    )
    assert resp.status_code == 200, resp.text
    stripe_stub.payment_intent_error = None
    _age_charge(order["id"], timedelta(minutes=5))

    assert _view(auth_client, order["id"])["payment_state"] == "paid"
    first, resent = stripe_stub.payment_intent_create_calls
    assert resent == first
    assert first["metadata"]["charge_context"] == "address"
