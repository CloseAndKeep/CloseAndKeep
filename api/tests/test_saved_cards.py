"""Saving, replacing and removing a card. None of it charges anything."""

from __future__ import annotations

import pytest
import stripe

from conftest import save_card, signup


@pytest.fixture(autouse=True)
def no_charges(monkeypatch):
    """Nothing here may take money."""

    def refuse(**_params):
        raise AssertionError("a card was charged")

    monkeypatch.setattr(stripe.PaymentIntent, "create", staticmethod(refuse))


def _label(client) -> str | None:
    return client.get("/auth/me/card").json()["label"]


def test_save_a_card(auth_client, stripe_stub):
    assert _label(auth_client) is None
    assert save_card(auth_client, stripe_stub) == "Visa ending in 4242"
    assert _label(auth_client) == "Visa ending in 4242"

    form = stripe_stub.setup_intents["seti_1"]
    assert form["customer"] == "cus_test_123"
    assert form["usage"] == "off_session"


@pytest.mark.parametrize(
    ("card", "label"),
    [
        ({"brand": "amex", "last4": "0005"}, "American Express ending in 0005"),
        ({"wallet": "apple_pay"}, "Apple Pay (Visa ending in 4242)"),
        ({"wallet": "google_pay"}, "Google Pay (Visa ending in 4242)"),
        ({"wallet": "link", "last4": "0000"}, "Link"),
        ({"wallet": "link", "last4": None}, "Link"),
        ({"wallet": "link", "last4": "4242"}, "Visa ending in 4242"),
    ],
)
def test_card_names(auth_client, stripe_stub, card, label):
    assert save_card(auth_client, stripe_stub, **card) == label


def test_replacing_a_card_deletes_the_old_one(auth_client, stripe_stub):
    save_card(auth_client, stripe_stub)
    save_card(auth_client, stripe_stub, brand="mastercard", last4="4444")

    assert _label(auth_client) == "Mastercard ending in 4444"
    assert list(stripe_stub.payment_methods) == ["pm_2"]
    assert _label(auth_client) == "Mastercard ending in 4444"


def test_removing_a_card_deletes_it(auth_client, stripe_stub):
    save_card(auth_client, stripe_stub)
    assert auth_client.delete("/auth/me/card").json()["label"] is None
    assert _label(auth_client) is None
    assert stripe_stub.payment_methods == {}


def test_a_card_stripe_could_not_delete_stays_so_the_seller_can_try_again(
    auth_client, stripe_stub
):
    save_card(auth_client, stripe_stub)
    stripe_stub.detach_error = stripe.error.APIConnectionError("down")
    assert auth_client.delete("/auth/me/card").status_code == 502
    assert _label(auth_client) == "Visa ending in 4242"

    stripe_stub.detach_error = None
    assert auth_client.delete("/auth/me/card").status_code == 200
    assert _label(auth_client) is None


def test_a_reissued_card_shows_its_new_number(auth_client, stripe_stub):
    save_card(auth_client, stripe_stub)
    stripe_stub.payment_methods["pm_1"]["card"]["last4"] = "1111"
    assert _label(auth_client) == "Visa ending in 1111"


def test_unfinished_form_is_not_a_card(auth_client, stripe_stub):
    auth_client.post("/auth/me/card/setup")
    resp = auth_client.put("/auth/me/card", json={"setup_intent_id": "seti_1"})
    assert resp.status_code == 400
    assert _label(auth_client) is None


def test_nobody_can_use_or_see_another_sellers_card(auth_client, make_client, stripe_stub):
    form = auth_client.post("/auth/me/card/setup").json()
    setup_intent_id = stripe_stub.finish_card_form(form["client_secret"])

    other = signup(make_client(), "other@example.com")
    resp = other.put("/auth/me/card", json={"setup_intent_id": setup_intent_id})
    assert resp.status_code == 400

    auth_client.put("/auth/me/card", json={"setup_intent_id": setup_intent_id})
    assert _label(other) is None
    other.delete("/auth/me/card")
    assert _label(auth_client) == "Visa ending in 4242"


def test_card_needs_the_person_not_an_api_key(auth_client, make_client, stripe_stub):
    key = auth_client.post("/api-keys", json={"name": "Agent"}).json()["api_key"]
    api, headers = make_client(), {"Authorization": f"Bearer {key}"}
    assert api.get("/auth/me/card", headers=headers).status_code == 403
    assert api.post("/auth/me/card/setup", headers=headers).status_code == 403
    assert api.delete("/auth/me/card", headers=headers).status_code == 403


def test_card_forms_are_limited(auth_client, stripe_stub, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "rate_limit_card_setup", 2)
    codes = [auth_client.post("/auth/me/card/setup").status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_a_card_removed_in_stripe_is_not_shown(auth_client, stripe_stub):
    save_card(auth_client, stripe_stub)
    stripe_stub.payment_methods.clear()
    assert _label(auth_client) is None


def test_card_form_needs_the_publishable_key(auth_client, stripe_stub, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "stripe_publishable_key", "")
    assert auth_client.post("/auth/me/card/setup").status_code == 503
    assert stripe_stub.setup_intents == {}


def test_two_card_forms_opened_at_once_share_one_customer(auth_client, stripe_stub, monkeypatch):
    created: list[str] = []

    def create(**_params):
        created.append(name := f"cus_{len(created)}")
        if len(created) == 1:
            auth_client.post("/auth/me/card/setup")  # The second tab.
        return {"id": name}

    monkeypatch.setattr(stripe.Customer, "create", staticmethod(create))
    auth_client.post("/auth/me/card/setup")
    assert len(created) == 2
    assert len({form["customer"] for form in stripe_stub.setup_intents.values()}) == 1
