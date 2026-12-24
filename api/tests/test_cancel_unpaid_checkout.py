"""Canceling an unpaid order must also close its Stripe Checkout link."""

from __future__ import annotations

import pytest
import stripe
from conftest import create_order, create_prospect, signup


@pytest.fixture
def seller(make_client):
    return signup(make_client(), "owner@example.com")


@pytest.fixture
def recipient_emails(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr(
        "app.stripe_payments.send_recipient_address_request", lambda **kw: sent.append(kw)
    )
    return sent


def _hold_order(seller) -> dict:
    """An unpaid order that asks the recipient for an address (hold, then charge)."""
    prospect = create_prospect(seller)
    resp = seller.post(
        "/gift-orders",
        json={
            "prospect_id": prospect["id"],
            "gift_id": "cookies-4",
            "recipient_name": "Dana Buyer",
            "note": "Thanks!",
            "request_recipient_address": True,
            "recipient_email": "dana@example.com",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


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
    stripe_stub.retrieved_session = {
        **stripe_stub.retrieved_session,
        "status": "complete",
        "url": None,
        "amount_total": 100,
        "currency": "usd",
        **overrides,
    }


# --- The bug -----------------------------------------------------------------


@pytest.mark.parametrize("make_order", ["address", "hold"])
def test_admin_cancel_closes_checkout(admin_client, seller, stripe_stub, make_order):
    if make_order == "hold":
        order = _hold_order(seller)
    else:
        order = create_order(seller, create_prospect(seller)["id"])

    resp = _cancel(admin_client, order["id"])

    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "canceled"
    assert stripe_stub.retrieved_session["status"] == "expired"
    assert stripe_stub.session_expire_calls == ["cs_test_created"]
    assert stripe_stub.payment_intent_cancel_calls == []


def test_decline_of_unpaid_order_closes_checkout(seller, stripe_stub):
    order = _hold_order(seller)

    resp = seller.post(f"/public/redeem/{order['redeem_code']}/decline")

    assert resp.status_code == 200, resp.text
    assert _state(order["id"]) == ("canceled", "canceled")
    assert stripe_stub.retrieved_session["status"] == "expired"


# --- Checkout finished before we could close it --------------------------------


def test_hold_made_just_before_cancel_is_released(
    admin_client, seller, stripe_stub, recipient_emails
):
    order = _hold_order(seller)
    _finish_checkout(stripe_stub, payment_status="unpaid", payment_intent="pi_test_123")

    resp = _cancel(admin_client, order["id"])

    assert resp.status_code == 200, resp.text
    assert [c["id"] for c in stripe_stub.payment_intent_cancel_calls] == ["pi_test_123"]
    assert _state(order["id"]) == ("canceled", "canceled")
    assert _row(order["id"]).address_request_token is None
    assert recipient_emails == []


def test_order_is_not_canceled_when_late_hold_cannot_be_released(
    admin_client, seller, stripe_stub, monkeypatch
):
    order = _hold_order(seller)
    _finish_checkout(stripe_stub, payment_status="unpaid", payment_intent="pi_test_123")

    def _boom(*_a, **_k):
        raise stripe.error.APIConnectionError("stripe down")

    monkeypatch.setattr(stripe.PaymentIntent, "cancel", staticmethod(_boom))

    assert _cancel(admin_client, order["id"]).status_code == 502
    assert _state(order["id"]) == ("no_address", "pending")


def test_payment_still_processing_blocks_cancel(admin_client, seller, stripe_stub):
    order = create_order(seller, create_prospect(seller)["id"])
    _finish_checkout(stripe_stub, payment_status="unpaid", payment_intent="pi_test_123")
    stripe_stub.retrieved_payment_intent["status"] = "processing"

    assert _cancel(admin_client, order["id"]).status_code == 502
    assert _state(order["id"]) == ("pending_payment", "pending")


def test_charge_made_just_before_cancel_is_recorded_not_refunded(
    admin_client, seller, stripe_stub
):
    order = create_order(seller, create_prospect(seller)["id"])
    _finish_checkout(stripe_stub, payment_status="paid", payment_intent="pi_test_123")

    resp = _cancel(admin_client, order["id"])

    assert resp.status_code == 409
    assert "already paid" in resp.json()["detail"]
    assert _state(order["id"]) == ("queued", "paid")
    assert stripe_stub.payment_intent_cancel_calls == []


def test_free_checkout_can_be_canceled(admin_client, seller, stripe_stub):
    order = _hold_order(seller)
    _finish_checkout(stripe_stub, payment_status="no_payment_required", payment_intent=None)

    assert _cancel(admin_client, order["id"]).status_code == 200
    assert _state(order["id"])[0] == "canceled"
    assert stripe_stub.payment_intent_cancel_calls == []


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
        {"payment_status": "owed", "status": "queued"},
        {"payment_status": "paid", "status": "queued"},
        # The admin form sends the status on every save, including notes-only edits.
        {"status": "canceled"},
    ],
    ids=["no-session", "monthly", "paid", "already-canceled"],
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
    assert _row(ann["id"]).stripe_checkout_session_id == old_session
    params = stripe_stub.session_create_calls[-1]
    assert len(params["line_items"]) == 2
    assert params["metadata"]["gift_order_ids"] == f"{bob['id']},{cat['id']}"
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
        stripe_stub, payment_status="paid", payment_intent="pi_test_123", amount_total=300
    )

    assert _cancel(admin_client, orders[0]["id"]).status_code == 409
    assert [_state(o["id"]) for o in orders] == [("queued", "paid")] * 3
