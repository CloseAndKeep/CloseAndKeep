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


def _draft(prospect_id, **overrides):
    return {
        "prospect_id": prospect_id,
        "recipient_name": "Dana Buyer",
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
        ("get_gift_order", {}, "Missing required field: order_id."),
        ("get_gift_order", None, "Missing required field: order_id."),
        ("get_gift_order", {"order_id": None}, "Missing required field: order_id."),
        (
            "draft_gift_order",
            {"recipient_name": "Dana", "note": "Hi"},
            "Missing required field: prospect_id.",
        ),
        ("create_prospect", {}, "Missing required fields: name, email."),
        ("list_gifts", {"color": "red"}, "Unknown field: color."),
        ("list_prospects", {"color": "red", "size": 1}, "Unknown fields: color, size."),
        ("list_prospects", {"q": 12}, "q must be a string."),
        (
            "confirm_gift_order",
            {"draft_id": ["drf_1"], "total_cents": 1},
            "draft_id must be a string.",
        ),
        (
            "create_prospect",
            {"name": "Dana", "email": "dana@example.com", "deal_status": "maybe"},
            "deal_status must be one of: open, won, lost.",
        ),
        (
            "create_prospect",
            {"name": "Dana", "email": "dana@example.com", "deal_status": ["open"]},
            "deal_status must be one of: open, won, lost.",
        ),
        (
            "draft_gift_order",
            {"prospect_id": "abc", "note": 5, "zip": "62704"},
            "Missing required field: recipient_name. Unknown field: zip. "
            "prospect_id must be a whole number. note must be a string.",
        ),
    ],
)
def test_bad_arguments_are_named(error, tool, arguments, expected):
    assert error(tool, arguments) == expected


@pytest.mark.parametrize("value", ["abc", "", "1.5", 1.5, True, False, [1], {"id": 1}])
def test_integer_rejects_other_values(error, value):
    assert error("get_gift_order", {"order_id": value}) == "order_id must be a whole number."


@pytest.mark.parametrize("value", ["false", "true", "", 0, 1])
def test_boolean_must_be_a_real_boolean(error, prospect_id, value):
    text = error("draft_gift_order", _draft(prospect_id, request_recipient_address=value))
    assert text == "request_recipient_address must be true or false."
    assert _count("McpOrderDraftModel") == 0


@pytest.mark.parametrize("arguments", [[], ["order_id"], "order_id", "", 0, False])
def test_arguments_must_be_an_object(error, arguments):
    assert error("list_gifts", arguments) == "arguments must be an object."


def test_unknown_tool_message_is_unchanged(error):
    assert error("send_cake", {"flavor": "lemon"}) == "Unknown tool: send_cake"


def test_handler_http_errors_are_unchanged(error, prospect_id):
    assert error("get_gift_order", {"order_id": 999999}) == "Order not found."
    assert error("draft_gift_order", _draft(999999)) == "Prospect not found."


# --- Unexpected failures -----------------------------------------------------


def test_unexpected_error_is_logged_but_not_returned(mcp, monkeypatch, caplog):
    from app import mcp_tools

    def _boom(*_args):
        raise RuntimeError(SECRET)

    monkeypatch.setitem(mcp_tools.TOOL_HANDLERS, "list_gifts", _boom)
    with caplog.at_level(logging.ERROR, logger="app.mcp_routes"):
        body = mcp(_message("list_gifts", {}))

    assert body["result"]["isError"] is True
    assert SECRET not in str(body)
    assert "RuntimeError" not in str(body)
    text = body["result"]["content"][0]["text"]
    assert "Before retrying" in text
    assert "contact CloseAndKeep support" in text

    assert "MCP tool list_gifts failed" in caplog.text
    assert "Traceback" in caplog.text
    assert SECRET in caplog.text


def test_failed_db_write_does_not_break_the_rest_of_the_batch(mcp, monkeypatch, prospect_id):
    from app import mcp_tools
    from app.models import ProspectModel

    def _bad_insert(auth, _args, db):
        db.add(ProspectModel(owner_user_id=auth.user.id, name=None, email="x@example.com"))
        db.commit()

    monkeypatch.setitem(mcp_tools.TOOL_HANDLERS, "list_gifts", _bad_insert)
    failed, listed, created = mcp(
        [
            _message("list_gifts", {}, 1),
            _message("list_prospects", {}, 2),
            _message("create_prospect", {"name": "Lee", "email": "lee@example.com"}, 3),
        ]
    )

    assert failed["result"]["isError"] is True
    assert "INSERT" not in str(failed)
    assert listed["result"]["isError"] is False, listed
    assert [p["id"] for p in listed["result"]["structuredContent"]["prospects"]] == [prospect_id]
    assert created["result"]["isError"] is False, created
    assert _count("ProspectModel") == 2


# --- Valid calls keep working ------------------------------------------------


def test_valid_calls_to_all_tools(ok):
    from app.mcp_tools import TOOL_DEFINITIONS

    called = set()

    def call(name, arguments):
        called.add(name)
        return ok(name, arguments)

    assert call("list_gifts", {})["gifts"]
    prospect = call(
        "create_prospect",
        {"name": "Dana Buyer", "email": "dana@example.com", "deal_status": "won"},
    )
    assert prospect["deal_status"] == "won"
    assert call("list_prospects", {"q": "dana"})["prospects"][0]["id"] == prospect["id"]
    draft = call("draft_gift_order", _draft(prospect["id"], request_recipient_address=False))
    confirmed = call("confirm_gift_order", {"draft_id": draft["draft_id"], "total_cents": draft["total_cents"]})
    order_id = confirmed["order"]["id"]
    assert call("get_gift_order", {"order_id": order_id})["id"] == order_id
    assert call("list_gift_orders", {"q": "dana", "limit": 5})["orders"][0]["id"] == order_id

    assert called == {tool["name"] for tool in TOOL_DEFINITIONS}


def test_arguments_can_be_left_out(mcp, ok):
    assert ok("list_gifts", None)["gifts"]
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_gifts"}}
    assert mcp(body)["result"]["isError"] is False


def test_whole_number_strings_and_floats_are_accepted(ok, prospect_id):
    assert ok("draft_gift_order", _draft(str(prospect_id)))["draft_id"]
    assert ok("draft_gift_order", _draft(float(prospect_id)))["draft_id"]
    assert ok("list_gift_orders", {"limit": "5"}) == {"orders": []}


def test_null_optional_fields_count_as_not_provided(ok, prospect_id):
    created = ok(
        "create_prospect", {"name": "Lee", "email": "lee@example.com", "deal_status": None}
    )
    assert created["deal_status"] == "open"
    assert ok("list_gift_orders", {"q": None, "limit": None}) == {"orders": []}
    draft = ok(
        "draft_gift_order",
        _draft(prospect_id, request_recipient_address=None, shipping_company=None),
    )
    assert "Ship to 123 Main St" in draft["summary"]


@pytest.mark.parametrize(("limit", "expected"), [(-5, 1), (0, 2), (500, 2)])
def test_out_of_range_limit_is_still_clamped(ok, prospect_id, limit, expected):
    for _ in range(2):
        draft = ok("draft_gift_order", _draft(prospect_id))
        ok("confirm_gift_order", {"draft_id": draft["draft_id"], "total_cents": draft["total_cents"]})
    assert len(ok("list_gift_orders", {"limit": limit})["orders"]) == expected


def test_draft_ignores_a_gift_id(mcp, ok):
    from app.mcp_tools import TOOL_DEFINITIONS

    prospect = ok("create_prospect", {"name": "Pat Buyer", "email": "pat@example.com"})
    draft_tool = next(tool for tool in TOOL_DEFINITIONS if tool["name"] == "draft_gift_order")
    assert "gift_id" not in draft_tool["inputSchema"]["properties"]

    draft = ok("draft_gift_order", _draft(prospect["id"]) | {"gift_id": "cookies-12"})
    assert "4-pack" in draft["summary"]

    agreed = {"draft_id": draft["draft_id"], "total_cents": draft["total_cents"]}
    confirmed = ok("confirm_gift_order", agreed)
    assert confirmed["order"]["gift_id"] == "cookies-4"
