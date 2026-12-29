"""Tool titles, hints and descriptions that AI apps and their directories rely on."""

from __future__ import annotations

import pytest
from sqlalchemy import event

from conftest import create_order

READ = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

EXPECTED_HINTS = {
    "list_gifts": READ,
    "list_prospects": READ,
    "list_gift_orders": READ,
    "create_prospect": {**READ, "readOnlyHint": False},
    "draft_gift_order": {**READ, "readOnlyHint": False, "idempotentHint": False},
    "get_gift_order": READ,
    "confirm_gift_order": {
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
        "openWorldHint": True,
    },
}


@pytest.fixture
def rpc(auth_client, make_client):
    created = auth_client.post("/api-keys", json={"name": "MCP key"})
    headers = {"Authorization": f"Bearer {created.json()['api_key']}"}
    mcp_client = make_client()

    def _rpc(method: str, params: dict | None = None) -> dict:
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
        res = mcp_client.post("/mcp", headers=headers, json=body)
        assert res.status_code == 200, res.text
        return res.json()["result"]

    return _rpc


def test_every_tool_has_a_title_and_accurate_hints(rpc):
    tools = {tool["name"]: tool for tool in rpc("tools/list")["tools"]}
    hints = {
        name: {k: v for k, v in tool["annotations"].items() if k != "title"}
        for name, tool in tools.items()
    }
    assert hints == EXPECTED_HINTS
    for name, tool in tools.items():
        assert tool["title"] and tool["annotations"]["title"] == tool["title"], name
        assert len(name) <= 64


def test_listed_tools_match_the_tools_that_run():
    from app.mcp_tools import TOOL_DEFINITIONS, TOOL_HANDLERS

    assert [tool["name"] for tool in TOOL_DEFINITIONS] == list(TOOL_HANDLERS)


def test_descriptions_do_not_tell_the_model_how_to_behave(rpc):
    for tool in rpc("tools/list")["tools"]:
        text = tool["description"].lower()
        for phrase in ("always", "never", "you must", "wait for", "restate", "do not call", "only call"):
            assert phrase not in text, f"{tool['name']}: {phrase!r}"


def test_instructions_ask_for_a_yes_between_draft_and_confirm(rpc):
    text = rpc("initialize")["instructions"]
    assert text.index("draft_gift_order") < text.index("explicit yes") < text.index("confirm_gift_order")


def test_instructions_ask_for_one_review_link_for_several_gifts(rpc):
    assert "one link with all their order numbers, like /review/12,13,14" in rpc("initialize")["instructions"]


@pytest.mark.parametrize("name", [n for n, h in EXPECTED_HINTS.items() if h["readOnlyHint"]])
def test_read_only_tools_do_not_write(auth_client, rpc, prospect_id, stripe_stub, name):
    from app.db import engine

    order = create_order(auth_client, prospect_id)
    arguments = {"order_id": order["id"]} if name == "get_gift_order" else {}

    writes: list[str] = []

    def record(conn, cursor, statement, *_):
        # Authenticating the request updates the key's own last-used time.
        if not statement.lstrip().upper().startswith("SELECT") and "api_keys" not in statement:
            writes.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        assert rpc("tools/call", {"name": name, "arguments": arguments})["isError"] is False
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert writes == []
