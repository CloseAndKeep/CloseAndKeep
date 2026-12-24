"""MCP tools apply the website's email and length rules before saving anything."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select


@pytest.fixture
def call(auth_client, make_client):
    """Call an MCP tool through POST /mcp with an API key; return the result."""
    created = auth_client.post("/api-keys", json={"name": "MCP key"})
    assert created.status_code == 201, created.text
    headers = {"Authorization": f"Bearer {created.json()['api_key']}"}
    mcp_client = make_client()

    def _call(name: str, arguments: dict) -> dict:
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
        return res.json()["result"]

    return _call


def _count(model_name: str) -> int:
    from app import models
    from app.db import SessionLocal

    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(getattr(models, model_name)))


def _set_saved_email(prospect_id: int, email: str) -> None:
    """Simulate older bad data that predates validation."""
    from app.db import SessionLocal
    from app.models import ProspectModel

    with SessionLocal() as db:
        db.get(ProspectModel, prospect_id).email = email
        db.commit()


def _error(result: dict) -> str:
    assert result["isError"] is True, result
    text = result["content"][0]["text"]
    lowered = text.lower()
    for leak in ("pydantic", "validation error", "createrequest", "input_value", "type=", "tool error"):
        assert leak not in lowered, text
    assert "\n" not in text
    return text


def _email_draft(prospect_id: int, **overrides) -> dict:
    return {
        "prospect_id": prospect_id,
        "gift_id": "cookies-4",
        "recipient_name": "Dana Buyer",
        "note": "Thanks for the demo!",
        "request_recipient_address": True,
        **overrides,
    }


def _ship_draft(prospect_id: int, **overrides) -> dict:
    return {
        "prospect_id": prospect_id,
        "gift_id": "cookies-4",
        "recipient_name": "Dana Buyer",
        "note": "Thanks for the demo!",
        "shipping_street": "123 Main St",
        "shipping_city": "Springfield",
        "shipping_state": "IL",
        "shipping_postal_code": "62704",
        **overrides,
    }


@pytest.mark.parametrize("email", ["not-an-email", "dana@acme", "dana@", "a b@acme.com"])
def test_create_prospect_rejects_invalid_email(call, email):
    text = _error(call("create_prospect", {"name": "Dana", "email": email}))
    assert text == f'email: "{email}" is not a valid email address.'
    assert _count("ProspectModel") == 0


def test_create_prospect_rejects_over_long_name(call):
    text = _error(call("create_prospect", {"name": "x" * 256, "email": "dana@acme.com"}))
    assert text == "name: must be at most 255 characters."
    assert _count("ProspectModel") == 0


def test_create_prospect_valid_email_is_normalized_and_reused(call):
    first = call("create_prospect", {"name": " Dana ", "email": " Dana@ACME.com "})
    assert first["isError"] is False, first
    body = first["structuredContent"]
    assert body == {
        "id": body["id"],
        "name": "Dana",
        "email": "dana@acme.com",
        "deal_status": "open",
        "reused": False,
    }
    again = call("create_prospect", {"name": "Dana", "email": "dana@acme.com"})
    assert again["structuredContent"] == {**body, "reused": True}
    assert _count("ProspectModel") == 1


def test_create_prospect_saves_only_the_address_from_a_display_name_email(call):
    # The website's email type accepts "Name <address>" and keeps the address.
    result = call("create_prospect", {"name": "Dana", "email": "Dana B <Dana@acme.com>"})
    assert result["structuredContent"]["email"] == "dana@acme.com"


@pytest.mark.parametrize("build", [_email_draft, _ship_draft])
def test_draft_rejects_invalid_recipient_email(call, prospect_id, build):
    text = _error(call("draft_gift_order", build(prospect_id, recipient_email="nope")))
    assert text == 'recipient_email: "nope" is not a valid email address.'
    assert _count("McpOrderDraftModel") == 0


@pytest.mark.parametrize(
    ("field", "limit"),
    [
        ("recipient_name", 255),
        ("shipping_company", 255),
        ("shipping_street", 255),
        ("shipping_street2", 255),
        ("shipping_city", 100),
        ("shipping_state", 64),
        ("shipping_postal_code", 20),
    ],
)
def test_draft_rejects_over_long_field(call, prospect_id, field, limit):
    text = _error(call("draft_gift_order", _ship_draft(prospect_id, **{field: "x" * (limit + 1)})))
    assert text == f"{field}: must be at most {limit} characters."
    assert _count("McpOrderDraftModel") == 0

    at_limit = call("draft_gift_order", _ship_draft(prospect_id, **{field: "x" * limit}))
    assert at_limit["isError"] is False, at_limit


def test_draft_names_every_bad_field(call, prospect_id):
    args = _ship_draft(prospect_id, recipient_email="nope", shipping_postal_code="9" * 21)
    text = _error(call("draft_gift_order", args))
    assert "shipping_postal_code: must be at most 20 characters." in text
    assert 'recipient_email: "nope" is not a valid email address.' in text


def test_draft_rejects_invalid_saved_prospect_email(call, prospect_id):
    _set_saved_email(prospect_id, "not-an-email")
    text = _error(call("draft_gift_order", _email_draft(prospect_id)))
    assert text == (
        'recipient_email (the prospect\'s saved email): "not-an-email" '
        "is not a valid email address."
    )
    assert _count("McpOrderDraftModel") == 0

    # A valid recipient_email is a way past the bad saved one.
    ok = call("draft_gift_order", _email_draft(prospect_id, recipient_email="dana@acme.com"))
    assert ok["isError"] is False, ok


@pytest.mark.parametrize(
    ("build", "overrides", "summary_line"),
    [
        (_email_draft, {}, "Ask dana@example.com for the shipping address by email."),
        (
            _email_draft,
            {"recipient_email": " Dana@ACME.com "},
            "Ask dana@acme.com for the shipping address by email.",
        ),
        (_ship_draft, {}, "Ship to 123 Main St, Springfield, IL 62704."),
    ],
)
def test_valid_draft_then_confirm(call, prospect_id, stripe_stub, build, overrides, summary_line):
    draft = call("draft_gift_order", build(prospect_id, **overrides))
    assert draft["isError"] is False, draft
    body = draft["structuredContent"]
    assert set(body) == {"draft_id", "summary", "expires_in_seconds"}
    assert summary_line in body["summary"].splitlines()

    confirm = call("confirm_gift_order", {"draft_id": body["draft_id"]})
    assert confirm["isError"] is False, confirm
    # Only a known address gets a checkout; an address request waits for the recipient.
    assert bool(confirm["structuredContent"]["checkout_url"]) == (build is _ship_draft)
    assert confirm["structuredContent"]["order"]["prospect_id"] == prospect_id
    assert _count("GiftOrderModel") == 1


def test_website_and_mcp_agree_on_invalid_prospect_email(auth_client, call):
    payload = {"name": "Dana", "email": "not-an-email", "deal_status": "open"}
    assert auth_client.post("/prospects", json=payload).status_code == 422
    _error(call("create_prospect", payload))
