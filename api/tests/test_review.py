"""The review page: the only place an order is placed. Placing never charges."""

from __future__ import annotations

import pytest
import stripe

from conftest import (
    create_order,
    new_card,
    order_with_unknown_address,
    place_order,
    review_path,
    save_card,
    signup,
    what_was_shown,
)


@pytest.fixture(autouse=True)
def no_charges(monkeypatch, stripe_stub):
    """Nothing here may take money."""

    def refuse(**_params):
        raise AssertionError("a card was charged")

    monkeypatch.setattr(stripe.PaymentIntent, "create", staticmethod(refuse))


@pytest.fixture
def address_emails(monkeypatch) -> list[str]:
    """Recipients we emailed for their address."""
    import app.stripe_payments as sp

    sent: list[str] = []
    monkeypatch.setattr(
        sp,
        "send_recipient_address_request",
        lambda **kw: sent.append(kw["recipient_email"]) or True,
    )
    return sent


CSV = (
    "Name,Email,Cookies,Address\n"
    "Jane Smith,jane@example.com,4,\"123 Main St, Springfield, IL 62704\"\n"
    "Bob Jones,bob@example.com,12,\n"
)


def _import_csv(client) -> dict:
    resp = client.post(
        "/gift-orders/import", files={"file": ("gifts.csv", CSV.encode(), "text/csv")}
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# --- Placing ---------------------------------------------------------------


def test_review_shows_the_gift_total_and_card(auth_client, prospect_id, stripe_stub):
    order = create_order(auth_client, prospect_id)
    save_card(auth_client, stripe_stub)

    review = auth_client.get(review_path(order["review_url"])).json()
    assert review["state"] == "draft"
    assert review["total_cents"] == stripe_stub.retrieved_price["unit_amount"]
    assert review["gifts"][0]["shipping_address"] == order["shipping_address"]
    assert review["card_label"] == "Visa ending in 4242"
    assert review["gifts"][0]["prospect_email"] == "dana@example.com"


def test_placing_with_a_known_address_makes_it_ready_and_charges_nothing(
    auth_client, prospect_id, stripe_stub
):
    order = create_order(auth_client, prospect_id)
    placed = place_order(auth_client, stripe_stub, order["review_url"])

    assert placed["state"] == "placed"
    gift = auth_client.get(f"/gift-orders/{order['id']}").json()
    assert (gift["status"], gift["payment_status"]) == ("ready", "pending")
    assert gift["price_cents"] == stripe_stub.retrieved_price["unit_amount"]
    assert gift["review_url"] is None


def test_placing_with_an_unknown_address_emails_the_recipient_once(
    auth_client, prospect_id, stripe_stub, address_emails
):
    gift = order_with_unknown_address(auth_client, stripe_stub, prospect_id)
    assert gift["status"] == "no_address"
    assert gift["redeem_code"]
    assert address_emails == ["dana@example.com"]


def test_nobody_is_emailed_before_the_order_is_placed(auth_client, stripe_stub, address_emails):
    imported = _import_csv(auth_client)
    assert address_emails == []
    assert all(gift["status"] == "draft" for gift in imported["created"])

    placed = place_order(auth_client, stripe_stub, imported["review_url"])
    assert address_emails == ["bob@example.com"]
    assert [gift["status"] for gift in placed["gifts"]] == ["ready", "no_address"]


def test_placing_twice_places_once(auth_client, prospect_id, stripe_stub, address_emails):
    order = order_with_unknown_address(auth_client, stripe_stub, prospect_id)
    again = auth_client.post(
        f"/reviews/{order['id']}/place",
        json={"total_cents": order["price_cents"], "card_label": "Visa ending in 4242"},
    )
    assert again.status_code == 200
    assert again.json()["state"] == "placed"
    assert address_emails == ["dana@example.com"]


def test_the_price_card_and_time_are_kept_on_the_order(auth_client, prospect_id, stripe_stub):
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    order = create_order(auth_client, prospect_id)
    place_order(auth_client, stripe_stub, order["review_url"])
    with SessionLocal() as db:
        saved = db.get(GiftOrderModel, order["id"])
        assert (saved.price_cents, saved.stripe_payment_method_id) == (100, "pm_1")
        assert saved.placed_at is not None


def test_placing_again_while_emails_are_sending_emails_each_person_once(
    auth_client, stripe_stub, monkeypatch
):
    import app.stripe_payments as sp

    imported = _import_csv(auth_client)
    save_card(auth_client, stripe_stub)
    path = review_path(imported["review_url"])
    shown = what_was_shown(auth_client, path)
    sent: list[str] = []

    def slow_email(**kwargs):
        if not sent:
            sent.append(kwargs["recipient_email"])
            assert auth_client.post(f"{path}/place", json=shown).status_code == 200
        else:
            sent.append(kwargs["recipient_email"])
        return True

    monkeypatch.setattr(sp, "send_recipient_address_request", slow_email)
    assert auth_client.post(f"{path}/place", json=shown).status_code == 200
    assert sent == ["bob@example.com"]


# --- Placing that fails changes nothing -------------------------------------


def _assert_not_placed(client, order_id: int, address_emails: list[str]) -> None:
    order = client.get(f"/gift-orders/{order_id}").json()
    assert (order["status"], order["price_cents"]) == ("draft", None)
    assert address_emails == []


def test_a_changed_price_stops_the_order(auth_client, stripe_stub, address_emails):
    imported = _import_csv(auth_client)
    save_card(auth_client, stripe_stub)
    resp = auth_client.post(f"{review_path(imported['review_url'])}/place", json={"total_cents": 1, "card_label": "Visa ending in 4242"})
    assert resp.status_code == 409
    assert "The total is now $" in resp.json()["detail"]
    _assert_not_placed(auth_client, imported["created"][1]["id"], address_emails)


def test_a_card_the_seller_was_not_shown_stops_the_order(
    auth_client, stripe_stub, address_emails
):
    imported = _import_csv(auth_client)
    path = review_path(imported["review_url"])
    save_card(auth_client, stripe_stub)
    shown = what_was_shown(auth_client, path)
    save_card(auth_client, stripe_stub, brand="mastercard", last4="4444")  # In another tab.

    resp = auth_client.post(f"{path}/place", json=shown)
    assert resp.status_code == 409
    assert "changed since you opened this page" in resp.json()["detail"]
    _assert_not_placed(auth_client, imported["created"][1]["id"], address_emails)


def test_no_card_stops_the_order(auth_client, stripe_stub, address_emails):
    imported = _import_csv(auth_client)
    path = review_path(imported["review_url"])
    shown = what_was_shown(auth_client, path)
    assert auth_client.post(f"{path}/place", json=shown).status_code == 400
    auth_client.post("/auth/me/card/setup")  # opened, never finished
    unfinished = auth_client.post(
        f"{path}/place", json={**shown, "setup_intent_id": "seti_1"}
    )
    assert unfinished.status_code == 400
    _assert_not_placed(auth_client, imported["created"][1]["id"], address_emails)


def test_if_one_order_cannot_be_placed_none_are(auth_client, stripe_stub, address_emails):
    """Someone places one of the file's orders in the middle of placing them all."""
    import app.orders as orders

    imported = _import_csv(auth_client)
    first, second = (order["id"] for order in imported["created"])
    save_card(auth_client, stripe_stub)
    path = review_path(imported["review_url"])
    shown = what_was_shown(auth_client, path)
    price = orders.gift_price
    asked: list[str] = []

    def cancel_second(gift_id: str) -> int:
        asked.append(gift_id)
        if len(asked) == 2:
            from app.db import SessionLocal
            from app.models import GiftOrderModel

            with SessionLocal() as db:
                db.get(GiftOrderModel, second).status = "canceled"
                db.commit()
        return price(gift_id)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(orders, "gift_price", cancel_second)
        assert auth_client.post(f"{path}/place", json=shown).status_code == 409
    _assert_not_placed(auth_client, first, address_emails)


@pytest.mark.parametrize("numbers", ["{id},{id}", "{id},999", "abc", "{id},", "99999999999"])
def test_a_link_with_a_wrong_number_finds_nothing(auth_client, prospect_id, stripe_stub, numbers):
    order = create_order(auth_client, prospect_id)
    assert auth_client.get(f"/reviews/{numbers.format(id=order['id'])}").status_code == 404


def test_a_canceled_draft_cannot_be_placed(
    auth_client, admin_client, prospect_id, stripe_stub, address_emails
):
    order = create_order(auth_client, prospect_id)
    save_card(auth_client, stripe_stub)
    admin_client.patch(f"/admin/gift-orders/{order['id']}", json={"status": "canceled"})
    place_order(auth_client, stripe_stub, order["review_url"], expect=409)


def test_nobody_can_see_or_place_another_sellers_order(
    auth_client, make_client, prospect_id, stripe_stub
):
    order = create_order(auth_client, prospect_id)
    path = review_path(order["review_url"])
    assert make_client().get(path).status_code == 401

    other = signup(make_client(), "other@example.com")
    save_card(other, stripe_stub)
    assert other.get(path).status_code == 404
    assert other.post(f"{path}/place", json={"total_cents": 1, "card_label": None}).status_code == 404


# --- Which card ------------------------------------------------------------


def test_a_card_for_this_order_only_is_not_saved(auth_client, prospect_id, stripe_stub):
    order = create_order(auth_client, prospect_id)
    setup_intent_id = new_card(auth_client, stripe_stub)
    place_order(auth_client, stripe_stub, order["review_url"], setup_intent_id=setup_intent_id)
    assert auth_client.get("/auth/me/card").json()["label"] is None


def test_ticking_the_box_saves_the_card(auth_client, prospect_id, stripe_stub):
    order = create_order(auth_client, prospect_id)
    setup_intent_id = new_card(auth_client, stripe_stub)
    place_order(
        auth_client,
        stripe_stub,
        order["review_url"],
        setup_intent_id=setup_intent_id,
        save_card=True,
    )
    assert auth_client.get("/auth/me/card").json() == {
        "label": "Visa ending in 4242",
        "gifts_waiting": 1,
    }


def test_a_different_card_for_one_order_leaves_the_saved_card(
    auth_client, prospect_id, stripe_stub
):
    save_card(auth_client, stripe_stub)
    order = create_order(auth_client, prospect_id)
    setup_intent_id = new_card(auth_client, stripe_stub, brand="mastercard", last4="4444"
    )
    place_order(auth_client, stripe_stub, order["review_url"], setup_intent_id=setup_intent_id)
    assert auth_client.get("/auth/me/card").json()["label"] == "Visa ending in 4242"


def test_an_order_card_is_kept_until_its_gifts_are_finished(
    auth_client, admin_client, prospect_id, stripe_stub
):
    order = create_order(auth_client, prospect_id)
    setup_intent_id = new_card(auth_client, stripe_stub)
    place_order(auth_client, stripe_stub, order["review_url"], setup_intent_id=setup_intent_id)
    assert list(stripe_stub.payment_methods) == ["pm_1"]

    admin_client.patch(f"/admin/gift-orders/{order['id']}", json={"status": "canceled"})
    assert stripe_stub.payment_methods == {}


def test_replacing_the_saved_card_keeps_the_old_one_for_gifts_already_ordered(
    auth_client, prospect_id, stripe_stub
):
    order = create_order(auth_client, prospect_id)
    place_order(auth_client, stripe_stub, order["review_url"])
    save_card(auth_client, stripe_stub, brand="mastercard", last4="4444")
    assert list(stripe_stub.payment_methods) == ["pm_1", "pm_2"]


# --- After placing ---------------------------------------------------------


def test_receiving_an_address_makes_the_gift_ready_and_charges_nothing(
    auth_client, prospect_id, stripe_stub
):
    gift = order_with_unknown_address(auth_client, stripe_stub, prospect_id)
    price = gift["price_cents"]
    stripe_stub.retrieved_price["unit_amount"] = price + 500  # A later price change doesn't touch this gift.
    auth_client.post(
        f"/public/redeem/{gift['redeem_code']}", json={"shipping_address": "456 Oak Ave"}
    )
    after = auth_client.get(f"/gift-orders/{gift['id']}").json()
    assert (after["status"], after["payment_status"]) == ("ready", "pending")
    assert after["price_cents"] == price


def test_a_card_removed_in_stripe_is_not_offered(
    auth_client, prospect_id, stripe_stub
):
    save_card(auth_client, stripe_stub)
    order = create_order(auth_client, prospect_id)
    stripe_stub.payment_methods.clear()
    assert auth_client.get(review_path(order["review_url"])).json()["card_label"] is None
