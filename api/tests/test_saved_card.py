"""One payment path: Checkout saves the card, later orders charge it off-session."""

from __future__ import annotations

import pytest
import stripe
from conftest import create_order, save_card_db

SELLER = "seller@example.com"


@pytest.fixture
def mail(monkeypatch) -> dict[str, list[dict]]:
    """Emails sent from payment code, by kind."""
    import app.stripe_payments as sp

    sent: dict[str, list[dict]] = {"address": [], "receipt": [], "payment_needed": []}
    monkeypatch.setattr(sp, "send_recipient_address_request", lambda **kw: sent["address"].append(kw))
    monkeypatch.setattr(sp, "send_orderer_receipt", lambda **kw: sent["receipt"].append(kw))
    monkeypatch.setattr(sp, "send_seller_payment_needed", lambda **kw: sent["payment_needed"].append(kw))
    return sent


def _ask_for_address(client, prospect_id: int) -> dict:
    resp = client.post(
        "/gift-orders",
        json={
            "prospect_id": prospect_id,
            "gift_id": "cookies-4",
            "recipient_name": "Dana Buyer",
            "note": "Thanks!",
            "request_recipient_address": True,
            "recipient_email": "dana@example.com",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _row(order_id: int):
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        return db.get(GiftOrderModel, order_id)


def _card_on_file() -> str | None:
    from app.db import SessionLocal
    from app.models import UserModel
    from sqlalchemy import select

    with SessionLocal() as db:
        return db.scalar(
            select(UserModel.stripe_default_payment_method_id).where(UserModel.email == SELLER)
        )


def _fulfill(session_id: str = "cs_test_created") -> None:
    import app.stripe_payments as sp
    from app.db import SessionLocal

    with SessionLocal() as db:
        sp.fulfill_checkout(session_id, db)


def _give_address(client, order_id: int):
    resp = client.post(
        f"/public/address-requests/{_row(order_id).address_request_token}",
        json={"shipping_address": "456 Oak Ave\nAustin, TX 78701", "recipient_name": "Dana Buyer"},
    )
    assert resp.status_code == 200, resp.text


def _post_event(client, monkeypatch, event: dict):
    monkeypatch.setattr(
        stripe.Webhook, "construct_event", staticmethod(lambda payload, sig, secret: event)
    )
    resp = client.post(
        "/billing/webhook", content=b"{}", headers={"Stripe-Signature": "t=1,v1=validsig"}
    )
    assert resp.status_code == 200, resp.text


# --- Placing an order with a card on file -----------------------------------------


def test_order_with_card_on_file_is_charged_off_session(auth_client, prospect_id, stripe_stub, mail):
    save_card_db(SELLER)

    order = create_order(auth_client, prospect_id)

    assert order["checkout_url"] is None
    assert (order["status"], order["payment_status"]) == ("queued", "paid")
    assert stripe_stub.session_create_calls == []
    (params,) = stripe_stub.payment_intent_create_calls
    # Set up future payments > Charge the payment method later.
    assert params["amount"] == 100
    assert params["currency"] == "usd"
    assert params["customer"] == "cus_test_123"
    assert params["payment_method"] == "pm_test_saved"
    assert params["off_session"] is True
    assert params["confirm"] is True
    assert params["metadata"]["gift_order_ids"] == str(order["id"])
    assert params["idempotency_key"].startswith("saved-card-charge-")
    assert len(params["idempotency_key"]) <= 255
    assert _row(order["id"]).stripe_payment_intent_id == "pi_test_1"
    assert len(mail["receipt"]) == 1


def test_declined_card_at_placement_falls_back_to_checkout(
    auth_client, prospect_id, stripe_stub, mail
):
    save_card_db(SELLER)
    stripe_stub.decline_saved_card()

    order = create_order(auth_client, prospect_id)

    assert order["checkout_url"] == stripe_stub.created_session["url"]
    assert (order["status"], order["payment_status"]) == ("pending_payment", "pending")
    (params,) = stripe_stub.session_create_calls
    assert params["mode"] == "payment"
    assert params["payment_intent_data"] == {"setup_future_usage": "off_session"}
    assert mail["receipt"] == []


def test_address_request_with_card_on_file_emails_recipient_now(
    auth_client, prospect_id, stripe_stub, mail
):
    save_card_db(SELLER)

    order = _ask_for_address(auth_client, prospect_id)

    assert order["checkout_url"] is None
    assert (order["status"], order["payment_status"]) == ("no_address", "pending")
    assert [m["recipient_email"] for m in mail["address"]] == ["dana@example.com"]
    assert stripe_stub.payment_intent_create_calls == []
    assert stripe_stub.session_create_calls == []


def test_import_with_card_on_file_charges_known_addresses_once(auth_client, stripe_stub, mail):
    save_card_db(SELLER)
    csv_text = (
        "Name,Email,Cookies,Address\n"
        "Jane Smith,jane@example.com,4,123 Main St\n"
        "Bob Jones,bob@example.com,4,\n"
        "Alex Rivera,alex@example.com,12,456 Oak Ave\n"
    )
    resp = auth_client.post(
        "/gift-orders/import", files={"file": ("orders.csv", csv_text.encode(), "text/csv")}
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    by_email = {o["recipient_email"]: o for o in data["created"]}

    assert data["batch_checkout_url"] is None
    assert stripe_stub.session_create_calls == []
    (params,) = stripe_stub.payment_intent_create_calls
    assert params["amount"] == 200
    for email in ("jane@example.com", "alex@example.com"):
        assert _row(by_email[email]["id"]).payment_status == "paid"
    assert [m["recipient_email"] for m in mail["address"]] == ["bob@example.com"]


def test_all_waiting_import_without_card_saves_card_in_setup_mode(auth_client, stripe_stub, mail):
    csv_text = "Name,Email,Cookies,Address\nBob Jones,bob@example.com,4,\n"
    resp = auth_client.post(
        "/gift-orders/import", files={"file": ("orders.csv", csv_text.encode(), "text/csv")}
    )
    assert resp.status_code == 201, resp.text

    assert resp.json()["batch_checkout_url"] == stripe_stub.created_session["url"]
    (params,) = stripe_stub.session_create_calls
    assert params["mode"] == "setup"
    assert params["currency"] == "usd"
    assert "line_items" not in params
    assert mail["address"] == []


# --- Fulfilling a completed Checkout ----------------------------------------------


def test_fulfillment_saves_card_and_is_idempotent(auth_client, prospect_id, stripe_stub, mail):
    order = create_order(auth_client, prospect_id)
    stripe_stub.complete_session()

    _fulfill()
    _fulfill()

    assert stripe_stub.session_retrieve_calls[-1] == (
        "cs_test_created",
        {"expand": ["setup_intent.payment_method", "payment_intent.payment_method"]},
    )
    row = _row(order["id"])
    assert (row.status, row.payment_status) == ("queued", "paid")
    assert row.stripe_payment_intent_id == "pi_test_checkout"
    assert _card_on_file() == "pm_test_new"
    assert len(mail["receipt"]) == 1


def test_setup_fulfillment_emails_waiting_recipients_once(
    auth_client, prospect_id, stripe_stub, mail
):
    order = _ask_for_address(auth_client, prospect_id)
    assert mail["address"] == []
    stripe_stub.complete_session("setup")

    _fulfill()
    _fulfill()

    assert [m["recipient_email"] for m in mail["address"]] == ["dana@example.com"]
    assert _row(order["id"]).payment_status == "pending"
    assert _card_on_file() == "pm_test_new"


def test_open_setup_session_is_not_fulfilled(auth_client, prospect_id, stripe_stub, mail):
    _ask_for_address(auth_client, prospect_id)
    # Stripe reports an open setup session as no_payment_required.
    stripe_stub.retrieved_session = {"status": "open", "payment_status": "no_payment_required"}

    _fulfill()

    assert mail["address"] == []
    assert _card_on_file() is None


def test_new_card_replaces_and_detaches_the_old_one(auth_client, prospect_id, stripe_stub, mail):
    save_card_db(SELLER, "pm_test_old")
    stripe_stub.decline_saved_card()
    create_order(auth_client, prospect_id)
    stripe_stub.complete_session()

    _fulfill()

    assert _card_on_file() == "pm_test_new"
    assert stripe_stub.payment_method_detach_calls == ["pm_test_old"]


def test_card_no_longer_on_the_customer_is_not_saved(auth_client, prospect_id, stripe_stub, mail):
    create_order(auth_client, prospect_id)
    stripe_stub.complete_session(customer="cus_test_123")
    # A late retry of an older session whose card was since detached.
    stripe_stub.retrieved_session["payment_intent"]["payment_method"]["customer"] = None

    _fulfill()

    assert _card_on_file() is None


def test_async_payment_succeeded_fulfills(auth_client, prospect_id, stripe_stub, mail, monkeypatch):
    order = create_order(auth_client, prospect_id)
    stripe_stub.complete_session()

    _post_event(
        auth_client,
        monkeypatch,
        {
            "type": "checkout.session.async_payment_succeeded",
            "data": {"object": {"id": "cs_test_created", "object": "checkout.session"}},
        },
    )

    assert _row(order["id"]).payment_status == "paid"


# --- The recipient gives an address -----------------------------------------------


def test_address_arrival_charges_card_on_file(auth_client, prospect_id, stripe_stub, mail):
    save_card_db(SELLER)
    order = _ask_for_address(auth_client, prospect_id)

    _give_address(auth_client, order["id"])

    row = _row(order["id"])
    assert (row.status, row.payment_status) == ("queued", "paid")
    assert row.stripe_checkout_session_id is None
    (params,) = stripe_stub.payment_intent_create_calls
    assert params["off_session"] is True
    assert mail["payment_needed"] == []


def test_address_arrival_decline_emails_seller_once(auth_client, prospect_id, stripe_stub, mail):
    save_card_db(SELLER)
    order = _ask_for_address(auth_client, prospect_id)
    stripe_stub.decline_saved_card()

    _give_address(auth_client, order["id"])

    row = _row(order["id"])
    assert (row.status, row.payment_status) == ("pending_payment", "pending")
    (sent,) = mail["payment_needed"]
    assert sent["seller_email"] == SELLER
    assert sent["reason"] == "Your card on file was declined."
    assert sent["order_url"].endswith(f"/orders/{order['id']}")

    # Complete checkout on the order page opens a payment-mode Checkout for it.
    pay = auth_client.post(f"/gift-orders/{order['id']}/checkout")
    assert pay.status_code == 200, pay.text
    assert stripe_stub.session_create_calls[-1]["mode"] == "payment"


def test_address_arrival_without_card_emails_seller(auth_client, prospect_id, stripe_stub, mail):
    order = _ask_for_address(auth_client, prospect_id)
    # The seller shared the redeem code by hand and never finished the setup Checkout.
    resp = auth_client.post(
        f"/public/redeem/{order['redeem_code']}",
        json={"shipping_address": "99 Redeem Lane", "recipient_name": "Dana Buyer"},
    )
    assert resp.status_code == 200, resp.text

    (sent,) = mail["payment_needed"]
    assert sent["reason"] == "There is no card on file."
    assert stripe_stub.payment_intent_create_calls == []
    assert _row(order["id"]).stripe_checkout_session_id is None


# --- Managing the card on file ----------------------------------------------------


def test_me_shows_card_brand_and_last4(auth_client, stripe_stub):
    assert auth_client.get("/auth/me").json()["saved_card"] is None
    save_card_db(SELLER)

    assert auth_client.get("/auth/me").json()["saved_card"] == {"brand": "visa", "last4": "4242"}
    assert stripe_stub.payment_method_retrieve_calls == [("cus_test_123", "pm_test_saved")]


def test_setup_endpoint_opens_setup_checkout_back_to_profile(auth_client, stripe_stub):
    resp = auth_client.post("/auth/me/payment-method/setup")

    assert resp.status_code == 200, resp.text
    assert resp.json()["checkout_url"] == stripe_stub.created_session["url"]
    (params,) = stripe_stub.session_create_calls
    assert params["mode"] == "setup"
    assert "/profile?payment=success&session_id={CHECKOUT_SESSION_ID}" in params["success_url"]
    assert "gift_order_ids" not in params["metadata"]


def test_guest_cannot_save_a_card(client, stripe_stub):
    assert client.post("/auth/guest").status_code == 200
    assert client.post("/auth/me/payment-method/setup").status_code == 403


def test_remove_card_detaches_it(auth_client, prospect_id, stripe_stub):
    save_card_db(SELLER)

    resp = auth_client.delete("/auth/me/payment-method")

    assert resp.status_code == 200, resp.text
    assert resp.json()["saved_card"] is None
    assert stripe_stub.payment_method_detach_calls == ["pm_test_saved"]
    # The next order goes through Checkout again.
    assert create_order(auth_client, prospect_id)["checkout_url"]


@pytest.mark.parametrize(("new_brand", "kept"), [("mastercard", False), ("visa", True)])
def test_card_brand_change_needs_checkout_again(
    auth_client, stripe_stub, monkeypatch, new_brand, kept
):
    save_card_db(SELLER)

    _post_event(
        auth_client,
        monkeypatch,
        {
            "type": "payment_method.automatically_updated",
            "data": {
                "object": {"id": "pm_test_saved", "card": {"brand": new_brand, "last4": "4444"}},
                "previous_attributes": {"card": {"brand": "visa", "last4": "4242"}},
            },
        },
    )

    assert (_card_on_file() == "pm_test_saved") is kept

