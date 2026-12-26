"""/pay links: our link to an order's Stripe Checkout, for emails and AI tools."""

from __future__ import annotations

import pytest
import stripe
from conftest import create_order


def _row(order_id: int):
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        return db.get(GiftOrderModel, order_id)


def _update(order_id: int, **values) -> None:
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        order = db.get(GiftOrderModel, order_id)
        for name, value in values.items():
            setattr(order, name, value)
        db.commit()


def _open(client, token: str) -> dict:
    resp = client.post(f"/public/pay/{token}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _import(client, rows: int) -> list[dict]:
    header = "Name,Email,Cookies,Street,City,State,ZIP,Note\n"
    body = "".join(
        f"Buyer {n},buyer{n}@example.com,4,{n} Main St,Austin,TX,78701,Thanks\n"
        for n in range(1, rows + 1)
    )
    resp = client.post(
        "/gift-orders/import", files={"file": ("orders.csv", header + body, "text/csv")}
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["created"]


def _expire_checkout(stripe_stub) -> None:
    stripe_stub.retrieved_session = {
        **stripe_stub.retrieved_session,
        "status": "expired",
        "url": None,
    }


def _complete_checkout(stripe_stub, payment_status: str) -> None:
    stripe_stub.retrieved_session = {
        **stripe_stub.retrieved_session,
        "mode": "payment",
        "status": "complete",
        "payment_status": payment_status,
        "url": None,
        "amount_total": 100,
        "currency": "usd",
    }


@pytest.fixture
def anyone(make_client):
    """A browser with no CloseAndKeep login."""
    return make_client()


def test_link_opens_the_orders_checkout_without_login(
    auth_client, anyone, prospect_id, stripe_stub
):
    order = create_order(auth_client, prospect_id)
    token = _row(order["id"]).pay_token
    assert len(token) >= 43

    first, second = _open(anyone, token), _open(anyone, token)

    # Clicking twice reuses the one open Checkout.
    assert first == second
    assert first == {"checkout_url": order["checkout_url"], "payment_state": "needs_checkout"}
    assert len(stripe_stub.session_create_calls) == 1


def test_expired_checkout_is_replaced_and_the_link_stays_the_same(
    auth_client, anyone, prospect_id, stripe_stub
):
    order = create_order(auth_client, prospect_id)
    token = _row(order["id"]).pay_token
    _expire_checkout(stripe_stub)

    opened = _open(anyone, token)

    assert opened["checkout_url"] != order["checkout_url"]
    assert len(stripe_stub.session_create_calls) == 2
    row = _row(order["id"])
    assert row.pay_token == token
    assert row.stripe_checkout_session_id == "cs_test_created_2"


def test_paid_order_has_nothing_to_pay(
    auth_client, anyone, prospect_id, stripe_stub, monkeypatch
):
    receipts = []
    monkeypatch.setattr(
        "app.stripe_payments.send_orderer_receipt", lambda **kw: receipts.append(kw)
    )
    order = create_order(auth_client, prospect_id)
    token = _row(order["id"]).pay_token
    # Paid at Stripe, but the webhook hasn't arrived.
    _complete_checkout(stripe_stub, "paid")

    assert _open(anyone, token) == {"checkout_url": None, "payment_state": "paid"}
    assert _open(anyone, token) == {"checkout_url": None, "payment_state": "paid"}
    assert len(receipts) == 1
    assert len(stripe_stub.session_create_calls) == 1


def test_completed_checkout_still_settling_is_not_paid_twice(
    auth_client, anyone, prospect_id, stripe_stub
):
    order = create_order(auth_client, prospect_id)
    _complete_checkout(stripe_stub, "unpaid")

    opened = _open(anyone, _row(order["id"]).pay_token)

    assert opened == {"checkout_url": None, "payment_state": "confirming"}
    assert len(stripe_stub.session_create_calls) == 1


def test_canceled_order_has_nothing_to_pay(auth_client, anyone, prospect_id, stripe_stub):
    order = create_order(auth_client, prospect_id)
    _update(order["id"], status="canceled", payment_status="canceled")

    opened = _open(anyone, _row(order["id"]).pay_token)

    assert opened == {"checkout_url": None, "payment_state": "canceled"}


def test_unknown_link_is_404(anyone, stripe_stub):
    resp = anyone.post("/public/pay/not-a-real-token")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "This payment link is invalid."


def test_opening_twice_too_often_is_rate_limited(anyone, stripe_stub):
    codes = {anyone.post("/public/pay/guess").status_code for _ in range(61)}
    assert codes == {404, 429}


def test_stripe_down_starts_no_checkout(
    auth_client, anyone, prospect_id, stripe_stub, monkeypatch
):
    order = create_order(auth_client, prospect_id)

    def fail(*_args, **_kwargs):
        raise stripe.error.APIConnectionError("Network error")

    monkeypatch.setattr(stripe.checkout.Session, "retrieve", staticmethod(fail))
    resp = anyone.post(f"/public/pay/{_row(order['id']).pay_token}")

    assert resp.status_code == 502
    assert len(stripe_stub.session_create_calls) == 1


def test_orders_in_one_checkout_share_a_link(auth_client, anyone, stripe_stub):
    orders = _import(auth_client, 3)
    (token,) = {_row(o["id"]).pay_token for o in orders}
    _expire_checkout(stripe_stub)

    _open(anyone, token)

    assert len(stripe_stub.session_create_calls[-1]["line_items"]) == 3


def test_order_paid_on_its_own_leaves_the_batch_link(auth_client, anyone, stripe_stub):
    first, *rest = _import(auth_client, 3)
    batch_token = _row(first["id"]).pay_token
    _expire_checkout(stripe_stub)

    # Complete checkout on one order starts a Checkout for it alone.
    resp = auth_client.post(f"/gift-orders/{first['id']}/checkout")
    assert resp.status_code == 200, resp.text
    assert _row(first["id"]).pay_token != batch_token

    # The batch link must not open a second Checkout that includes it.
    _open(anyone, batch_token)
    metadata = stripe_stub.session_create_calls[-1]["metadata"]
    assert metadata["gift_order_ids"] == ",".join(str(o["id"]) for o in rest)


def test_link_survives_another_order_leaving_the_checkout(
    auth_client, anyone, stripe_stub
):
    """An order no longer in the shared Checkout doesn't cause a second one."""
    first, second = _import(auth_client, 2)
    token = _row(first["id"]).pay_token
    _update(second["id"], stripe_checkout_session_id=None)

    opened = _open(anyone, token)

    assert opened["checkout_url"] == first["checkout_url"]
    assert len(stripe_stub.session_create_calls) == 1


def test_canceling_one_order_keeps_the_batch_link(
    auth_client, admin_client, anyone, stripe_stub
):
    first, *rest = _import(auth_client, 3)
    token = _row(first["id"]).pay_token

    resp = admin_client.patch(f"/admin/gift-orders/{first['id']}", json={"status": "canceled"})
    assert resp.status_code == 200, resp.text

    assert {_row(o["id"]).pay_token for o in rest} == {token}


# --- The address arrives first, then the seller pays --------------------------


@pytest.fixture
def due_emails(monkeypatch) -> list[dict]:
    sent: list[dict] = []
    monkeypatch.setattr(
        "app.stripe_payments.send_seller_payment_due", lambda **kw: sent.append(kw)
    )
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


ADDRESS = {"shipping_address": "456 Oak Ave\nAustin, TX 78701"}


@pytest.mark.parametrize("path", ["address-requests", "redeem"])
def test_address_arriving_emails_the_seller_a_working_link(
    auth_client, anyone, prospect_id, stripe_stub, due_emails, path
):
    order = _ask_for_address(auth_client, prospect_id)
    row = _row(order["id"])
    code = row.address_request_token if path == "address-requests" else row.redeem_code

    assert anyone.post(f"/public/{path}/{code}", json=ADDRESS).status_code == 200
    anyone.post(f"/public/{path}/{code}", json=ADDRESS)

    (email,) = due_emails
    assert email["seller_email"] == "seller@example.com"
    token = _row(order["id"]).pay_token
    assert email["pay_url"].endswith(f"/pay/{token}")
    # Checkout would expire within a day, so it starts when the link is opened.
    assert stripe_stub.session_create_calls == []

    first, second = _open(anyone, token), _open(anyone, token)
    assert first == second
    assert first["checkout_url"] and first["payment_state"] == "needs_checkout"
    assert len(stripe_stub.session_create_calls) == 1


def test_admin_adding_the_address_emails_the_seller_once(
    auth_client, admin_client, prospect_id, stripe_stub, due_emails
):
    order = _ask_for_address(auth_client, prospect_id)
    url = f"/admin/gift-orders/{order['id']}"

    assert admin_client.patch(url, json=ADDRESS).status_code == 200
    assert admin_client.patch(url, json={"admin_notes": "Called them"}).status_code == 200

    assert [e["order_id"] for e in due_emails] == [order["id"]]


def test_admin_adding_the_address_while_canceling_sends_no_link(
    auth_client, admin_client, prospect_id, stripe_stub, due_emails
):
    order = _ask_for_address(auth_client, prospect_id)
    resp = admin_client.patch(
        f"/admin/gift-orders/{order['id']}", json={**ADDRESS, "status": "canceled"}
    )
    assert resp.status_code == 200, resp.text
    assert due_emails == []


def test_order_page_checkout_keeps_the_emailed_link(
    auth_client, anyone, prospect_id, stripe_stub, due_emails
):
    order = _ask_for_address(auth_client, prospect_id)
    anyone.post(
        f"/public/address-requests/{_row(order['id']).address_request_token}", json=ADDRESS
    )
    token = _row(order["id"]).pay_token

    paid_from_page = auth_client.post(f"/gift-orders/{order['id']}/checkout").json()

    assert _open(anyone, token)["checkout_url"] == paid_from_page["checkout_url"]
    assert len(stripe_stub.session_create_calls) == 1


def test_payment_due_email_escapes_the_recipient_name(monkeypatch):
    from app import order_email

    sent: list[dict] = []
    monkeypatch.setattr(order_email, "_send", lambda **kw: sent.append(kw))
    order_email.send_seller_payment_due(
        order_id=1,
        seller_email="seller@example.com",
        recipient_name="<b>Dana</b>",
        gift_label="4 cookies",
        pay_url="https://closeandkeep.test/pay/abc",
        order_url="https://closeandkeep.test/orders/1",
    )
    assert "<b>Dana</b>" not in sent[0]["html_body"]
    assert "https://closeandkeep.test/pay/abc" in sent[0]["html_body"]
    assert "https://closeandkeep.test/pay/abc" in sent[0]["text_body"]
