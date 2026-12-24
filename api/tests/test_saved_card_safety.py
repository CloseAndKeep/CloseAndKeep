"""Money safety of the saved-card path: exact fulfillment, unsettled charges, Stripe errors."""

from __future__ import annotations

import pytest
import stripe
from conftest import create_order, save_card_db
from test_saved_card import (
    SELLER,
    _ask_for_address,
    _fulfill,
    _give_address,
    _payment_intent_event,
    _post_event,
    _row,
)

MIXED_CSV = (
    "Name,Email,Cookies,Address\n"
    "Jane Smith,jane@example.com,4,123 Main St\n"
    "Bob Jones,bob@example.com,4,\n"
)


def _import(client, csv_text: str = MIXED_CSV):
    return client.post(
        "/gift-orders/import", files={"file": ("orders.csv", csv_text.encode(), "text/csv")}
    )


def _import_mixed(client) -> tuple[int, int]:
    resp = _import(client)
    assert resp.status_code == 201, resp.text
    by_email = {o["recipient_email"]: o for o in resp.json()["created"]}
    return by_email["jane@example.com"]["id"], by_email["bob@example.com"]["id"]


def _all_orders() -> list:
    from app.db import SessionLocal
    from app.models import GiftOrderModel
    from sqlalchemy import select

    with SessionLocal() as db:
        return list(db.scalars(select(GiftOrderModel)).all())


def _place(client, prospect_id: int):
    return client.post(
        "/gift-orders",
        json={
            "prospect_id": prospect_id,
            "gift_id": "cookies-4",
            "recipient_name": "Dana Buyer",
            "note": "Thanks!",
            "shipping_address": "456 Oak Ave\nAustin, TX 78701",
        },
    )


# --- Fulfillment pays exactly the session's line items -------------------------------


def test_waiting_order_is_charged_when_fulfillment_reruns_as_its_address_arrives(
    auth_client, stripe_stub, mail, monkeypatch
):
    """A webhook retry or order view between saving the address and charging can't pay it."""
    import app.main as main

    jane_id, bob_id = _import_mixed(auth_client)
    stripe_stub.complete_session()
    _fulfill()
    assert (_row(jane_id).payment_status, _row(bob_id).payment_status) == ("paid", "pending")

    charge_after_address = main.charge_after_address

    def fulfill_again_then_charge(order, db):
        _fulfill()
        return charge_after_address(order, db)

    monkeypatch.setattr(main, "charge_after_address", fulfill_again_then_charge)
    _give_address(auth_client, bob_id)

    (charge,) = stripe_stub.payment_intent_create_calls
    assert charge["metadata"]["gift_order_ids"] == str(bob_id)
    assert charge["metadata"]["charge_context"] == "address"
    assert (_row(bob_id).payment_status, _row(bob_id).stripe_payment_intent_id) == (
        "paid",
        "pi_test_1",
    )


def test_waiting_orders_leave_the_session_once_fulfilled(auth_client, stripe_stub, mail):
    jane_id, bob_id = _import_mixed(auth_client)
    stripe_stub.complete_session()
    _fulfill()

    assert _row(bob_id).stripe_checkout_session_id is None
    assert _row(jane_id).stripe_checkout_session_id == "cs_test_created"
    # Viewing the waiting order no longer asks Stripe about the old session.
    retrieves = len(stripe_stub.session_retrieve_calls)
    assert auth_client.get(f"/gift-orders/{bob_id}").json()["payment_state"] == "awaiting_address"
    assert len(stripe_stub.session_retrieve_calls) == retrieves


def test_fulfillment_refuses_line_items_that_are_not_the_orders(
    auth_client, prospect_id, stripe_stub, mail
):
    order = create_order(auth_client, prospect_id)
    stripe_stub.complete_session()
    stripe_stub.retrieved_session["line_items"]["data"][0]["price"]["id"] = "price_other"

    _fulfill()

    assert _row(order["id"]).payment_status == "pending"
    assert mail["receipt"] == []


def test_fulfillment_refuses_an_extra_line_item(auth_client, prospect_id, stripe_stub, mail):
    order = create_order(auth_client, prospect_id)
    stripe_stub.complete_session(amount_subtotal=200)
    items = stripe_stub.retrieved_session["line_items"]["data"]
    items.append(dict(items[0]))

    _fulfill()

    assert _row(order["id"]).payment_status == "pending"


def test_fulfillment_pages_through_many_line_items(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch
):
    order = create_order(auth_client, prospect_id)
    stripe_stub.complete_session()
    all_items = stripe_stub.retrieved_session["line_items"]["data"]
    stripe_stub.retrieved_session["line_items"] = {"data": [], "has_more": True}
    listed: list[tuple] = []

    class _Page:
        def auto_paging_iter(self):
            return iter(all_items)

    def list_line_items(session_id, **params):
        listed.append((session_id, params))
        return _Page()

    monkeypatch.setattr(stripe.checkout.Session, "list_line_items", staticmethod(list_line_items))

    _fulfill()

    assert listed == [("cs_test_created", {"limit": 100})]
    assert _row(order["id"]).payment_status == "paid"


# --- A charge awaiting Stripe blocks paying again ------------------------------------


def test_unknown_charge_outcome_blocks_checkout_until_the_webhook_settles_it(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch
):
    save_card_db(SELLER)
    stripe_stub.lose_charge_response()
    resp = _place(auth_client, prospect_id)
    assert resp.status_code == 201, resp.text
    order = resp.json()
    assert (order["checkout_url"], order["payment_state"]) == (None, "confirming")
    assert _row(order["id"]).saved_card_charge_key == (
        stripe_stub.payment_intent_create_calls[0]["idempotency_key"]
    )

    pay = auth_client.post(f"/gift-orders/{order['id']}/checkout")
    assert pay.status_code == 409
    assert pay.json()["detail"] == (
        "We're confirming a payment for this order. Try again in a few minutes."
    )
    assert stripe_stub.session_create_calls == []

    _post_event(
        auth_client,
        monkeypatch,
        _payment_intent_event("payment_intent.succeeded", stripe_stub, "pi_test_landed"),
    )
    row = _row(order["id"])
    assert (row.payment_status, row.stripe_payment_intent_id) == ("paid", "pi_test_landed")
    assert (row.saved_card_charge_started_at, row.saved_card_charge_key) == (None, None)


def test_processing_charge_is_confirming_until_it_fails(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch
):
    save_card_db(SELLER)
    monkeypatch.setattr(
        stripe.PaymentIntent,
        "create",
        staticmethod(
            lambda **params: stripe_stub.payment_intent_create_calls.append(params)
            or {"id": "pi_test_processing", "status": "processing"}
        ),
    )
    order = _place(auth_client, prospect_id).json()
    assert order["payment_state"] == "confirming"

    _post_event(
        auth_client,
        monkeypatch,
        _payment_intent_event("payment_intent.payment_failed", stripe_stub, "pi_test_processing"),
    )

    fetched = auth_client.get(f"/gift-orders/{order['id']}").json()
    assert (fetched["payment_status"], fetched["payment_state"]) == ("pending", "declined")
    # The charge was made at placement, so the order page tells the seller, not an email.
    assert mail["payment_needed"] == []


def test_address_charge_failure_by_webhook_emails_the_seller_once(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch
):
    save_card_db(SELLER)
    order = _ask_for_address(auth_client, prospect_id)
    stripe_stub.lose_charge_response()
    _give_address(auth_client, order["id"])
    event = _payment_intent_event("payment_intent.payment_failed", stripe_stub, "pi_test_failed")

    _post_event(auth_client, monkeypatch, event)
    _post_event(auth_client, monkeypatch, event)

    assert [sent["order_ids"] for sent in mail["payment_needed"]] == [[order["id"]]]
    assert auth_client.get(f"/gift-orders/{order['id']}").json()["payment_state"] == "declined"


def test_canceled_order_paid_by_a_late_charge_asks_ops_to_refund(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch
):
    import app.fulfillment as fulfillment
    import app.stripe_payments as sp
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    refunds: list[dict] = []
    dispatched: list = []
    monkeypatch.setattr(sp, "send_ops_paid_after_cancel", lambda **kw: refunds.append(kw))
    monkeypatch.setattr(
        fulfillment, "send_new_order_notification", lambda **kw: dispatched.append(kw) or True
    )
    save_card_db(SELLER)
    stripe_stub.lose_charge_response()
    order = _place(auth_client, prospect_id).json()
    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order["id"])
        row.status, row.payment_status = "canceled", "canceled"
        db.commit()

    _post_event(
        auth_client,
        monkeypatch,
        _payment_intent_event("payment_intent.succeeded", stripe_stub, "pi_test_late"),
    )

    assert (_row(order["id"]).status, _row(order["id"]).payment_status) == ("canceled", "paid")
    assert refunds == [
        {"order_id": order["id"], "placed_by_email": SELLER, "payment_intent_id": "pi_test_late"}
    ]
    assert mail["receipt"] == []
    assert dispatched == []


# --- Stripe errors at placement -------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (stripe.error.RateLimitError("Too many requests"), 503),
        (stripe.error.AuthenticationError("Invalid API key"), 502),
        (stripe.error.PermissionError("Not allowed"), 502),
        (stripe.error.IdempotencyError("Key reused"), 502),
    ],
)
def test_charge_stripe_did_not_run_fails_placement_cleanly(
    auth_client, prospect_id, stripe_stub, mail, error, status
):
    save_card_db(SELLER)
    stripe_stub.payment_intent_error = error

    resp = _place(auth_client, prospect_id)

    assert resp.status_code == status
    assert "Nothing was charged" in resp.json()["detail"]
    assert _all_orders() == []
    assert stripe_stub.session_create_calls == []


def test_customer_lookup_failure_fails_placement_before_any_charge(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch
):
    save_card_db(SELLER)

    def unreachable(customer_id, **_kwargs):
        raise stripe.error.APIConnectionError("Network error")

    monkeypatch.setattr(stripe.Customer, "retrieve", staticmethod(unreachable))

    resp = _place(auth_client, prospect_id)

    assert resp.status_code == 502
    assert stripe_stub.payment_intent_create_calls == []
    assert _all_orders() == []


def test_import_price_failure_emails_no_recipient(auth_client, stripe_stub, mail, monkeypatch):
    import app.stripe_payments as sp
    from fastapi import HTTPException

    save_card_db(SELLER)

    def price_check_fails(orders):
        raise HTTPException(status_code=502, detail="Unable to verify payment amount.")

    monkeypatch.setattr(sp, "_expected_amount_for_orders", price_check_fails)

    resp = _import(auth_client)

    assert resp.status_code == 502
    assert mail["address"] == []
    assert _all_orders() == []


def test_import_charges_before_emailing_recipients(auth_client, stripe_stub, mail, monkeypatch):
    import app.stripe_payments as sp

    save_card_db(SELLER)
    steps: list[str] = []
    create = stripe.PaymentIntent.create
    monkeypatch.setattr(
        stripe.PaymentIntent,
        "create",
        staticmethod(lambda **params: steps.append("charge") or create(**params)),
    )
    monkeypatch.setattr(sp, "send_recipient_address_request", lambda **kw: steps.append("email"))

    _import_mixed(auth_client)

    assert steps == ["charge", "email"]


def test_declined_import_opens_checkout_before_emailing_recipients(
    auth_client, stripe_stub, mail, monkeypatch
):
    import app.stripe_payments as sp

    save_card_db(SELLER)
    stripe_stub.decline_saved_card()
    steps: list[str] = []
    session_create = stripe.checkout.Session.create
    monkeypatch.setattr(
        stripe.checkout.Session,
        "create",
        staticmethod(lambda **params: steps.append("checkout") or session_create(**params)),
    )
    monkeypatch.setattr(sp, "send_recipient_address_request", lambda **kw: steps.append("email"))

    resp = _import(auth_client)

    assert resp.status_code == 201, resp.text
    assert steps == ["checkout", "email"]
    # The fallback Checkout charges only Jane; Bob waits for his address.
    (params,) = stripe_stub.session_create_calls
    assert len(params["line_items"]) == 1
    assert "waiting_order_ids" not in params["metadata"]


def test_address_arrival_when_stripe_is_busy_emails_the_seller(
    auth_client, prospect_id, stripe_stub, mail
):
    save_card_db(SELLER)
    order = _ask_for_address(auth_client, prospect_id)
    stripe_stub.payment_intent_error = stripe.error.RateLimitError("Too many requests")

    _give_address(auth_client, order["id"])

    (sent,) = mail["payment_needed"]
    assert sent["order_ids"] == [order["id"]]
    fetched = auth_client.get(f"/gift-orders/{order['id']}").json()
    assert (fetched["payment_status"], fetched["payment_state"]) == ("pending", "needs_checkout")


def test_no_card_is_found_before_asking_stripe_for_the_customer(
    auth_client, prospect_id, stripe_stub, mail
):
    import app.stripe_payments as sp
    from app.db import SessionLocal
    from app.models import GiftOrderModel, UserModel

    order = create_order(auth_client, prospect_id)
    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order["id"])
        with pytest.raises(sp.SavedCardChargeFailed):
            sp.charge_saved_card([row], db.get(UserModel, row.owner_user_id), db, context="address")

    assert stripe_stub.customer_retrieve_calls == []


def test_idempotency_key_names_orders_card_amount_currency_and_step():
    from types import SimpleNamespace

    import app.stripe_payments as sp

    orders = [SimpleNamespace(id=2), SimpleNamespace(id=1)]
    key = sp._charge_idempotency_key(orders, "pm_a", 100, "usd", "placement")

    assert key == sp._charge_idempotency_key(orders[::-1], "pm_a", 100, "usd", "placement")
    assert len(key) <= 255
    assert len(
        {
            key,
            sp._charge_idempotency_key(orders, "pm_b", 100, "usd", "placement"),
            sp._charge_idempotency_key(orders, "pm_a", 200, "usd", "placement"),
            sp._charge_idempotency_key(orders, "pm_a", 100, "cad", "placement"),
            sp._charge_idempotency_key(orders, "pm_a", 100, "usd", "address"),
        }
    ) == 5


# --- Delayed payment methods ----------------------------------------------------------


def test_async_payment_failure_tells_the_seller_once(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch
):
    order = create_order(auth_client, prospect_id)
    stripe_stub.complete_session()
    stripe_stub.retrieved_session["payment_status"] = "unpaid"
    event = {
        "type": "checkout.session.async_payment_failed",
        "data": {"object": {"id": "cs_test_created", "object": "checkout.session"}},
    }

    _post_event(auth_client, monkeypatch, event)
    _post_event(auth_client, monkeypatch, event)

    (sent,) = mail["payment_needed"]
    assert (sent["order_ids"], sent["reason"]) == ([order["id"]], "Your payment didn't go through.")
    row = _row(order["id"])
    assert (row.payment_status, row.stripe_checkout_session_id) == ("pending", None)
    assert auth_client.get(f"/gift-orders/{order['id']}").json()["payment_state"] == (
        "needs_checkout"
    )
