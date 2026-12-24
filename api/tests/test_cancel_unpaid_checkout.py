"""Canceling an unpaid order must also close its Stripe Checkout link."""

from __future__ import annotations

import pytest
import stripe
from conftest import create_order, create_prospect, signup


@pytest.fixture
def seller(make_client):
    return signup(make_client(), "owner@example.com")


def _import_batch(seller) -> list[dict]:
    """Three unpaid orders on one shared Checkout Session."""
    csv_text = (
        "Name,Email,Cookies,Address\n"
        "Ann,ann@example.com,4,123 Main St\n"
        "Bob,bob@example.com,4,456 Oak Ave\n"
        "Cat,cat@example.com,4,789 Elm Rd\n"
    )
    resp = seller.post(
        "/gift-orders/import",
        files={"file": ("orders.csv", csv_text.encode(), "text/csv")},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["created"]


def _row(order_id: int):
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        return db.get(GiftOrderModel, order_id)


def _state(order_id: int) -> tuple[str, str]:
    row = _row(order_id)
    return row.status, row.payment_status


def _cancel(admin_client, order_id: int):
    return admin_client.patch(f"/admin/gift-orders/{order_id}", json={"status": "canceled"})


def _finish_checkout(stripe_stub, **overrides) -> None:
    """The seller completed checkout and our webhook has not arrived yet."""
    stripe_stub.complete_session()
    stripe_stub.retrieved_session.update(url=None, **overrides)


# --- The bug -----------------------------------------------------------------


def test_admin_cancel_closes_checkout(admin_client, seller, stripe_stub):
    order = create_order(seller, create_prospect(seller)["id"])

    resp = _cancel(admin_client, order["id"])

    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "canceled"
    assert stripe_stub.retrieved_session["status"] == "expired"
    assert stripe_stub.session_expire_calls == ["cs_test_created"]


# --- Checkout finished before we could close it --------------------------------


def test_payment_still_processing_blocks_cancel(admin_client, seller, stripe_stub):
    order = create_order(seller, create_prospect(seller)["id"])
    _finish_checkout(stripe_stub, payment_status="unpaid")

    assert _cancel(admin_client, order["id"]).status_code == 502
    assert _state(order["id"]) == ("pending_payment", "pending")


def test_charge_made_just_before_cancel_is_recorded_not_refunded(
    admin_client, seller, stripe_stub
):
    order = create_order(seller, create_prospect(seller)["id"])
    _finish_checkout(stripe_stub, payment_status="paid")

    resp = _cancel(admin_client, order["id"])

    assert resp.status_code == 409
    assert "already paid" in resp.json()["detail"]
    assert _state(order["id"]) == ("queued", "paid")


def test_free_checkout_is_fulfilled_not_canceled(admin_client, seller, stripe_stub):
    """A 100% promotion code completes Checkout with nothing to pay: the order is fulfilled."""
    order = create_order(seller, create_prospect(seller)["id"])
    _finish_checkout(stripe_stub, payment_status="no_payment_required", amount_total=0)

    assert _cancel(admin_client, order["id"]).status_code == 409
    assert _state(order["id"]) == ("queued", "paid")


def test_waiting_order_in_a_paid_checkout_can_be_canceled(admin_client, seller, stripe_stub):
    """Checkout paid for the other order; the one waiting on an address was never charged."""
    csv_text = (
        "Name,Email,Cookies,Address\n"
        "Ann,ann@example.com,4,123 Main St\n"
        "Bob,bob@example.com,4,\n"
    )
    resp = seller.post(
        "/gift-orders/import", files={"file": ("orders.csv", csv_text.encode(), "text/csv")}
    )
    ann, bob = resp.json()["created"]
    _finish_checkout(stripe_stub, payment_status="paid")

    assert _cancel(admin_client, bob["id"]).status_code == 200
    assert _state(bob["id"])[0] == "canceled"
    assert _state(ann["id"]) == ("queued", "paid")


def test_saved_card_charge_awaiting_stripe_blocks_cancel(admin_client, seller, stripe_stub):
    from conftest import save_card_db

    save_card_db("owner@example.com")
    stripe_stub.lose_charge_response()
    order = create_order(seller, create_prospect(seller)["id"])

    resp = _cancel(admin_client, order["id"])

    assert resp.status_code == 409
    assert resp.json()["detail"] == (
        "We're confirming a payment for this order. Try again in a few minutes."
    )
    assert _state(order["id"]) == ("pending_payment", "pending")


# --- Stripe errors -------------------------------------------------------------


def test_order_is_not_canceled_when_stripe_is_down(
    admin_client, seller, stripe_stub, monkeypatch
):
    order = create_order(seller, create_prospect(seller)["id"])

    def _boom(*_a, **_k):
        raise stripe.error.APIConnectionError("stripe down")

    monkeypatch.setattr(stripe.checkout.Session, "expire", staticmethod(_boom))

    assert _cancel(admin_client, order["id"]).status_code == 502
    assert _state(order["id"]) == ("pending_payment", "pending")


def test_checkout_stripe_no_longer_has_does_not_block_cancel(
    admin_client, seller, stripe_stub, monkeypatch
):
    order = create_order(seller, create_prospect(seller)["id"])

    def _missing(session_id, **_k):
        raise stripe.error.InvalidRequestError(
            f"No such checkout.session: {session_id}", param="session", code="resource_missing"
        )

    monkeypatch.setattr(stripe.checkout.Session, "expire", staticmethod(_missing))

    assert _cancel(admin_client, order["id"]).status_code == 200
    assert _state(order["id"])[0] == "canceled"


# --- Nothing to close ------------------------------------------------------------


def test_already_expired_checkout_does_not_block_cancel(admin_client, seller, stripe_stub):
    order = create_order(seller, create_prospect(seller)["id"])
    stripe_stub.retrieved_session["status"] = "expired"

    assert _cancel(admin_client, order["id"]).status_code == 200
    assert _state(order["id"])[0] == "canceled"


@pytest.mark.parametrize(
    "changes",
    [
        {"stripe_checkout_session_id": None},
        {"payment_status": "paid", "status": "queued"},
        # The admin form sends the status on every save, including notes-only edits.
        {"status": "canceled"},
    ],
    ids=["no-session", "paid", "already-canceled"],
)
def test_no_stripe_call_when_there_is_nothing_to_close(
    admin_client, seller, stripe_stub, changes
):
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    order = create_order(seller, create_prospect(seller)["id"])
    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order["id"])
        for key, value in changes.items():
            setattr(row, key, value)
        db.commit()

    assert _cancel(admin_client, order["id"]).status_code == 200
    assert _state(order["id"])[0] == "canceled"
    assert stripe_stub.session_expire_calls == []


# --- One checkout shared by several orders ------------------------------------------


def test_canceling_one_batch_order_moves_the_others_to_a_new_checkout(
    admin_client, seller, stripe_stub
):
    ann, bob, cat = _import_batch(seller)
    old_session = _row(ann["id"]).stripe_checkout_session_id

    assert _cancel(admin_client, ann["id"]).status_code == 200

    assert stripe_stub.session_expire_calls == [old_session]
    new_session = _row(bob["id"]).stripe_checkout_session_id
    assert new_session != old_session
    assert _row(cat["id"]).stripe_checkout_session_id == new_session
    # The canceled order leaves the expired session.
    assert _row(ann["id"]).stripe_checkout_session_id is None
    params = stripe_stub.session_create_calls[-1]
    assert len(params["line_items"]) == 2
    assert params["metadata"]["line_item_order_ids"] == f"{bob['id']},{cat['id']}"
    assert _state(bob["id"]) == _state(cat["id"]) == ("pending_payment", "pending")

    # Pay on a remaining order opens that one shared checkout, not a second one.
    new_url = f"https://checkout.stripe.test/pay/{new_session}"
    stripe_stub.retrieved_session = {"id": new_session, "status": "open", "url": new_url}
    created = len(stripe_stub.session_create_calls)
    pay = seller.post(f"/gift-orders/{bob['id']}/checkout")
    assert pay.json()["checkout_url"] == new_url
    assert len(stripe_stub.session_create_calls) == created


def test_batch_cancel_still_works_when_the_new_checkout_fails(
    admin_client, seller, stripe_stub, monkeypatch
):
    ann, bob, _cat = _import_batch(seller)

    def _boom(**_k):
        raise stripe.error.APIConnectionError("stripe down")

    with monkeypatch.context() as m:
        m.setattr(stripe.checkout.Session, "create", staticmethod(_boom))
        assert _cancel(admin_client, ann["id"]).status_code == 200

    assert _state(ann["id"])[0] == "canceled"
    assert _state(bob["id"]) == ("pending_payment", "pending")
    pay = seller.post(f"/gift-orders/{bob['id']}/checkout")
    assert pay.status_code == 200, pay.text


def test_batch_paid_just_before_cancel_marks_every_order_paid(
    admin_client, seller, stripe_stub
):
    orders = _import_batch(seller)
    _finish_checkout(
        stripe_stub, payment_status="paid", amount_total=300
    )

    assert _cancel(admin_client, orders[0]["id"]).status_code == 409
    assert [_state(o["id"]) for o in orders] == [("queued", "paid")] * 3


# --- Orders waiting on an address -----------------------------------------------------


def _ask_for_address(seller, email: str = "dana@example.com") -> dict:
    resp = seller.post(
        "/gift-orders",
        json={
            "prospect_id": create_prospect(seller)["id"],
            "gift_id": "cookies-4",
            "recipient_name": "Dana Buyer",
            "note": "Thanks!",
            "request_recipient_address": True,
            "recipient_email": email,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_cancel_during_unfulfilled_setup_checkout_emails_only_the_others(
    admin_client, seller, stripe_stub, mail, monkeypatch
):
    """Checkout finished but its webhook hasn't arrived: fulfilling it inside the cancel."""
    order = _ask_for_address(seller)
    stripe_stub.complete_session("setup")

    resp = _cancel(admin_client, order["id"])

    assert resp.status_code == 200, resp.text
    assert _state(order["id"])[0] == "canceled"
    assert mail["address"] == []


def test_recipient_decline_does_not_depend_on_stripe(seller, stripe_stub, mail, monkeypatch):
    order = _ask_for_address(seller)
    token = _row(order["id"]).address_request_token

    def unreachable(session_id, **_kwargs):
        raise stripe.error.APIConnectionError("Network error")

    monkeypatch.setattr(stripe.checkout.Session, "expire", staticmethod(unreachable))

    assert seller.post(f"/public/address-requests/{token}/decline").status_code == 200
    row = _row(order["id"])
    assert (row.status, row.stripe_checkout_session_id) == ("canceled", None)


def test_recipient_decline_keeps_a_checkout_other_orders_still_use(seller, stripe_stub, mail):
    csv_text = (
        "Name,Email,Cookies,Address\n"
        "Ann,ann@example.com,4,\n"
        "Bob,bob@example.com,4,\n"
    )
    resp = seller.post(
        "/gift-orders/import", files={"file": ("orders.csv", csv_text.encode(), "text/csv")}
    )
    ann, bob = resp.json()["created"]
    token = _row(ann["id"]).address_request_token

    assert seller.post(f"/public/address-requests/{token}/decline").status_code == 200

    assert stripe_stub.session_expire_calls == []
    assert _row(ann["id"]).stripe_checkout_session_id is None
    assert _row(bob["id"]).stripe_checkout_session_id == "cs_test_created"


def test_last_order_declined_expires_its_checkout(seller, stripe_stub, mail):
    order = _ask_for_address(seller)
    token = _row(order["id"]).address_request_token

    assert seller.post(f"/public/address-requests/{token}/decline").status_code == 200

    assert stripe_stub.session_expire_calls == ["cs_test_created"]
