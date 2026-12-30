"""Sending gifts from Claude: what the seller sees, agrees to, and what happens then."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe

import pytest
from sqlalchemy import func, select

from conftest import place_order, save_card

SHIP = {
    "shipping_street": "123 Main St",
    "shipping_city": "Austin",
    "shipping_state": "TX",
    "shipping_postal_code": "78701",
}


def gift(**details) -> dict:
    return {
        "recipient_name": "Dana Buyer",
        "recipient_email": "dana@example.com",
        "note": "Thanks for the demo!",
        **details,
    }


def _connect(email: str) -> str:
    """Sign Claude in for this seller, as finishing Connect does."""
    from app.db import SessionLocal
    from app.mcp_oauth import ACCESS_TOKEN_PREFIX, hash_secret, mcp_resource_url
    from app.models import McpOAuthTokenModel, UserModel

    token = ACCESS_TOKEN_PREFIX + token_urlsafe(24)
    later = datetime.now(UTC) + timedelta(hours=1)
    with SessionLocal() as db:
        user = db.scalar(select(UserModel).where(UserModel.email == email))
        db.add(
            McpOAuthTokenModel(
                access_token_hash=hash_secret(token),
                refresh_token_hash=hash_secret(token + "r"),
                client_id="claude",
                user_id=user.id,
                scopes="orders:read orders:write",
                resource=mcp_resource_url(),
                access_expires_at=later,
                refresh_expires_at=later,
            )
        )
        db.commit()
    return token


@pytest.fixture
def tool(make_client):
    mcp_client = make_client()

    def _tool(token: str, name: str, arguments: dict) -> dict:
        res = mcp_client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )
        assert res.status_code == 200, res.text
        return res.json()["result"]

    return _tool


@pytest.fixture
def claude(auth_client, tool, stripe_stub):
    """Calls a tool as Claude, connected to the seller's account."""
    stripe_stub.retrieved_price["unit_amount"] = 6400
    token = _connect("seller@example.com")
    return lambda name, arguments: tool(token, name, arguments)


def ok(result: dict) -> dict:
    assert result["isError"] is False, result
    return result["structuredContent"]


def refused(result: dict) -> str:
    assert result["isError"] is True, result
    return result["content"][0]["text"]


def create(claude, *gifts: dict, **extra) -> dict:
    return ok(claude("create_gift_orders", {"gifts": list(gifts), **extra}))


def place(claude, created: dict, **changes) -> dict:
    agreed = {"order_ids": created["order_ids"], "total_cents": created["total_cents"]}
    return claude("place_gift_orders", {**agreed, **changes})


def _orders() -> list[tuple[int, str]]:
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        return list(
            db.execute(select(GiftOrderModel.id, GiftOrderModel.status).order_by(GiftOrderModel.id))
            .tuples()
            .all()
        )


def _prospects() -> int:
    from app.db import SessionLocal
    from app.models import ProspectModel

    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(ProspectModel))


# --- Creating ----------------------------------------------------------------


def test_creating_saves_drafts_and_emails_no_one(auth_client, claude, stripe_stub, outbox):
    save_card(auth_client, stripe_stub)
    created = create(claude, gift(**SHIP))

    assert (created["total_cents"], created["card"]) == (6400, "Visa ending in 4242")
    assert created["review_url"] is None
    for part in (
        (
            "Send a 4-pack of cookies to Dana Buyer (dana@example.com). Ship to 123 Main St, "
            "Austin, TX 78701. Note: Thanks for the demo!"
        ),
        "Total: $64.00.",
        "Card: Visa ending in 4242. Each gift is charged when we send it, not now.",
        "you agree to our Terms of Service: http://localhost:3000/terms",
        "Reply yes to place this order",
    ):
        assert part in created["summary"]
    assert _orders() == [(created["order_ids"][0], "draft")]
    assert outbox == []
    assert stripe_stub.payments == {}


def test_several_gifts_are_one_summary_and_one_total(auth_client, claude, stripe_stub):
    save_card(auth_client, stripe_stub)
    created = create(
        claude,
        gift(**SHIP),
        gift(recipient_name="Lee Buyer", recipient_email="lee@example.com"),
    )

    assert len(created["order_ids"]) == 2
    assert created["total_cents"] == 12800
    lines = created["summary"].splitlines()
    assert lines[0] == "Send a 4-pack of cookies to each of 2 people:"
    assert lines[1].startswith("1. Dana Buyer (dana@example.com). Ship to 123 Main St")
    assert lines[2].startswith(
        "2. Lee Buyer (lee@example.com). Ask lee@example.com for the shipping address by email."
    )
    assert "Total: $128.00 ($64.00 each)." in lines


def test_the_summary_shows_the_whole_address(claude):
    created = create(
        claude, gift(**SHIP, shipping_company="Acme Corp", shipping_street2="Suite 300")
    )

    assert (
        "Ship to Acme Corp, 123 Main St, Suite 300, Austin, TX 78701." in created["summary"]
    )


def test_new_people_become_prospects_and_known_ones_are_reused(auth_client, claude, prospect_id):
    assert _prospects() == 1
    created = create(
        claude,
        gift(recipient_email=" Dana@EXAMPLE.com ", **SHIP),
        gift(recipient_name="Lee Buyer", recipient_email="lee@example.com", **SHIP),
        gift(recipient_name="Lee Buyer", recipient_email="lee@example.com"),
    )
    [dana, lee, lee_again] = ok(claude("list_gift_orders", {}))["orders"][::-1]

    assert dana["prospect_id"] == prospect_id
    assert lee["prospect_id"] == lee_again["prospect_id"] != prospect_id
    assert _prospects() == 2
    assert len(created["order_ids"]) == 3


def test_an_older_mixed_case_email_still_matches(auth_client, claude, prospect_id):
    from app.db import SessionLocal
    from app.models import ProspectModel

    with SessionLocal() as db:
        db.get(ProspectModel, prospect_id).email = "Dana@Example.com"
        db.commit()

    create(claude, gift(**SHIP))

    [order] = ok(claude("list_gift_orders", {}))["orders"]
    assert order["prospect_id"] == prospect_id
    assert _prospects() == 1


def test_one_bad_gift_saves_nothing(claude):
    text = refused(
        claude(
            "create_gift_orders",
            {
                "gifts": [
                    gift(**SHIP),
                    gift(recipient_email="nope", **SHIP),
                    gift(shipping_street="1 Main St"),
                ]
            },
        )
    )
    assert text == (
        'gifts[1].recipient_email: "nope" is not a valid email address. '
        "gifts[2]: an address needs shipping_street, shipping_city, shipping_state and "
        "shipping_postal_code. Leave them all out to email the recipient for it."
    )
    assert _orders() == []
    assert _prospects() == 0


def test_no_address_means_the_recipient_is_asked(auth_client, claude, stripe_stub):
    save_card(auth_client, stripe_stub)
    created = create(claude, gift(), gift(recipient_email="lee@example.com", shipping_company="Acme"))

    assert "Dana Buyer (dana@example.com). Ask dana@example.com for the shipping address" in (
        created["summary"]
    )
    statuses = [order["status"] for order in ok(place(claude, created))["orders"]]
    assert statuses == ["no_address", "no_address"]


def test_part_of_an_address_is_refused(claude):
    text = refused(claude("create_gift_orders", {"gifts": [gift(shipping_city="Austin")]}))
    assert text == (
        "gifts[0]: an address needs shipping_street, shipping_city, shipping_state and "
        "shipping_postal_code. Leave them all out to email the recipient for it."
    )
    assert _orders() == []


# --- Placing with a saved card -----------------------------------------------


def test_a_yes_places_the_orders_and_charges_nothing(auth_client, claude, stripe_stub, outbox):
    save_card(auth_client, stripe_stub)
    created = create(claude, gift(**SHIP), gift(recipient_email="lee@example.com"))

    placed = ok(place(claude, created))

    assert placed["placed"] is True
    assert [order["status"] for order in placed["orders"]] == ["ready", "no_address"]
    assert placed["message"] == (
        "Placed. Nothing has been charged yet. Visa ending in 4242 is charged $64.00 for each "
        "gift when we send it."
    )
    assert stripe_stub.payments == {}
    assert sorted(email["to"] for email in outbox) == [["lee@example.com"], ["team@example.com"]]


def test_placing_twice_places_once(auth_client, claude, stripe_stub, outbox):
    save_card(auth_client, stripe_stub)
    created = create(claude, gift(**SHIP))
    ok(place(claude, created))
    outbox.clear()

    again = ok(place(claude, created))

    assert again["message"] == "These orders were already placed. Nothing changed."
    assert outbox == []


def test_a_total_that_changed_is_refused(auth_client, claude, stripe_stub):
    from app.stripe_payments import _PRICE_CACHE

    save_card(auth_client, stripe_stub)
    created = create(claude, gift(**SHIP))
    assert "The total is now $64.00" in refused(place(claude, created, total_cents=100))

    stripe_stub.retrieved_price["unit_amount"] = 7000
    _PRICE_CACHE.clear()
    assert "The total is now $70.00" in refused(place(claude, created))
    assert _orders() == [(created["order_ids"][0], "draft")]


def test_someone_elses_orders_are_not_found(auth_client, claude, make_client, stripe_stub):
    from conftest import create_order, create_prospect, signup

    other = make_client()
    signup(other, "other@example.com")
    theirs = create_order(other, create_prospect(other)["id"])
    save_card(auth_client, stripe_stub)

    text = refused(claude("place_gift_orders", {"order_ids": [theirs["id"]], "total_cents": 6400}))
    assert text == f"Order not found: {theirs['id']}."


def test_link_stands_in_for_missing_digits(auth_client, claude, stripe_stub):
    save_card(auth_client, stripe_stub, brand="link", last4="0000", wallet="link")
    created = create(claude, gift(**SHIP))
    assert created["card"] == "Link"
    assert ok(place(claude, created))["orders"][0]["status"] == "ready"


def test_an_api_key_connection_places_orders_too(auth_client, tool, stripe_stub):
    save_card(auth_client, stripe_stub)
    key = auth_client.post("/api-keys", json={"name": "script"}).json()["api_key"]

    def call(name: str, arguments: dict) -> dict:
        return tool(key, name, arguments)

    placed = ok(place(call, create(call, gift(**SHIP))))
    assert placed["orders"][0]["status"] == "ready"
    assert stripe_stub.charged == []


# --- Without a saved card ----------------------------------------------------


def test_without_a_card_the_seller_places_it_on_the_review_page(
    auth_client, claude, stripe_stub, outbox
):
    created = create(claude, gift(), gift(recipient_email="lee@example.com", **SHIP))
    ids = created["order_ids"]

    assert created["card"] is None
    assert created["review_url"] == f"http://localhost:3000/review/{ids[0]},{ids[1]}"
    assert "Card: none saved." in created["summary"]
    assert f"open {created['review_url']}, add a card and press Place order" in created["summary"]
    answer = ok(place(claude, created))
    assert (answer["placed"], answer["review_url"]) == (False, created["review_url"])
    assert answer["message"].startswith("Not placed: no card is saved.")
    assert [order["status"] for order in answer["orders"]] == ["draft", "draft"]
    assert outbox == []

    place_order(auth_client, stripe_stub, created["review_url"])
    assert ["dana@example.com"] in [email["to"] for email in outbox]


# --- Changing your mind ------------------------------------------------------


def test_replaces_cancels_the_old_drafts(auth_client, claude, stripe_stub):
    save_card(auth_client, stripe_stub)
    first = create(claude, gift(**SHIP))

    second = create(claude, gift(note="Great meeting you!", **SHIP), replaces=first["order_ids"])

    assert second["replaced_order_ids"] == first["order_ids"]
    assert _orders() == [(first["order_ids"][0], "canceled"), (second["order_ids"][0], "draft")]
    assert "This order was canceled" in refused(place(claude, first))
    assert ok(place(claude, second))["orders"][0]["status"] == "ready"


def test_replaces_alone_cancels_without_sending(claude):
    first = create(claude, gift(**SHIP))

    answer = ok(claude("create_gift_orders", {"replaces": first["order_ids"]}))

    assert answer["order_ids"] == []
    assert answer["summary"] == f"Canceled order {first['order_ids'][0]}. Nothing was sent."
    assert _orders() == [(first["order_ids"][0], "canceled")]


def test_a_placed_order_cannot_be_replaced(auth_client, claude, stripe_stub):
    save_card(auth_client, stripe_stub)
    first = create(claude, gift(**SHIP))
    ok(place(claude, first))

    text = refused(claude("create_gift_orders", {"gifts": [gift(**SHIP)], "replaces": first["order_ids"]}))

    assert text == f"Already placed, so it can't be replaced: order {first['order_ids'][0]}."
    assert len(_orders()) == 1


def test_a_draft_placed_meanwhile_is_not_replaced(auth_client, claude, stripe_stub, monkeypatch):
    from app import mcp_tools

    save_card(auth_client, stripe_stub)
    first = create(claude, gift(**SHIP))
    checked = mcp_tools._drafts_to_replace

    def placed_on_the_website_meanwhile(*args):
        drafts = checked(*args)
        place_order(auth_client, stripe_stub, f"http://localhost:3000/review/{first['order_ids'][0]}")
        return drafts

    monkeypatch.setattr(mcp_tools, "_drafts_to_replace", placed_on_the_website_meanwhile)
    text = refused(claude("create_gift_orders", {"gifts": [gift(**SHIP)], "replaces": first["order_ids"]}))

    assert text == f"Order {first['order_ids'][0]} was just placed, so it can't be replaced."
    assert _orders() == [(first["order_ids"][0], "ready")]


def test_nothing_to_do_is_refused(claude):
    assert refused(claude("create_gift_orders", {})) == "Provide gifts, replaces or both."


# --- Reading -----------------------------------------------------------------


def test_the_order_list_shows_what_was_charged(auth_client, claude, admin_client, stripe_stub):
    save_card(auth_client, stripe_stub)
    created = create(claude, gift(**SHIP))
    ok(place(claude, created))
    admin_client.post(f"/admin/gift-orders/{created['order_ids'][0]}/charge")

    [seen] = ok(claude("list_gift_orders", {"q": str(created["order_ids"][0])}))["orders"]
    assert (seen["payment_status"], seen["price_cents"]) == ("paid", stripe_stub.charged[0])


def test_the_order_list_shows_the_email_of_a_gift_with_an_address(claude):
    create(claude, gift(**SHIP))

    [seen] = ok(claude("list_gift_orders", {"q": "dana@example"}))["orders"]
    assert seen["recipient_email"] == "dana@example.com"
