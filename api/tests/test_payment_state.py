"""payment_state on order responses, Complete checkout, and the Checkout landing page."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import stripe
from conftest import create_order, save_card_db
from test_saved_card import (
    SELLER,
    _ask_for_address,
    _card_on_file,
    _fulfill,
    _give_address,
    _row,
)

NOW = datetime(2026, 12, 24, tzinfo=UTC)


def _order(**values) -> SimpleNamespace:
    unpaid = {
        "status": "pending_payment",
        "payment_status": "pending",
        "saved_card_charge_started_at": None,
        "saved_card_declined_at": None,
        "stripe_checkout_session_id": "cs_test_created",
        "address_request_sent_at": None,
        "recipient_email": "dana@example.com",
        "redeem_code": "ABCD1234",
    }
    return SimpleNamespace(**{**unpaid, **values})


@pytest.mark.parametrize(
    ("order", "state"),
    [
        (_order(), "needs_checkout"),
        (_order(payment_status="paid", status="queued"), "paid"),
        (_order(saved_card_charge_started_at=NOW), "confirming"),
        (_order(saved_card_declined_at=NOW), "declined"),
        (
            _order(status="no_address", stripe_checkout_session_id=None, address_request_sent_at=NOW),
            "awaiting_address",
        ),
        # No email: the seller holds the redeem code to share.
        (
            _order(status="no_address", stripe_checkout_session_id=None, recipient_email=None),
            "awaiting_address",
        ),
        # The recipient hasn't been emailed yet.
        (_order(status="no_address", stripe_checkout_session_id=None), "needs_checkout"),
        (_order(status="canceled", payment_status="canceled"), "canceled"),
        # Paid after it was canceled: still canceled (ops refunds it).
        (_order(status="canceled", payment_status="paid"), "canceled"),
        # Waiting on an address but still linked to a Checkout the seller never finished.
        (_order(status="no_address"), "needs_checkout"),
        # A charge awaiting Stripe wins over an earlier decline.
        (_order(saved_card_charge_started_at=NOW, saved_card_declined_at=NOW), "confirming"),
    ],
)
def test_order_payment_state(order, state):
    import app.stripe_payments as sp

    assert sp.order_payment_state(order) == state


# --- The states as the API reports them ------------------------------------------------


def test_unpaid_order_needs_checkout(auth_client, prospect_id, stripe_stub):
    order = create_order(auth_client, prospect_id)

    assert order["payment_state"] == "needs_checkout"
    assert auth_client.get("/gift-orders").json()[0]["payment_state"] == "needs_checkout"


def test_charged_order_is_paid(auth_client, prospect_id, stripe_stub, mail):
    save_card_db(SELLER)

    assert create_order(auth_client, prospect_id)["payment_state"] == "paid"


def test_declined_order_is_declined(auth_client, prospect_id, stripe_stub, mail):
    save_card_db(SELLER)
    stripe_stub.decline_saved_card()

    order = create_order(auth_client, prospect_id)

    assert (order["payment_state"], order["checkout_url"]) == (
        "declined",
        stripe_stub.created_session["url"],
    )


def test_waiting_order_with_card_is_awaiting_address(auth_client, prospect_id, stripe_stub, mail):
    save_card_db(SELLER)

    assert _ask_for_address(auth_client, prospect_id)["payment_state"] == "awaiting_address"


def test_asked_recipient_keeps_awaiting_address_after_the_card_is_removed(
    auth_client, prospect_id, stripe_stub, mail
):
    """Terms 3.3: with no card when the address arrives, the seller is emailed to pay then."""
    save_card_db(SELLER)
    order = _ask_for_address(auth_client, prospect_id)
    assert auth_client.delete("/auth/me/payment-method").status_code == 200

    fetched = auth_client.get(f"/gift-orders/{order['id']}").json()
    assert fetched["payment_state"] == "awaiting_address"
    assert fetched["redeem_code"]

    _give_address(auth_client, order["id"])

    assert auth_client.get(f"/gift-orders/{order['id']}").json()["payment_state"] == (
        "needs_checkout"
    )
    assert [sent["order_ids"] for sent in mail["payment_needed"]] == [[order["id"]]]
    assert stripe_stub.payment_intent_create_calls == []


def test_waiting_order_awaits_address_once_checkout_saves_the_card(
    auth_client, prospect_id, stripe_stub, mail
):
    order = _ask_for_address(auth_client, prospect_id)
    assert order["payment_state"] == "needs_checkout"
    stripe_stub.complete_session("setup")

    _fulfill()

    assert auth_client.get(f"/gift-orders/{order['id']}").json()["payment_state"] == (
        "awaiting_address"
    )


def test_canceled_order_is_canceled(auth_client, prospect_id, stripe_stub, mail):
    save_card_db(SELLER)
    order = _ask_for_address(auth_client, prospect_id)
    token = _row(order["id"]).address_request_token

    assert auth_client.post(f"/public/address-requests/{token}/decline").status_code == 200

    assert auth_client.get(f"/gift-orders/{order['id']}").json()["payment_state"] == "canceled"


def test_admin_order_response_has_payment_state(admin_client, auth_client, prospect_id, stripe_stub):
    order = create_order(auth_client, prospect_id)

    fetched = admin_client.get(f"/admin/gift-orders/{order['id']}").json()

    assert fetched["payment_state"] == "needs_checkout"


# --- Complete checkout places the order again ------------------------------------------


def test_complete_checkout_rescues_a_waiting_order_after_a_card_is_saved_elsewhere(
    auth_client, prospect_id, stripe_stub, mail
):
    """The seller left this order's Checkout, then saved a card through another order."""
    order = _ask_for_address(auth_client, prospect_id)
    save_card_db(SELLER)
    assert auth_client.get(f"/gift-orders/{order['id']}").json()["payment_state"] == (
        "needs_checkout"
    )

    resp = auth_client.post(f"/gift-orders/{order['id']}/checkout")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["checkout_url"], body["payment_state"]) == (None, "awaiting_address")
    assert stripe_stub.session_expire_calls == ["cs_test_created"]
    assert [sent["recipient_email"] for sent in mail["address"]] == ["dana@example.com"]
    assert _row(order["id"]).stripe_checkout_session_id is None
    assert stripe_stub.payment_intent_create_calls == []


def test_complete_checkout_charges_the_card_on_file(auth_client, prospect_id, stripe_stub, mail):
    order = create_order(auth_client, prospect_id)
    save_card_db(SELLER)

    resp = auth_client.post(f"/gift-orders/{order['id']}/checkout")

    assert resp.status_code == 200, resp.text
    assert (resp.json()["checkout_url"], resp.json()["payment_state"]) == (None, "paid")
    assert stripe_stub.session_expire_calls == ["cs_test_created"]
    (charge,) = stripe_stub.payment_intent_create_calls
    assert charge["metadata"]["gift_order_ids"] == str(order["id"])


def test_complete_checkout_without_card_reuses_the_open_checkout(
    auth_client, prospect_id, stripe_stub
):
    order = create_order(auth_client, prospect_id)

    resp = auth_client.post(f"/gift-orders/{order['id']}/checkout")

    assert resp.status_code == 200, resp.text
    assert resp.json()["checkout_url"] == stripe_stub.retrieved_session["url"]
    assert stripe_stub.session_expire_calls == []
    assert len(stripe_stub.session_create_calls) == 1


def test_complete_checkout_after_a_decline_opens_checkout_without_charging_again(
    auth_client, prospect_id, stripe_stub, mail
):
    save_card_db(SELLER)
    order = _ask_for_address(auth_client, prospect_id)
    stripe_stub.decline_saved_card()
    _give_address(auth_client, order["id"])

    resp = auth_client.post(f"/gift-orders/{order['id']}/checkout")

    assert resp.status_code == 200, resp.text
    assert resp.json()["checkout_url"] == stripe_stub.created_session["url"]
    assert resp.json()["payment_state"] == "declined"
    assert len(stripe_stub.payment_intent_create_calls) == 1
    (params,) = stripe_stub.session_create_calls
    assert params["mode"] == "payment"
    assert params["metadata"]["line_item_order_ids"] == str(order["id"])


def test_complete_checkout_finds_the_order_already_paid(auth_client, prospect_id, stripe_stub, mail):
    order = create_order(auth_client, prospect_id)
    save_card_db(SELLER)
    stripe_stub.complete_session()

    resp = auth_client.post(f"/gift-orders/{order['id']}/checkout")

    assert resp.status_code == 400
    assert _row(order["id"]).payment_status == "paid"
    assert stripe_stub.payment_intent_create_calls == []


# --- Checkout landing page -------------------------------------------------------------


def _return_from_checkout(client, session_id: str = "cs_test_created"):
    return client.post(f"/billing/checkout-sessions/{session_id}/fulfill")


def test_landing_page_fulfills_payment_checkout(auth_client, prospect_id, stripe_stub, mail):
    order = create_order(auth_client, prospect_id)
    stripe_stub.complete_session()

    resp = _return_from_checkout(auth_client)

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"charged": True}
    assert _row(order["id"]).payment_status == "paid"
    assert _card_on_file() == "pm_test_new"


def test_landing_page_fulfills_setup_checkout(auth_client, prospect_id, stripe_stub, mail):
    _ask_for_address(auth_client, prospect_id)
    stripe_stub.complete_session("setup")

    resp = _return_from_checkout(auth_client)

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"charged": False}
    assert [sent["recipient_email"] for sent in mail["address"]] == ["dana@example.com"]
    assert _card_on_file() == "pm_test_new"


def test_landing_page_refuses_another_customers_checkout(
    auth_client, prospect_id, stripe_stub, mail
):
    order = create_order(auth_client, prospect_id)
    stripe_stub.complete_session(customer="cus_someone_else")

    assert _return_from_checkout(auth_client).status_code == 404
    assert _row(order["id"]).payment_status == "pending"


def test_landing_page_unknown_checkout_is_not_found(
    auth_client, prospect_id, stripe_stub, monkeypatch
):
    create_order(auth_client, prospect_id)

    def missing(session_id, **_kwargs):
        raise stripe.error.InvalidRequestError(f"No such checkout.session: '{session_id}'", None)

    monkeypatch.setattr(stripe.checkout.Session, "retrieve", staticmethod(missing))

    assert _return_from_checkout(auth_client, "cs_test_missing").status_code == 404


def test_landing_page_is_rate_limited(auth_client, prospect_id, stripe_stub, mail, monkeypatch):
    from app.config import settings

    create_order(auth_client, prospect_id)
    stripe_stub.complete_session()
    # Placing the order used one request of the shared order limit.
    monkeypatch.setattr(settings, "rate_limit_order_create", 2)

    assert _return_from_checkout(auth_client).status_code == 200
    assert _return_from_checkout(auth_client).status_code == 429
