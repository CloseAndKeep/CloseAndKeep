"""MCP list_prospects / list_gift_orders search every row the seller owns."""

from __future__ import annotations

import pytest
from conftest import signup
from sqlalchemy import insert, select

from app.db import SessionLocal
from app.models import GiftOrderModel, ProspectModel, UserModel

SELLER = "seller@example.com"  # the auth_client user


@pytest.fixture
def call_tool(auth_client, make_client):
    """Call an MCP tool as the seller, using an API key as the bearer."""
    created = auth_client.post("/api-keys", json={"name": "MCP key"})
    assert created.status_code == 201, created.text
    headers = {"Authorization": f"Bearer {created.json()['api_key']}"}
    mcp_client = make_client()

    def _call(name: str, **arguments) -> dict:
        res = mcp_client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )
        assert res.status_code == 200, res.text
        result = res.json()["result"]
        assert result["isError"] is False, result
        return result["structuredContent"]

    return _call


def _add_prospects(people: list[tuple[str, str]], owner: str = SELLER) -> list[int]:
    """Insert (name, email) prospects oldest first; return their ids in that order."""
    with SessionLocal() as db:
        owner_id = db.scalar(select(UserModel.id).where(UserModel.email == owner))
        db.execute(
            insert(ProspectModel),
            [{"owner_user_id": owner_id, "name": n, "email": e} for n, e in people],
        )
        db.commit()
        ids = db.scalars(
            select(ProspectModel.id)
            .where(ProspectModel.owner_user_id == owner_id)
            .order_by(ProspectModel.id)
        ).all()
        return list(ids)[-len(people) :]


def _add_orders(recipients: list[tuple[str, str | None]], owner: str = SELLER) -> list[int]:
    """Insert orders for (recipient_name, recipient_email) oldest first; return their ids."""
    prospect_id = _add_prospects([("Order Holder", "holder@example.com")], owner)[0]
    with SessionLocal() as db:
        owner_id = db.scalar(select(UserModel.id).where(UserModel.email == owner))
        db.execute(
            insert(GiftOrderModel),
            [
                {
                    "owner_user_id": owner_id,
                    "prospect_id": prospect_id,
                    "gift_id": "cookies-4",
                    "recipient_name": n,
                    "recipient_email": e,
                    "note": "Thanks!",
                }
                for n, e in recipients
            ],
        )
        db.commit()
        ids = db.scalars(
            select(GiftOrderModel.id)
            .where(GiftOrderModel.prospect_id == prospect_id)
            .order_by(GiftOrderModel.id)
        ).all()
        return list(ids)


# Both tools search a name and an email, so most cases run against each of them.
TOOLS = [
    pytest.param("list_prospects", "prospects", _add_prospects, id="prospects"),
    pytest.param("list_gift_orders", "orders", _add_orders, id="orders"),
]
both_tools = pytest.mark.parametrize("tool, key, add_rows", TOOLS)


def _ids(result: dict, key: str) -> list[int]:
    return [row["id"] for row in result[key]]


def _filler(count: int) -> list[tuple[str, str]]:
    return [(f"Filler {i}", f"filler{i}@example.com") for i in range(count)]


@both_tools
@pytest.mark.parametrize("q", ["oldest@acme.example", "Olive Oldest"], ids=["email", "name"])
def test_search_finds_oldest_of_105(call_tool, tool, key, add_rows, q):
    ids = add_rows([("Olive Oldest", "oldest@acme.example"), *_filler(104)])
    assert _ids(call_tool(tool, q=q), key) == [ids[0]]


@both_tools
@pytest.mark.parametrize("q", ["dANA bUY", "DANA@ACME", "  dana@acme.example  "])
def test_search_ignores_case_and_outer_spaces(call_tool, tool, key, add_rows, q):
    ids = add_rows([("Dana Buyer", "Dana@Acme.example"), ("Sam Seller", "sam@example.com")])
    assert _ids(call_tool(tool, q=q), key) == [ids[0]]


@both_tools
def test_search_never_returns_another_users_rows(
    call_tool, make_client, tool, key, add_rows
):
    signup(make_client(), "other@example.com")
    add_rows([("Dana Buyer", "dana@acme.example")], owner="other@example.com")
    ids = add_rows([("Dana Mine", "mine@example.com")])

    # Both sides of the name/email OR must stay inside the owner filter.
    assert _ids(call_tool(tool, q="dana"), key) == ids
    assert _ids(call_tool(tool, q="dana@acme.example"), key) == []
    assert ids[0] in _ids(call_tool(tool), key)
    assert "Dana Buyer" not in str(call_tool(tool))


@both_tools
@pytest.mark.parametrize(
    "q, expected",
    [("100%", [0]), ("a_b", [1]), ("%", [0]), ("_", [1]), ("a/b", [2]), ("a\\b", [3])],
)
def test_search_treats_wildcards_as_literal(call_tool, tool, key, add_rows, q, expected):
    ids = add_rows(
        [
            ("100% Fun", "fun@example.com"),
            ("Under Score", "a_b@example.com"),
            ("Slash a/b", "slash@example.com"),
            ("Back a\\b", "back@example.com"),
            ("1000 Fans", "axb@example.com"),
        ]
    )
    assert _ids(call_tool(tool, q=q), key) == [ids[i] for i in expected]


@pytest.mark.parametrize("args", [{}, {"q": "filler"}, {"q": "   "}])
def test_prospects_capped_at_newest_100(call_tool, args):
    ids = _add_prospects(_filler(105))
    assert _ids(call_tool("list_prospects", **args), "prospects") == ids[::-1][:100]


@pytest.mark.parametrize("search", [{}, {"q": "filler"}], ids=["no-q", "q"])
@pytest.mark.parametrize(
    "limit, expected", [(None, 20), (1, 1), (35, 35), (50, 50), (500, 50), (-3, 1)]
)
def test_orders_respect_limit_newest_first(call_tool, search, limit, expected):
    ids = _add_orders(_filler(60))
    args = search if limit is None else {**search, "limit": limit}
    assert _ids(call_tool("list_gift_orders", **args), "orders") == ids[::-1][:expected]


def test_orders_with_null_recipient_email(call_tool):
    ids = _add_orders([("Nora Null", None), ("Dana Buyer", "dana@example.com")])

    found = call_tool("list_gift_orders", q="nora")["orders"]
    assert found == [
        {
            "id": ids[0],
            "prospect_id": found[0]["prospect_id"],
            "gift_id": "cookies-4",
            "recipient_name": "Nora Null",
            "note": "Thanks!",
            "status": "draft",
            "payment_status": "pending",
            "price_cents": None,
            "recipient_email": None,
            "review_url": f"http://localhost:3000/review/{ids[0]}",
        }
    ]
    assert _ids(call_tool("list_gift_orders", q="dana@"), "orders") == [ids[1]]
    assert _ids(call_tool("list_gift_orders", q="none"), "orders") == []
    assert _ids(call_tool("list_gift_orders"), "orders") == ids[::-1]


def test_prospect_result_shape(call_tool):
    ids = _add_prospects([("Dana Buyer", "dana@example.com")])
    assert call_tool("list_prospects", q="dana") == {
        "prospects": [
            {
                "id": ids[0],
                "name": "Dana Buyer",
                "email": "dana@example.com",
                "deal_status": "open",
            }
        ]
    }
