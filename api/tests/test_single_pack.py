"""Only the 4-cookie pack exists; cookies-12 is an unknown gift id everywhere."""

from __future__ import annotations

from app.integrations.reminders import default_stage_recipes
from tests.conftest import make_order_payload


def test_twelve_pack_order_is_rejected(auth_client, prospect_id):
    resp = auth_client.post("/gift-orders", json=make_order_payload(prospect_id, "cookies-12"))

    assert resp.status_code == 400
    assert resp.json()["detail"] == "Unknown gift selection."


def test_twelve_pack_auto_order_setting_is_rejected(auth_client):
    resp = auth_client.patch("/auth/me/billing", json={"auto_order_gift_id": "cookies-12"})

    assert resp.status_code == 422
    assert "'cookies-4'" in resp.text


def test_csv_row_with_twelve_cookies_is_rejected(auth_client, stripe_stub):
    csv_text = "Name,Email,Cookies,Address\nJane Smith,jane@example.com,12,123 Main St\n"

    resp = auth_client.post(
        "/gift-orders/import",
        files={"file": ("orders.csv", csv_text, "text/csv")},
    )

    assert resp.status_code == 400
    errors = resp.json()["detail"]["errors"]
    assert errors == [{"row": 2, "message": "Cookies must be one of: 4 (got 12)."}]


def test_default_stage_recipes_all_send_the_four_pack():
    assert {recipe["gift_id"] for recipe in default_stage_recipes()} == {"cookies-4"}
