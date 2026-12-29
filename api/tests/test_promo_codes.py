"""Promo codes: made by an admin, taken off the price when an order is placed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from conftest import create_order, place_order, review_path, save_card
from test_mcp_order_messages import SHIP, claude, tool  # noqa: F401

INVALID = "That promo code isn't valid."


@pytest.fixture
def promo(admin_client, stripe_stub):
    """Makes a code on the admin page. The gift costs $64.00."""
    stripe_stub.retrieved_price["unit_amount"] = 6400

    def make(code: str = "SAVE20", discount_percentage: int = 20, **details) -> dict:
        made = admin_client.post(
            "/admin/promo-codes",
            json={"code": code, "discount_percentage": discount_percentage, **details},
        )
        assert made.status_code == 201, made.text
        return made.json()

    return make


@pytest.fixture
def set_end(admin_client):
    def change(promo_code: dict, expires_at: datetime | None) -> dict:
        changed = admin_client.patch(
            f"/admin/promo-codes/{promo_code['id']}",
            json={"expires_at": expires_at.isoformat() if expires_at else None},
        )
        assert changed.status_code == 200, changed.text
        return changed.json()

    return change


def _saved_price(order_id: int) -> int:
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        return db.get(GiftOrderModel, order_id).price_cents


def _quote(client, code: str | None = None, *, expect: int = 200) -> dict:
    params = {"promo_code": code} if code else {}
    resp = client.get("/order-quote", params=params)
    assert resp.status_code == expect, resp.text
    return resp.json()


def _send_form(client, prospect_id: int, **changes):
    gift = {
        "prospect_id": prospect_id,
        "recipient_name": "Dana Buyer",
        "note": "Thanks!",
        **SHIP,
    }
    return client.post("/gift-orders/place", json={"gift": gift, **changes})


def test_the_order_form_saves_the_lower_price(auth_client, prospect_id, stripe_stub, promo):
    promo()
    label = save_card(auth_client, stripe_stub)
    quote = _quote(auth_client, " save20 ")
    assert (quote["total_cents"], quote["discount_cents"]) == (5120, 1280)
    assert quote["promo_code"] == "SAVE20"

    placed = _send_form(
        auth_client, prospect_id, promo_code="SAVE20", total_cents=5120, card_label=label
    )
    assert placed.status_code == 200, placed.text
    assert _saved_price(placed.json()["order_id"]) == 5120


def test_without_a_code_nothing_changes(auth_client, promo):
    promo()
    quote = _quote(auth_client)
    assert (quote["total_cents"], quote["discount_cents"], quote["promo_code"]) == (6400, 0, None)


def test_the_card_is_charged_the_price_saved_even_if_the_code_ended(
    auth_client, admin_client, prospect_id, stripe_stub, promo, set_end
):
    code = promo()
    order = create_order(auth_client, prospect_id)
    place_order(
        auth_client, stripe_stub, order["review_url"], promo_code="SAVE20", total_cents=5120
    )
    assert stripe_stub.charged == []
    set_end(code, datetime.now(UTC))
    charged = admin_client.post(f"/admin/gift-orders/{order['id']}/charge")
    assert charged.status_code == 200, charged.text
    assert stripe_stub.charged == [5120]
    assert (charged.json()["promo_code"], charged.json()["discount_percentage"]) == ("SAVE20", 20)


def test_every_gift_in_a_file_gets_the_discount(
    auth_client, admin_client, prospect_id, stripe_stub, promo
):
    odd = promo("ODD", 13)
    stripe_stub.retrieved_price["unit_amount"] = 6399
    ids = [create_order(auth_client, prospect_id)["id"] for _ in range(3)]
    path = f"/reviews/{','.join(map(str, ids))}"
    review = auth_client.get(path, params={"promo_code": "ODD"}).json()
    # Each gift is its own charge, so each price is rounded and the total is their sum.
    assert [gift["price_cents"] for gift in review["gifts"]] == [6399] * 3
    assert (review["total_cents"], review["discount_cents"]) == (5567 * 3, 832 * 3)
    place_order(
        auth_client, stripe_stub, path, promo_code="ODD", total_cents=review["total_cents"]
    )
    assert [_saved_price(order_id) for order_id in ids] == [5567] * 3
    listed = admin_client.get("/admin/promo-codes").json()
    assert [(code["id"], code["order_count"]) for code in listed] == [(odd["id"], 3)]


def test_a_code_that_was_turned_off_places_nothing(
    auth_client, prospect_id, stripe_stub, promo, set_end
):
    code = promo()
    order = create_order(auth_client, prospect_id)
    set_end(code, datetime.now(UTC))
    refused = place_order(
        auth_client,
        stripe_stub,
        order["review_url"],
        promo_code="SAVE20",
        total_cents=5120,
        expect=400,
    )
    assert refused["detail"] == INVALID
    assert auth_client.get(review_path(order["review_url"])).json()["state"] == "draft"


def test_the_discount_needs_the_code_not_just_a_lower_total(
    auth_client, prospect_id, stripe_stub, promo
):
    promo()
    order = create_order(auth_client, prospect_id)
    place_order(auth_client, stripe_stub, order["review_url"], total_cents=5120, expect=409)


def test_codes_end_and_can_be_turned_back_on(auth_client, promo, set_end):
    code = promo(expires_at=(datetime.now(UTC) + timedelta(days=1)).isoformat())
    assert code["is_active"] is True
    assert _quote(auth_client, "SAVE20")["total_cents"] == 5120

    assert set_end(code, datetime.now(UTC) - timedelta(seconds=1))["is_active"] is False
    assert _quote(auth_client, "SAVE20", expect=400)["detail"] == INVALID

    assert set_end(code, None)["is_active"] is True
    assert _quote(auth_client, "SAVE20")["total_cents"] == 5120


def test_unknown_code(auth_client, promo):
    promo()
    assert _quote(auth_client, "NOPE", expect=400)["detail"] == INVALID


def test_a_gift_cannot_cost_less_than_stripe_can_charge(auth_client, stripe_stub, promo):
    promo("ALMOSTFREE", 99)
    stripe_stub.retrieved_price["unit_amount"] = 4000
    refused = _quote(auth_client, "ALMOSTFREE", expect=400)["detail"]
    assert refused == "That promo code can't be used: a gift can't cost less than $0.50."


def test_codes_are_unique_whatever_the_capitals(admin_client, promo):
    assert promo("save-20")["code"] == "SAVE-20"
    again = admin_client.post(
        "/admin/promo-codes", json={"code": "Save-20", "discount_percentage": 30}
    )
    assert (again.status_code, again.json()["detail"]) == (409, "SAVE-20 already exists.")
    listed = admin_client.get("/admin/promo-codes").json()
    assert [(code["code"], code["discount_percentage"]) for code in listed] == [("SAVE-20", 20)]


@pytest.mark.parametrize(
    "details",
    [
        {"discount_percentage": 0},
        {"discount_percentage": 100},
        {"discount_percentage": 12.5},
        {"code": "AB"},
        {"code": "SAVE 20"},
    ],
)
def test_codes_an_admin_cannot_make(admin_client, details):
    payload = {"code": "SAVE20", "discount_percentage": 20, **details}
    assert admin_client.post("/admin/promo-codes", json=payload).status_code == 422


def test_only_admins_manage_codes(auth_client, promo):
    code = promo()
    new = {"code": "MINE", "discount_percentage": 99}
    assert auth_client.get("/admin/promo-codes").status_code == 403
    assert auth_client.post("/admin/promo-codes", json=new).status_code == 403
    changed = auth_client.patch(f"/admin/promo-codes/{code['id']}", json={"expires_at": None})
    assert changed.status_code == 403


def test_claude_places_an_order_with_a_code(
    claude, auth_client, prospect_id, stripe_stub, promo  # noqa: F811
):
    promo()
    save_card(auth_client, stripe_stub)
    details = {
        "prospect_id": prospect_id,
        "recipient_name": "Dana Buyer",
        "note": "Thanks!",
        "promo_code": "save20",
        **SHIP,
    }
    draft = claude("draft_gift_order", details)["structuredContent"]
    assert draft["total_cents"] == 5120
    assert "Promo code: SAVE20 (20% off).\nTotal: $51.20." in draft["summary"]
    agreed = {key: draft[key] for key in ("draft_id", "total_cents", "card_last4")}
    placed = claude("confirm_gift_order", agreed)["structuredContent"]
    assert placed["placed"] is True
    assert _saved_price(placed["order"]["id"]) == 5120


def test_claude_without_a_saved_card_says_where_the_code_goes(
    claude, prospect_id, promo  # noqa: F811
):
    promo()
    details = {
        "prospect_id": prospect_id,
        "recipient_name": "Dana Buyer",
        "note": "Thanks!",
        "promo_code": "SAVE20",
        **SHIP,
    }
    draft = claude("draft_gift_order", details)["structuredContent"]
    agreed = {key: draft[key] for key in ("draft_id", "total_cents")}
    answer = claude("confirm_gift_order", agreed)["structuredContent"]
    assert answer["placed"] is False
    assert "enters promo code SAVE20 on that page" in answer["message"]
