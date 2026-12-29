"""There is one cookie pack: no request carries a pack, and a pack sent anyway is ignored."""

from __future__ import annotations

from tests.conftest import make_order_payload
from tests.test_stage_recipes import _seed_connection


def test_order_ignores_a_gift_id(auth_client, prospect_id, stripe_stub):
    payload = make_order_payload(prospect_id) | {"gift_id": "cookies-12"}

    resp = auth_client.post("/gift-orders", json=payload)

    assert resp.status_code == 201, resp.text
    assert resp.json()["gift_id"] == "cookies-4"


def test_auto_order_setting_has_no_pack(auth_client):
    _seed_connection(auth_client.get("/auth/me").json()["user_id"])

    resp = auth_client.patch(
        "/auth/me/billing",
        json={"auto_order_enabled": True, "auto_order_gift_id": "cookies-12"},
    )

    assert resp.status_code == 200, resp.text
    me = auth_client.get("/auth/me").json()
    assert me["auto_order_enabled"] is True
    assert "auto_order_gift_id" not in me


def test_stage_recipes_have_no_pack(auth_client):
    connection_id = _seed_connection(auth_client.get("/auth/me").json()["user_id"])

    resp = auth_client.patch(
        f"/integrations/{connection_id}",
        json={"stage_recipes": [{"stage_name": "Closed Won", "gift_id": "cookies-12"}]},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["stage_recipes"] == [{"stage_name": "Closed Won", "note": None}]
