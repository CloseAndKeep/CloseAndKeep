"""Promo codes: made in Stripe, checked when the order is placed, locked from then on."""

from __future__ import annotations

import pytest

from conftest import create_order, place_order


@pytest.fixture(autouse=True)
def prices(stripe_stub):
    stripe_stub.retrieved_price["unit_amount"] = 6400


def _path(order: dict) -> str:
    return f"/reviews/{order['review_url'].rsplit('/', 1)[1]}"


def _apply(client, order: dict, code: str, expect: int = 200) -> dict:
    resp = client.put(f"{_path(order)}/promo-code", json={"code": code})
    assert resp.status_code == expect, resp.text
    return resp.json()


@pytest.fixture
def order(auth_client, prospect_id, stripe_stub) -> dict:
    return create_order(auth_client, prospect_id)


@pytest.mark.parametrize(
    ("coupon", "total"),
    [
        ({"percent_off": 20}, 5120),
        ({"percent_off": 33.33}, 4267),
        ({"amount_off": 1000}, 5400),
        ({"amount_off": 6350}, 50),
    ],
)
def test_a_code_lowers_the_total(auth_client, order, stripe_stub, coupon, total):
    stripe_stub.add_promo_code("SWEET", **coupon)
    review = _apply(auth_client, order, " sweet ")
    assert (review["promo_code"], review["total_cents"]) == ("SWEET", total)
    assert review["gifts"][0]["price_cents"] - review["discount_cents"] == total
    assert f"${total / 100:.2f}" in review["new_card_agreement"]


def test_the_discounted_price_is_locked_when_the_order_is_placed(
    auth_client, admin_client, order, stripe_stub
):
    stripe_stub.add_promo_code("SWEET", percent_off=20)
    _apply(auth_client, order, "SWEET")
    place_order(auth_client, stripe_stub, order["review_url"])
    stripe_stub.promo_codes.clear()  # The code expires before the gift is sent.

    admin_client.post(f"/admin/gift-orders/{order['id']}/charge")

    assert stripe_stub.charged == [5120]
    [payment] = stripe_stub.payments.values()
    assert payment["metadata"]["promo_code"] == "SWEET"


def test_a_code_that_stops_working_before_placing_is_not_used(auth_client, order, stripe_stub):
    stripe_stub.add_promo_code("SWEET", percent_off=20)
    _apply(auth_client, order, "SWEET")
    stripe_stub.promo_codes.clear()

    refused = auth_client.post(f"{_path(order)}/place", json={"total_cents": 5120, "agreement": ""})
    assert refused.status_code == 400  # No card yet.
    form = auth_client.post(f"{_path(order)}/card-setup").json()
    card = stripe_stub.finish_card_form(form["client_secret"])
    refused = auth_client.post(
        f"{_path(order)}/place",
        json={"total_cents": 5120, "agreement": "", "setup_intent_id": card},
    )
    assert refused.status_code == 409
    assert refused.json()["detail"].startswith("That code isn't valid. The total is now $64.00.")

    review = auth_client.get(_path(order)).json()
    assert (review["promo_problem"], review["total_cents"]) == ("That code isn't valid.", 6400)
    place_order(auth_client, stripe_stub, order["review_url"], setup_intent_id=card)
    assert auth_client.get(f"/gift-orders/{order['id']}").json()["price_cents"] == 6400


@pytest.mark.parametrize(
    ("rules", "coupon"),
    [
        ({"max_redemptions": 5}, {}),
        ({"customer": "cus_x"}, {}),
        ({"restrictions": {"first_time_transaction": True}}, {}),
        ({"restrictions": {"minimum_amount": 1000}}, {}),
        ({}, {"max_redemptions": 5}),
        ({}, {"applies_to": {"products": ["prod_x"]}}),
        ({}, {"valid": False}),
        ({}, {"percent_off": None, "amount_off": 500, "currency": "eur"}),
        ({}, {"percent_off": 100}),
        ({}, {"percent_off": None, "amount_off": 6351}),
    ],
)
def test_codes_we_cannot_honor_are_refused(auth_client, order, stripe_stub, rules, coupon):
    stripe_stub.add_promo_code("NOPE", rules=rules, **{"percent_off": 10, **coupon})
    _apply(auth_client, order, "NOPE", expect=400)
    assert auth_client.get(_path(order)).json()["total_cents"] == 6400


def test_an_unknown_code_keeps_the_one_already_applied(auth_client, order, stripe_stub):
    stripe_stub.add_promo_code("SWEET", percent_off=20)
    _apply(auth_client, order, "SWEET")
    _apply(auth_client, order, "TYPO", expect=400)
    assert auth_client.get(_path(order)).json()["promo_code"] == "SWEET"
    assert _apply(auth_client, order, "")["total_cents"] == 6400


@pytest.mark.parametrize("rows", [1, 2])
def test_no_codes_on_csv_orders(auth_client, stripe_stub, rows):
    stripe_stub.add_promo_code("SWEET", percent_off=20)
    csv = "Name,Email,Cookies,Address\n" + "Jane,jane@example.com,4,\n" * rows
    imported = auth_client.post(
        "/gift-orders/import", files={"file": ("g.csv", csv.encode(), "text/csv")}
    ).json()
    assert auth_client.get(_path(imported)).json()["can_use_promo_code"] is False
    _apply(auth_client, imported, "SWEET", expect=400)


def test_a_placed_order_does_not_take_a_code(auth_client, order, stripe_stub):
    stripe_stub.add_promo_code("SWEET", percent_off=20)
    place_order(auth_client, stripe_stub, order["review_url"])
    _apply(auth_client, order, "SWEET", expect=409)


def test_codes_cannot_be_guessed_at(auth_client, order):
    for _ in range(20):
        _apply(auth_client, order, "GUESS", expect=400)
    _apply(auth_client, order, "GUESS", expect=429)
