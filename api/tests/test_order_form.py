"""The order form: fill in a gift, pick a card and place it, all in one request."""

from __future__ import annotations

from datetime import timedelta

import pytest
import stripe
from sqlalchemy import update

from conftest import create_prospect, make_order_payload, new_card, save_card, signup


@pytest.fixture(autouse=True)
def no_charges(monkeypatch, stripe_stub):
    """Nothing here may take money."""

    def refuse(**_params):
        raise AssertionError("a card was charged")

    monkeypatch.setattr(stripe.PaymentIntent, "create", staticmethod(refuse))


@pytest.fixture
def address_emails(monkeypatch) -> list[str]:
    import app.stripe_payments as sp

    sent: list[str] = []
    monkeypatch.setattr(
        sp,
        "send_recipient_address_request",
        lambda **kw: sent.append(kw["recipient_email"]) or True,
    )
    return sent


def _quote(client) -> dict:
    resp = client.get("/order-quote")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _form(client, prospect_id: int, *, setup_intent_id=None, gift=None, **changes) -> dict:
    """What the order form sends, for the saved card unless there's a new one."""
    gift = {**make_order_payload(prospect_id), **(gift or {})}
    quote = _quote(client)
    return {
        "gift": gift,
        "total_cents": quote["total_cents"],
        "card_label": quote["card_label"],
        "setup_intent_id": setup_intent_id,
        **changes,
    }


def _place(client, form: dict, *, expect: int = 200) -> dict:
    resp = client.post("/gift-orders/place", json=form)
    assert resp.status_code == expect, resp.text
    return resp.json()


def _orders(client) -> list[dict]:
    return client.get("/gift-orders").json()


def test_the_quote_matches_the_review_page(auth_client, prospect_id, stripe_stub):
    save_card(auth_client, stripe_stub)
    created = auth_client.post("/gift-orders", json=make_order_payload(prospect_id)).json()
    review = auth_client.get(f"/reviews/{created['review_url'].rsplit('/', 1)[1]}").json()
    quote = _quote(auth_client)
    assert quote == {key: review[key] for key in quote}


def test_placing_with_the_saved_card_charges_nothing(auth_client, prospect_id, stripe_stub):
    save_card(auth_client, stripe_stub)
    placed = _place(auth_client, _form(auth_client, prospect_id))

    [order] = _orders(auth_client)
    assert placed == {"order_id": order["id"]}
    assert (order["status"], order["payment_status"]) == ("ready", "pending")
    assert order["price_cents"] == stripe_stub.retrieved_price["unit_amount"]


@pytest.mark.parametrize("keep", [True, False])
def test_a_new_card_is_saved_only_if_asked(auth_client, prospect_id, stripe_stub, keep):
    card = new_card(auth_client, stripe_stub)
    _place(auth_client, _form(auth_client, prospect_id, setup_intent_id=card, save_card=keep))
    saved = auth_client.get("/auth/me/card").json()["label"]
    assert saved == ("Visa ending in 4242" if keep else None)


def test_the_order_names_its_card_until_the_card_is_removed(auth_client, prospect_id, stripe_stub):
    save_card(auth_client, stripe_stub)
    path = f"/gift-orders/{_place(auth_client, _form(auth_client, prospect_id))['order_id']}"
    assert auth_client.get(path).json()["card_label"] == "Visa ending in 4242"

    auth_client.delete("/auth/me/card")
    assert auth_client.get(path).json()["card_label"] is None


def test_asking_for_an_address_emails_the_recipient_once(
    auth_client, prospect_id, stripe_stub, address_emails
):
    save_card(auth_client, stripe_stub)
    ask = {"request_recipient_address": True, "recipient_email": "dana@example.com"}
    form = _form(auth_client, prospect_id, gift=ask)
    assert _place(auth_client, form) == _place(auth_client, form)
    assert address_emails == ["dana@example.com"]
    assert [order["status"] for order in _orders(auth_client)] == ["no_address"]


def test_sending_the_form_twice_orders_once(auth_client, prospect_id, stripe_stub):
    form = _form(
        auth_client, prospect_id, setup_intent_id=new_card(auth_client, stripe_stub), save_card=True
    )
    assert _place(auth_client, form) == _place(auth_client, form)
    assert len(_orders(auth_client)) == 1


def test_the_same_gift_can_be_ordered_again_later(auth_client, prospect_id, stripe_stub):
    from app.db import SessionLocal
    from app.models import GiftOrderModel
    from app.orders import SAME_ORDER_WINDOW

    save_card(auth_client, stripe_stub)
    form = _form(auth_client, prospect_id)
    first = _place(auth_client, form)
    with SessionLocal() as db:
        earlier = db.get(GiftOrderModel, first["order_id"]).placed_at - SAME_ORDER_WINDOW
        db.execute(update(GiftOrderModel).values(placed_at=earlier - timedelta(seconds=1)))
        db.commit()
    assert _place(auth_client, form) != first
    assert len(_orders(auth_client)) == 2


@pytest.mark.parametrize(
    "change",
    [
        {"recipient_name": "Sam Buyer"},
        {"note": "See you soon!"},
        {"shipping_address": "9 Other St\nSpringfield, IL 62704"},
        {"request_recipient_address": True, "recipient_email": "dana@example.com"},
    ],
)
def test_a_different_gift_is_a_new_order(auth_client, prospect_id, stripe_stub, change):
    save_card(auth_client, stripe_stub)
    first = _place(auth_client, _form(auth_client, prospect_id))
    assert _place(auth_client, _form(auth_client, prospect_id, gift=change)) != first


def test_a_draft_or_canceled_order_does_not_count_as_the_same(
    auth_client, admin_client, prospect_id, stripe_stub
):
    save_card(auth_client, stripe_stub)
    form = _form(auth_client, prospect_id)
    draft = auth_client.post("/gift-orders", json=form["gift"]).json()["id"]
    first = _place(auth_client, form)["order_id"]
    assert first != draft
    canceled = admin_client.patch(f"/admin/gift-orders/{first}", json={"status": "canceled"})
    assert canceled.status_code == 200, canceled.text
    assert _place(auth_client, form)["order_id"] != first


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"total_cents": 1}, "The total is now"),
        ({"card_label": "Visa ending in 1111"}, "Your saved card changed"),
    ],
)
def test_nothing_is_saved_if_the_price_or_card_changed(
    auth_client, prospect_id, stripe_stub, address_emails, changes, message
):
    save_card(auth_client, stripe_stub)
    form = _form(auth_client, prospect_id)
    refused = _place(auth_client, {**form, **changes}, expect=409)
    assert message in refused["detail"]
    assert (_orders(auth_client), address_emails) == ([], [])

    # The seller checks it again and the same form goes through.
    _place(auth_client, form)
    assert len(_orders(auth_client)) == 1


def test_nothing_is_saved_without_a_card(auth_client, prospect_id, stripe_stub):
    refused = _place(auth_client, _form(auth_client, prospect_id), expect=400)
    assert refused["detail"] == "Please add a card first."
    assert _orders(auth_client) == []


def test_another_seller_cannot_use_the_prospect(
    auth_client, make_client, prospect_id, stripe_stub
):
    save_card(auth_client, stripe_stub)
    form = _form(auth_client, prospect_id)
    first = _place(auth_client, form)

    other = signup(make_client(), "other@example.com")
    save_card(other, stripe_stub)
    _place(other, form, expect=404)
    own = {**form["gift"], "prospect_id": create_prospect(other)["id"]}
    assert _place(other, {**form, "gift": own}) != first
    assert len(_orders(auth_client)) == len(_orders(other)) == 1


def test_an_api_key_cannot_use_the_order_form(auth_client, make_client, prospect_id, stripe_stub):
    save_card(auth_client, stripe_stub)
    form = _form(auth_client, prospect_id)
    key = auth_client.post("/api-keys", json={"name": "Agent"}).json()["api_key"]
    api, headers = make_client(), {"Authorization": f"Bearer {key}"}
    assert api.post("/gift-orders/place", json=form, headers=headers).status_code == 403
    assert api.get("/order-quote", headers=headers).status_code == 403
