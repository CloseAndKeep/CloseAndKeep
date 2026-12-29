"""MCP tool errors: bad arguments are explained and unexpected failures stay private."""

from __future__ import annotations

import logging

import pytest

SECRET = "secret-do-not-leak SELECT * FROM users"


@pytest.fixture
def mcp(auth_client, make_client, stripe_stub):
    """Post JSON-RPC to /mcp as the signed-up seller, using an API key."""
    created = auth_client.post("/api-keys", json={"name": "MCP key"})
    assert created.status_code == 201, created.text
    mcp_client = make_client()
    headers = {"Authorization": f"Bearer {created.json()['api_key']}"}

    def _post(body):
        res = mcp_client.post("/mcp", headers=headers, json=body)
        assert res.status_code == 200, res.text
        return res.json()

    return _post


def _message(name, arguments, req_id=1):
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }


@pytest.fixture
def ok(mcp):
    """Call a tool, expect success, and return its structured result."""

    def _call(name, arguments):
        result = mcp(_message(name, arguments))["result"]
        assert result["isError"] is False, result
        return result["structuredContent"]

    return _call


@pytest.fixture
def error(mcp):
    """Call a tool, expect an error, and return its text."""

    def _call(name, arguments):
        result = mcp(_message(name, arguments))["result"]
        assert result["isError"] is True, result
        return result["content"][0]["text"]

    return _call


def _gift(**overrides):
    return {
        "recipient_name": "Dana Buyer",
        "recipient_email": "dana@example.com",
        "note": "Thanks for the demo!",
        "shipping_street": "123 Main St",
        "shipping_city": "Springfield",
        "shipping_state": "IL",
        "shipping_postal_code": "62704",
        **overrides,
    }


def _count(model_name):
    from sqlalchemy import func, select

    from app import models
    from app.db import SessionLocal

    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(getattr(models, model_name)))


# --- Bad arguments -----------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "arguments", "expected"),
    [
        ("place_gift_orders", {}, "Missing required fields: order_ids, total_cents."),
        ("place_gift_orders", None, "Missing required fields: order_ids, total_cents."),
        (
            "place_gift_orders",
            {"order_ids": None, "total_cents": 1},
            "Missing required field: order_ids.",
        ),
        ("list_gift_orders", {"color": "red", "size": 1}, "Unknown fields: color, size."),
        ("list_gift_orders", {"q": 12}, "q must be a string."),
        ("place_gift_orders", {"order_ids": 5, "total_cents": 1}, "order_ids must be a list."),
        ("place_gift_orders", {"order_ids": [], "total_cents": 1}, "order_ids must have at least 1 item."),
        (
            "place_gift_orders",
            {"order_ids": [1, "two"], "total_cents": 1},
            "order_ids[1] must be a whole number.",
        ),
        ("create_gift_orders", {"gifts": [{}] * 51}, "gifts can have at most 50 items."),
        (
            "place_gift_orders",
            {"order_ids": ["99999999999999999999"], "total_cents": 1e300},
            "order_ids[0] is too large. total_cents is too large.",
        ),
        ("create_gift_orders", {"gifts": ["Dana"]}, "gifts[0] must be an object."),
        (
            "create_gift_orders",
            {"gifts": [{"recipient_name": "Dana", "note": 5, "zip": "62704"}]},
            (
                "Missing required field: gifts[0].recipient_email. Unknown field: gifts[0].zip. "
                "gifts[0].note must be a string."
            ),
        ),
    ],
)
def test_bad_arguments_are_named(error, tool, arguments, expected):
    assert error(tool, arguments) == expected


@pytest.mark.parametrize("value", ["abc", "", "1.5", 1.5, True, False, [1], {"id": 1}])
def test_integer_rejects_other_values(error, value):
    assert error("list_gift_orders", {"limit": value}) == "limit must be a whole number."


@pytest.mark.parametrize("value", ["false", "true", "", 0, 1])
def test_boolean_must_be_a_real_boolean(error, value):
    text = error("create_gift_orders", {"gifts": [_gift(request_recipient_address=value)]})
    assert text == "gifts[0].request_recipient_address must be true or false."
    assert _count("GiftOrderModel") == 0


@pytest.mark.parametrize("arguments", [[], ["order_id"], "order_id", "", 0, False])
def test_arguments_must_be_an_object(error, arguments):
    assert error("list_gift_orders", arguments) == "arguments must be an object."


def test_unknown_tool_message_is_unchanged(error):
    assert error("send_cake", {"flavor": "lemon"}) == "Unknown tool: send_cake"


def test_handler_http_errors_are_unchanged(error):
    assert error("place_gift_orders", {"order_ids": [999999], "total_cents": 1}) == (
        "Order not found: 999999."
    )
    assert error("create_gift_orders", {"replaces": [999999]}) == "Order not found: 999999."


# --- Unexpected failures -----------------------------------------------------


def test_unexpected_error_is_logged_but_not_returned(mcp, monkeypatch, caplog):
    from app import mcp_tools

    def _boom(*_args):
        raise RuntimeError(SECRET)

    monkeypatch.setitem(mcp_tools.TOOL_HANDLERS, "list_gift_orders", _boom)
    with caplog.at_level(logging.ERROR, logger="app.mcp_routes"):
        body = mcp(_message("list_gift_orders", {}))

    assert body["result"]["isError"] is True
    assert SECRET not in str(body)
    assert "RuntimeError" not in str(body)
    text = body["result"]["content"][0]["text"]
    assert "Before retrying" in text
    assert "contact CloseAndKeep support" in text

    assert "MCP tool list_gift_orders failed" in caplog.text
    assert "Traceback" in caplog.text
    assert SECRET in caplog.text


def test_failed_db_write_does_not_break_the_rest_of_the_batch(mcp, monkeypatch, prospect_id):
    from app import mcp_tools
    from app.models import ProspectModel

    def _bad_insert(auth, _args, db):
        db.add(ProspectModel(owner_user_id=auth.user.id, name=None, email="x@example.com"))
        db.commit()

    monkeypatch.setitem(mcp_tools.TOOL_HANDLERS, "place_gift_orders", _bad_insert)
    failed, listed, created = mcp(
        [
            _message("place_gift_orders", {"order_ids": [1], "total_cents": 1}, 1),
            _message("list_gift_orders", {}, 2),
            _message("create_gift_orders", {"gifts": [_gift(recipient_email="lee@example.com")]}, 3),
        ]
    )

    assert failed["result"]["isError"] is True
    assert "INSERT" not in str(failed)
    assert listed["result"]["isError"] is False, listed
    assert listed["result"]["structuredContent"] == {"orders": []}
    assert created["result"]["isError"] is False, created
    assert _count("ProspectModel") == 2


# --- Valid calls keep working ------------------------------------------------


def test_valid_calls_to_all_tools(ok, auth_client, stripe_stub):
    from conftest import save_card

    from app.mcp_tools import TOOL_DEFINITIONS

    save_card(auth_client, stripe_stub)
    called = set()

    def call(name, arguments):
        called.add(name)
        return ok(name, arguments)

    created = call("create_gift_orders", {"gifts": [_gift()]})
    placed = call(
        "place_gift_orders",
        {"order_ids": created["order_ids"], "total_cents": created["total_cents"]},
    )
    order_id = placed["orders"][0]["id"]
    assert call("list_gift_orders", {"q": "dana", "limit": 5})["orders"][0]["id"] == order_id

    assert called == {tool["name"] for tool in TOOL_DEFINITIONS}


def test_arguments_can_be_left_out(mcp, ok):
    assert ok("list_gift_orders", None) == {"orders": []}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_gift_orders"}}
    assert mcp(body)["result"]["isError"] is False


def test_whole_number_strings_and_floats_are_accepted(ok):
    created = ok("create_gift_orders", {"gifts": [_gift()]})
    [order_id] = created["order_ids"]
    assert ok("create_gift_orders", {"gifts": [_gift()], "replaces": [str(order_id)]})["order_ids"]
    assert ok("list_gift_orders", {"limit": "5"})["orders"]
    assert ok("list_gift_orders", {"limit": 5.0})["orders"]


def test_null_optional_fields_count_as_not_provided(ok):
    assert ok("list_gift_orders", {"q": None, "limit": None}) == {"orders": []}
    created = ok(
        "create_gift_orders",
        {
            "gifts": [_gift(request_recipient_address=None, shipping_company=None)],
            "promo_code": None,
            "replaces": None,
        },
    )
    assert "Ship to 123 Main St" in created["summary"]


@pytest.mark.parametrize(("limit", "expected"), [(-5, 1), (0, 2), (500, 2)])
def test_out_of_range_limit_is_still_clamped(ok, limit, expected):
    ok("create_gift_orders", {"gifts": [_gift(), _gift()]})
    assert len(ok("list_gift_orders", {"limit": limit})["orders"]) == expected
