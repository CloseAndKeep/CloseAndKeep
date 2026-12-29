"""Placing an order in Claude: what the seller sees, agrees to, and what happens then."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe

import pytest
from sqlalchemy import func, select

from conftest import place_order, save_card

ASK = {"request_recipient_address": True}
SHIP = {
    "shipping_street": "123 Main St",
    "shipping_city": "Austin",
    "shipping_state": "TX",
    "shipping_postal_code": "78701",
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


def _draft(claude, prospect_id: int, **details) -> dict:
    result = claude(
        "draft_gift_order",
        {
            "prospect_id": prospect_id,
            "recipient_name": "Dana Buyer",
            "note": "Thanks for the demo!",
            **details,
        },
    )
    assert result["isError"] is False, result
    return result["structuredContent"]


def _confirm(claude, draft: dict, **changes) -> dict:
    agreed = {key: draft[key] for key in ("draft_id", "total_cents", "card_last4")}
    return claude("confirm_gift_order", {**agreed, **changes})


def _placed(result: dict) -> dict:
    assert result["isError"] is False, result
    return result["structuredContent"]


def _refused(result: dict) -> str:
    assert result["isError"] is True, result
    return result["content"][0]["text"]


def _gifts() -> int:
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(GiftOrderModel))


# --- With a saved card -----------------------------------------------------


def test_the_summary_shows_what_the_seller_agrees_to(
    auth_client, claude, prospect_id, stripe_stub
):
    save_card(auth_client, stripe_stub)
    draft = _draft(claude, prospect_id, **SHIP)

    assert (draft["total_cents"], draft["card_last4"]) == (6400, "4242")
    for part in (
        "Dana Buyer",
        "Total: $64.00.",
        "Card: Visa ending in 4242. It's charged when we send the gift, not now.",
        "you agree to our Terms of Service: http://localhost:3000/terms",
        "Reply yes to place this order",
    ):
        assert part in draft["summary"]
    assert _gifts() == 0


def test_a_yes_places_the_order_and_charges_nothing(
    auth_client, claude, prospect_id, stripe_stub, outbox
):
    save_card(auth_client, stripe_stub)
    draft = _draft(claude, prospect_id, **SHIP)

    placed = _placed(_confirm(claude, draft))

    assert placed["placed"] is True
    assert placed["order"]["status"] == "ready"
    assert "Nothing has been charged yet" in placed["message"]
    assert stripe_stub.payments == {}
    assert [email["to"] for email in outbox] == [["team@example.com"]]


def test_the_recipient_is_asked_for_the_address_once_it_is_placed(
    auth_client, claude, prospect_id, stripe_stub, outbox
):
    save_card(auth_client, stripe_stub)
    draft = _draft(claude, prospect_id, **ASK)
    assert outbox == []

    placed = _placed(_confirm(claude, draft))

    assert placed["order"]["status"] == "no_address"
    assert sorted(email["to"] for email in outbox) == [["dana@example.com"], ["team@example.com"]]


def test_asking_for_the_address_wins_over_an_address(
    auth_client, claude, prospect_id, stripe_stub
):
    save_card(auth_client, stripe_stub)
    draft = _draft(claude, prospect_id, **SHIP, **ASK)
    assert _placed(_confirm(claude, draft))["order"]["status"] == "no_address"


@pytest.mark.parametrize("changes", [{"total_cents": 100}, {"card_last4": "1111"}, {"card_last4": None}])
def test_a_total_or_card_that_does_not_match_the_draft_is_refused(
    auth_client, claude, prospect_id, stripe_stub, changes
):
    save_card(auth_client, stripe_stub)
    draft = _draft(claude, prospect_id, **SHIP)

    assert "doesn't match the draft" in _refused(_confirm(claude, draft, **changes))
    assert _gifts() == 0
    # The seller's yes still counts for what they saw.
    assert _placed(_confirm(claude, draft))["placed"] is True


def test_a_changed_card_needs_a_new_yes(auth_client, claude, prospect_id, stripe_stub):
    save_card(auth_client, stripe_stub)
    draft = _draft(claude, prospect_id, **SHIP)
    save_card(auth_client, stripe_stub)  # Another card with the same last 4 digits.

    assert "saved card changed" in _refused(_confirm(claude, draft))
    assert _gifts() == 0


def test_a_changed_price_needs_a_new_yes(auth_client, claude, prospect_id, stripe_stub):
    from app.stripe_payments import _PRICE_CACHE

    save_card(auth_client, stripe_stub)
    draft = _draft(claude, prospect_id, **SHIP)
    stripe_stub.retrieved_price["unit_amount"] = 7000
    _PRICE_CACHE.clear()

    assert "price changed" in _refused(_confirm(claude, draft))
    assert _gifts() == 0


def test_one_yes_places_one_order(auth_client, claude, prospect_id, stripe_stub):
    save_card(auth_client, stripe_stub)
    draft = _draft(claude, prospect_id, **SHIP)
    _placed(_confirm(claude, draft))
    assert "already used" in _refused(_confirm(claude, draft))
    assert _gifts() == 1


def test_link_stands_in_for_missing_digits(auth_client, claude, prospect_id, stripe_stub):
    save_card(auth_client, stripe_stub, brand="link", last4="0000", wallet="link")
    draft = _draft(claude, prospect_id, **SHIP)
    assert draft["card_last4"] == "Link"
    assert "Card: Link. " in draft["summary"]
    assert _placed(_confirm(claude, draft))["placed"] is True


# --- Without a saved card --------------------------------------------------


def test_without_a_card_nothing_is_placed_until_the_seller_clicks(
    auth_client, claude, prospect_id, stripe_stub, outbox
):
    draft = _draft(claude, prospect_id, **ASK)
    assert draft["card_last4"] is None
    assert "Card: none saved." in draft["summary"]

    saved = _placed(_confirm(claude, draft))

    assert saved["placed"] is False
    assert "one link for all of them" in saved["message"]
    assert "Not placed yet" in saved["message"]
    assert saved["order"]["status"] == "draft"
    assert outbox == []

    # The link outlives the draft.
    outbox.clear()
    place_order(auth_client, stripe_stub, saved["review_url"])
    assert ["dana@example.com"] in [email["to"] for email in outbox]


def test_an_api_key_connection_places_orders_too(auth_client, tool, prospect_id, stripe_stub):
    save_card(auth_client, stripe_stub)
    key = auth_client.post("/api-keys", json={"name": "script"}).json()["api_key"]

    def call(name: str, arguments: dict) -> dict:
        return tool(key, name, arguments)

    result = _placed(_confirm(call, _draft(call, prospect_id, **SHIP)))
    assert result["placed"] is True
    assert result["order"]["status"] == "ready"
    assert stripe_stub.charged == []


def test_the_order_list_shows_what_was_charged(
    auth_client, claude, admin_client, prospect_id, stripe_stub
):
    save_card(auth_client, stripe_stub)
    placed = _placed(_confirm(claude, _draft(claude, prospect_id, **SHIP)))
    admin_client.post(f"/admin/gift-orders/{placed['order']['id']}/charge")

    [seen] = _placed(claude("list_gift_orders", {}))["orders"]
    assert (seen["payment_status"], seen["price_cents"]) == ("paid", stripe_stub.charged[0])
