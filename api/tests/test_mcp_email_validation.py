"""MCP tools apply the website's email and length rules before saving anything."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select


@pytest.fixture
def call(auth_client, make_client, stripe_stub):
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


def _error(result: dict) -> str:
    assert result["isError"] is True, result
    text = result["content"][0]["text"]
    lowered = text.lower()
    for leak in ("pydantic", "validation error", "createrequest", "input_value", "type=", "tool error"):
        assert leak not in lowered, text
    assert "\n" not in text
    return text


def _gift(**overrides) -> dict:
    return {
        "recipient_name": "Dana Buyer",
        "recipient_email": "dana@acme.com",
        "note": "Thanks for the demo!",
        "shipping_street": "123 Main St",
        "shipping_city": "Springfield",
        "shipping_state": "IL",
        "shipping_postal_code": "62704",
        **overrides,
    }


NO_ADDRESS = {
    "shipping_street": None,
    "shipping_city": None,
    "shipping_state": None,
    "shipping_postal_code": None,
}


def _create(call, **overrides) -> dict:
    return call("create_gift_orders", {"gifts": [_gift(**overrides)]})


@pytest.mark.parametrize("email", ["not-an-email", "dana@acme", "dana@", "a b@acme.com"])
@pytest.mark.parametrize("address", [{}, NO_ADDRESS], ids=["address", "no-address"])
def test_rejects_invalid_recipient_email(call, email, address):
    text = _error(_create(call, recipient_email=email, **address))
    assert text == f'gifts[0].recipient_email: "{email}" is not a valid email address.'
    assert _count("ProspectModel") == 0
    assert _count("GiftOrderModel") == 0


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
def test_rejects_over_long_field(call, field, limit):
    text = _error(_create(call, **{field: "x" * (limit + 1)}))
    assert text == f"gifts[0].{field}: must be at most {limit} characters."
    assert _count("GiftOrderModel") == 0

    at_limit = _create(call, **{field: "x" * limit})
    assert at_limit["isError"] is False, at_limit


def test_names_every_bad_field(call):
    text = _error(_create(call, recipient_email="nope", shipping_postal_code="9" * 21))
    assert "gifts[0].shipping_postal_code: must be at most 20 characters." in text
    assert 'gifts[0].recipient_email: "nope" is not a valid email address.' in text


def test_email_is_normalized_for_the_prospect_and_the_address_request(call):
    created = _create(call, recipient_email=" Dana B <Dana@ACME.com> ", **NO_ADDRESS)
    assert created["isError"] is False, created
    summary = created["structuredContent"]["summary"]
    assert "Ask dana@acme.com for the shipping address by email." in summary

    from app.db import SessionLocal
    from app.models import GiftOrderModel, ProspectModel

    with SessionLocal() as db:
        assert db.scalar(select(ProspectModel.email)) == "dana@acme.com"
        assert db.scalar(select(GiftOrderModel.recipient_email)) == "dana@acme.com"


def test_website_and_mcp_agree_on_invalid_email(auth_client, call):
    payload = {"name": "Dana", "email": "not-an-email", "deal_status": "open"}
    assert auth_client.post("/prospects", json=payload).status_code == 422
    _error(_create(call, recipient_email="not-an-email"))
