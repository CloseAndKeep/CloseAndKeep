"""One payment path: Checkout saves the card, later orders charge it off-session."""

from __future__ import annotations

import pytest
import stripe
from conftest import create_order, save_card_db

SELLER = "seller@example.com"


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


def _payment_intent_event(event_type: str, stripe_stub, intent_id: str) -> dict:
    """A payment_intent webhook for the last saved-card charge, with its real metadata."""
    metadata = stripe_stub.payment_intent_create_calls[-1]["metadata"]
    return {
        "type": event_type,
        "data": {"object": {"id": intent_id, "object": "payment_intent", "metadata": metadata}},
    }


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
    assert params["metadata"]["charge_context"] == "placement"
    assert params["metadata"]["saved_card_charge_key"] == params["idempotency_key"]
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
        {"expand": ["line_items", "setup_intent.payment_method", "payment_intent.payment_method"]},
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
    assert sent["order_ids"] == [order["id"]]
    assert sent["url"].endswith(f"/orders/{order['id']}")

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


def test_me_says_whether_a_card_is_saved_without_calling_stripe(auth_client, stripe_stub):
    assert auth_client.get("/auth/me").json()["has_saved_card"] is False
    save_card_db(SELLER)

    me = auth_client.get("/auth/me").json()
    assert me["has_saved_card"] is True
    assert "saved_card" not in me
    assert stripe_stub.payment_method_retrieve_calls == []


def test_payment_method_endpoint_shows_brand_and_last4(auth_client, stripe_stub):
    assert auth_client.get("/auth/me/payment-method").json() is None
    save_card_db(SELLER)

    resp = auth_client.get("/auth/me/payment-method")

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"brand": "visa", "last4": "4242"}
    assert stripe_stub.payment_method_retrieve_calls == [("cus_test_123", "pm_test_saved")]


def test_payment_method_endpoint_reports_a_stripe_failure(auth_client, stripe_stub, monkeypatch):
    import stripe

    def _fail(*_args, **_kwargs):
        raise stripe.error.APIConnectionError("Network error")

    monkeypatch.setattr(stripe.Customer, "retrieve_payment_method", staticmethod(_fail))
    save_card_db(SELLER)

    assert auth_client.get("/auth/me/payment-method").status_code == 502


def test_card_removed_in_the_dashboard_is_forgotten(auth_client, stripe_stub, monkeypatch):
    def gone(customer_id, payment_method_id, **_kwargs):
        raise stripe.error.InvalidRequestError(
            f"No such PaymentMethod: '{payment_method_id}'", "payment_method", code="resource_missing"
        )

    monkeypatch.setattr(stripe.Customer, "retrieve_payment_method", staticmethod(gone))
    save_card_db(SELLER)

    resp = auth_client.get("/auth/me/payment-method")

    assert resp.status_code == 200, resp.text
    assert resp.json() is None
    assert _card_on_file() is None
    assert auth_client.get("/auth/me").json()["has_saved_card"] is False


def test_setup_endpoint_opens_setup_checkout_back_to_profile(auth_client, stripe_stub):
    resp = auth_client.post("/auth/me/payment-method/setup")

    assert resp.status_code == 200, resp.text
    assert resp.json()["checkout_url"] == stripe_stub.created_session["url"]
    (params,) = stripe_stub.session_create_calls
    assert params["mode"] == "setup"
    assert "/profile?payment=success&session_id={CHECKOUT_SESSION_ID}" in params["success_url"]
    assert set(params["metadata"]) == {"user_id"}


def test_guest_cannot_save_a_card(client, stripe_stub):
    assert client.post("/auth/guest").status_code == 200
    assert client.post("/auth/me/payment-method/setup").status_code == 403


def test_remove_card_detaches_it(auth_client, prospect_id, stripe_stub):
    save_card_db(SELLER)

    resp = auth_client.delete("/auth/me/payment-method")

    assert resp.status_code == 200, resp.text
    assert resp.json()["has_saved_card"] is False
    assert stripe_stub.payment_method_detach_calls == ["pm_test_saved"]
    # The next order goes through Checkout again.
    assert create_order(auth_client, prospect_id)["checkout_url"]


@pytest.mark.parametrize(("new_brand", "kept"), [("mastercard", False), ("visa", True)])
def test_card_brand_change_needs_checkout_again(
    auth_client, stripe_stub, mail, monkeypatch, new_brand, kept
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
    assert len(mail["add_card_again"]) == (0 if kept else 1)


def test_card_brand_change_emails_seller_once(auth_client, stripe_stub, mail, monkeypatch):
    save_card_db(SELLER)
    event = {
        "type": "payment_method.automatically_updated",
        "data": {
            "object": {"id": "pm_test_saved", "card": {"brand": "mastercard", "last4": "4444"}},
            "previous_attributes": {"card": {"brand": "visa"}},
        },
    }

    _post_event(auth_client, monkeypatch, event)
    _post_event(auth_client, monkeypatch, event)

    (sent,) = mail["add_card_again"]
    assert sent["seller_email"] == SELLER
    assert sent["profile_url"].endswith("/profile")


# --- payment_intent webhooks settle saved-card charges ----------------------------


def test_webhook_success_after_charge_success_marks_paid_once(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch
):
    save_card_db(SELLER)
    order = create_order(auth_client, prospect_id)
    assert order["payment_status"] == "paid"

    _post_event(
        auth_client,
        monkeypatch,
        _payment_intent_event("payment_intent.succeeded", stripe_stub, "pi_test_1"),
    )

    row = _row(order["id"])
    assert (row.status, row.payment_status) == ("queued", "paid")
    assert len(mail["receipt"]) == 1


def test_webhook_failure_after_declined_charge_emails_seller_once(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch
):
    save_card_db(SELLER)
    order = _ask_for_address(auth_client, prospect_id)
    stripe_stub.decline_saved_card()
    _give_address(auth_client, order["id"])
    assert len(mail["payment_needed"]) == 1

    _post_event(
        auth_client,
        monkeypatch,
        _payment_intent_event("payment_intent.payment_failed", stripe_stub, "pi_test_declined"),
    )

    assert len(mail["payment_needed"]) == 1
    assert _row(order["id"]).payment_status == "pending"


def test_declined_at_placement_webhook_does_not_email(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch
):
    """The seller was sent to Checkout already, so the failure webhook adds nothing."""
    save_card_db(SELLER)
    stripe_stub.decline_saved_card()
    assert create_order(auth_client, prospect_id)["checkout_url"]

    _post_event(
        auth_client,
        monkeypatch,
        _payment_intent_event("payment_intent.payment_failed", stripe_stub, "pi_test_declined"),
    )

    assert mail["payment_needed"] == []


@pytest.mark.parametrize(
    ("event_type", "status", "emails"),
    [("payment_intent.succeeded", "paid", 0), ("payment_intent.payment_failed", "pending", 1)],
)
def test_lost_charge_response_is_settled_by_webhook(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch, event_type, status, emails
):
    save_card_db(SELLER)
    order = _ask_for_address(auth_client, prospect_id)
    stripe_stub.lose_charge_response()

    _give_address(auth_client, order["id"])

    # Unknown outcome: no email, no retry, the order waits for the webhook.
    assert _row(order["id"]).payment_status == "pending"
    assert mail["payment_needed"] == []

    _post_event(auth_client, monkeypatch, _payment_intent_event(event_type, stripe_stub, "pi_lost"))
    _post_event(auth_client, monkeypatch, _payment_intent_event(event_type, stripe_stub, "pi_lost"))

    assert _row(order["id"]).payment_status == status
    assert len(mail["payment_needed"]) == emails


def test_lost_charge_response_at_placement_waits_for_webhook(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch
):
    save_card_db(SELLER)
    stripe_stub.lose_charge_response()

    order = create_order(auth_client, prospect_id)

    # No Checkout: it could charge the card a second time.
    assert order["checkout_url"] is None
    assert order["payment_status"] == "pending"
    _post_event(
        auth_client,
        monkeypatch,
        _payment_intent_event("payment_intent.succeeded", stripe_stub, "pi_lost"),
    )
    assert _row(order["id"]).payment_status == "paid"


def test_checkout_payment_intent_webhook_is_ignored(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch
):
    order = create_order(auth_client, prospect_id)

    _post_event(
        auth_client,
        monkeypatch,
        {
            "type": "payment_intent.succeeded",
            "data": {
                "object": {"id": "pi_test_checkout", "object": "payment_intent", "metadata": {}}
            },
        },
    )

    assert _row(order["id"]).payment_status == "pending"


def test_new_card_after_decline_uses_a_new_idempotency_key(
    auth_client, prospect_id, stripe_stub, mail
):
    import app.stripe_payments as sp
    from app.db import SessionLocal
    from app.models import GiftOrderModel, UserModel

    save_card_db(SELLER, "pm_test_card_a")
    order = _ask_for_address(auth_client, prospect_id)
    stripe_stub.decline_saved_card()
    _give_address(auth_client, order["id"])

    save_card_db(SELLER, "pm_test_card_b")
    stripe_stub.payment_intent_error = None
    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order["id"])
        sp.charge_saved_card([row], db.get(UserModel, row.owner_user_id), db, context="address")

    first, second = stripe_stub.payment_intent_create_calls
    assert (first["payment_method"], second["payment_method"]) == ("pm_test_card_a", "pm_test_card_b")
    assert first["idempotency_key"] != second["idempotency_key"]
    assert _row(order["id"]).payment_status == "paid"


def test_long_order_id_lists_continue_in_extra_metadata_keys():
    from types import SimpleNamespace

    import app.stripe_payments as sp

    orders = [SimpleNamespace(id=1_000_000 + n) for n in range(100)]
    metadata = sp._order_ids_metadata("line_item_order_ids", orders)

    assert all(len(value) <= 500 for value in metadata.values())
    assert {"line_item_order_ids", "line_item_order_ids_2"} <= set(metadata)
    assert sp._order_ids_from_metadata(metadata, "line_item_order_ids") == [o.id for o in orders]
