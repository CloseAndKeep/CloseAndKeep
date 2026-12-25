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
    # An hour early, for clock skew; the key match picks out our request.
    since = started_at.replace(tzinfo=UTC) - timedelta(hours=1)
    assert listed["created"] == {"gte": int(since.timestamp())}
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

    (order,) = auth_client.get("/gift-orders").json()
    assert resp.status_code == 409
    # The order exists, so the client is told its id and can open it.
    assert resp.json()["detail"] == {
        "message": "We're confirming a payment for this order. Try again in a few minutes.",
        "order_id": order["id"],
    }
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


# --- A claim whose request was never recorded ---------------------------------------------


def _claim_only(client, prospect_id: int, *, age: timedelta) -> dict:
    """Place an order whose charge is claimed but never recorded (the process stopped)."""
    import app.stripe_payments as sp
    import pytest
    from fastapi import HTTPException

    save_card_db(SELLER)

    def stop(*args, **kwargs):
        raise HTTPException(status_code=500, detail="The process stopped.")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sp, "_record_charge_request", stop)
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
    assert resp.status_code == 500
    (order,) = client.get("/gift-orders").json()
    _age_charge(order["id"], age)
    return order


def test_unsent_claim_is_kept_for_ten_minutes(auth_client, prospect_id, stripe_stub, mail):
    order = _claim_only(auth_client, prospect_id, age=timedelta(minutes=9))

    assert _view(auth_client, order["id"])["payment_state"] == "confirming"
    assert mail["payment_needed"] == []
    assert stripe_stub.payment_intent_create_calls == []


def test_unsent_claim_is_released_after_ten_minutes(auth_client, prospect_id, stripe_stub, mail):
    order = _claim_only(auth_client, prospect_id, age=timedelta(minutes=11))

    assert _view(auth_client, order["id"])["payment_state"] == "declined"
    assert [sent["reason"] for sent in mail["payment_needed"]] == ["We couldn't charge your card."]
    assert stripe_stub.payment_intent_create_calls == []


def _prepare_slowly(monkeypatch, *, minutes: int) -> None:
    """The customer lookup takes ``minutes``, and the order page is viewed meanwhile."""
    import app.stripe_payments as sp
    import pytest
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    original = sp._ensure_stripe_customer

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(minutes=minutes)

    def slow_customer_lookup(user, db):
        with SessionLocal() as other, pytest.MonkeyPatch.context() as patch:
            patch.setattr(sp, "datetime", Later)
            sp.reconcile_saved_card_charge(other.query(GiftOrderModel).all(), other)
        return original(user, db)

    monkeypatch.setattr(sp, "_ensure_stripe_customer", slow_customer_lookup)


def test_slow_preparation_keeps_the_claim_and_one_charge(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch
):
    save_card_db(SELLER)
    _prepare_slowly(monkeypatch, minutes=3)
    stripe_stub.lose_charge_response()

    order = _place(auth_client, prospect_id)

    assert order["payment_state"] == "confirming"
    row = _row(order["id"])
    assert row.saved_card_charge_started_at and row.saved_card_charge_key
    assert mail["payment_needed"] == []
    stripe_stub.payment_intent_error = None
    assert auth_client.post(f"/gift-orders/{order['id']}/checkout").status_code == 409
    assert len(stripe_stub.payment_intent_create_calls) == 1


def test_claim_released_during_preparation_sends_no_charge(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch
):
    save_card_db(SELLER)
    _prepare_slowly(monkeypatch, minutes=11)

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

    assert resp.status_code == 201, resp.text
    assert stripe_stub.payment_intent_create_calls == []
    # Nothing was charged: the seller, who is here, pays at Checkout.
    assert resp.json()["checkout_url"] == stripe_stub.created_session["url"]
    # Only the release told the seller.
    assert len(mail["payment_needed"]) == 1
    row = _row(resp.json()["id"])
    assert row.saved_card_charge_started_at is None and row.saved_card_charge_key is None


# --- The hourly sweep ---------------------------------------------------------------------


def test_sweep_requires_the_cron_secret_in_production(client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "cron_secret", "expected-secret")

    assert client.post("/internal/jobs/saved-card-reconcile").status_code == 401
    ok = client.post(
        "/internal/jobs/saved-card-reconcile", headers={"X-Cron-Secret": "expected-secret"}
    )
    assert ok.status_code == 200
    assert ok.json() == {"candidates": 0, "settled": 0}


def test_sweep_settles_a_lost_charge(auth_client, prospect_id, stripe_stub, mail):
    order = _lost_charge(auth_client, prospect_id, stripe_stub)
    _age_charge(order["id"], timedelta(minutes=5))

    resp = auth_client.post("/internal/jobs/saved-card-reconcile")

    assert resp.json() == {"candidates": 1, "settled": 1}
    assert _row(order["id"]).payment_status == "paid"
    first, resent = stripe_stub.payment_intent_create_calls
    assert resent == first


def test_sweep_resends_a_multi_order_charge_once_per_run(auth_client, stripe_stub, mail):
    from app.db import SessionLocal
    from app.models import GiftOrderModel
    from sqlalchemy import update
    from test_saved_card_safety import _import

    save_card_db(SELLER)
    stripe_stub.lose_charge_response()
    resp = _import(
        auth_client,
        "Name,Email,Cookies,Address\n"
        "Jane Smith,jane@example.com,4,123 Main St\n"
        "Bob Jones,bob@example.com,4,456 Oak Ave\n"
        "Ann Lee,ann@example.com,4,789 Pine Rd\n",
    )
    assert resp.status_code == 201, resp.text
    order_ids = [o["id"] for o in resp.json()["created"]]
    assert len({_row(i).saved_card_charge_key for i in order_ids}) == 1

    def run_after_a_while() -> dict:
        with SessionLocal() as db:
            db.execute(
                update(GiftOrderModel)
                .where(GiftOrderModel.id.in_(order_ids))
                .values(
                    saved_card_charge_started_at=datetime.now(UTC) - timedelta(minutes=5),
                    saved_card_charge_reconciled_at=None,
                )
            )
            db.commit()
        return auth_client.post("/internal/jobs/saved-card-reconcile").json()

    # Stripe still doesn't answer, so the charge stays unsettled.
    assert run_after_a_while() == {"candidates": 3, "settled": 0}
    assert len(stripe_stub.payment_intent_create_calls) == 2
    assert run_after_a_while() == {"candidates": 3, "settled": 0}
    assert len(stripe_stub.payment_intent_create_calls) == 3


def test_sweep_skips_fresh_charges(auth_client, prospect_id, stripe_stub, mail):
    order = _lost_charge(auth_client, prospect_id, stripe_stub)

    resp = auth_client.post("/internal/jobs/saved-card-reconcile")

    assert resp.json() == {"candidates": 1, "settled": 0}
    assert len(stripe_stub.payment_intent_create_calls) == 1
    assert _row(order["id"]).saved_card_charge_started_at is not None


# --- A 409 on a new order names the orders that exist -------------------------------------


def test_import_conflict_names_the_kept_orders(auth_client, stripe_stub, mail):
    from test_saved_card_safety import _import

    save_card_db(SELLER)
    stripe_stub.payment_intent_error = stripe.error.IdempotencyError("In progress")

    resp = _import(auth_client)

    assert resp.status_code == 409
    (kept,) = auth_client.get("/gift-orders").json()
    assert kept["recipient_email"] == "jane@example.com"
    assert resp.json()["detail"] == {
        "message": "We're confirming a payment for this order. Try again in a few minutes.",
        "order_ids": [kept["id"]],
    }


def test_mcp_confirm_conflict_names_the_order(auth_client, prospect_id, stripe_stub, mail):
    save_card_db(SELLER)
    key = auth_client.post("/api-keys", json={"name": "MCP key"}).json()["api_key"]

    def call(name: str, arguments: dict) -> dict:
        resp = auth_client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )
        return resp.json()["result"]

    draft = call(
        "draft_gift_order",
        {
            "prospect_id": prospect_id,
            "gift_id": "cookies-4",
            "recipient_name": "Dana Buyer",
            "note": "Thanks for the demo!",
            "shipping_street": "123 Main St",
            "shipping_city": "Springfield",
            "shipping_state": "IL",
            "shipping_postal_code": "62704",
        },
    )["structuredContent"]
    stripe_stub.payment_intent_error = stripe.error.IdempotencyError("In progress")

    result = call("confirm_gift_order", {"draft_id": draft["draft_id"]})

    (order,) = auth_client.get("/gift-orders").json()
    assert result["isError"] is True
    assert result["content"][0]["text"] == (
        "We're confirming a payment for this order. Try again in a few minutes. "
        f"(order_id: {order['id']})"
    )
