"""Saving, replacing and removing a card. None of it charges anything."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import stripe
from sqlalchemy import select

from conftest import save_card, send_stripe_event, signup


@pytest.fixture(autouse=True)
def no_charges(monkeypatch):
    """Nothing here may take money."""

    def refuse(**_params):
        raise AssertionError("a card was charged")

    monkeypatch.setattr(stripe.PaymentIntent, "create", staticmethod(refuse))


def _label(client) -> str | None:
    return client.get("/auth/me/card").json()["label"]


def _cards() -> list:
    from app.db import SessionLocal
    from app.models import PaymentCardModel

    with SessionLocal() as db:
        return list(db.scalars(select(PaymentCardModel).order_by(PaymentCardModel.id)))


def _run_job(client, *, days_later: int = 0) -> dict:
    from app.db import SessionLocal
    from app.models import PaymentCardModel

    if days_later:
        with SessionLocal() as db:
            for card in db.scalars(select(PaymentCardModel)):
                card.created_at = datetime.now(UTC) - timedelta(days=days_later)
            db.commit()
    return client.post("/internal/jobs/payments").json()["cards"]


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


def test_what_the_seller_agreed_to_is_kept(auth_client, stripe_stub):
    from app.db import SessionLocal
    from app.models import PaymentAgreementModel

    shown = auth_client.post("/auth/me/card/setup").json()["save_card_agreement"]
    save_card(auth_client, stripe_stub)
    with SessionLocal() as db:
        agreement = db.scalars(select(PaymentAgreementModel)).one()
    assert agreement.text == shown
    assert (agreement.kind, agreement.source) == ("save_card", "profile")
    assert (agreement.card_brand, agreement.card_last4) == ("visa", "4242")
    assert agreement.agreed_at is not None


def test_replacing_a_card_deletes_the_old_one(auth_client, stripe_stub):
    save_card(auth_client, stripe_stub)
    save_card(auth_client, stripe_stub, brand="mastercard", last4="4444")

    assert _label(auth_client) == "Mastercard ending in 4444"
    _run_job(auth_client, days_later=2)
    assert list(stripe_stub.payment_methods) == ["pm_2"]
    assert _label(auth_client) == "Mastercard ending in 4444"


def test_removing_a_card_deletes_it(auth_client, stripe_stub):
    save_card(auth_client, stripe_stub)
    assert auth_client.delete("/auth/me/card").json()["label"] is None
    assert _label(auth_client) is None
    assert stripe_stub.payment_methods == {}


def test_a_failed_deletion_is_retried(auth_client, stripe_stub):
    save_card(auth_client, stripe_stub)
    stripe_stub.detach_error = stripe.error.APIConnectionError("down")
    auth_client.delete("/auth/me/card")
    assert _label(auth_client) is None
    assert _run_job(auth_client) == {"deleted": 0, "failed": 1}

    stripe_stub.detach_error = None
    assert _run_job(auth_client) == {"deleted": 1, "failed": 0}
    assert stripe_stub.payment_methods == {}
    assert _run_job(auth_client) == {"deleted": 0, "failed": 0}


def test_a_card_that_was_entered_but_never_used_is_deleted(auth_client, stripe_stub):
    form = auth_client.post("/auth/me/card/setup").json()
    stripe_stub.finish_card_form(form["client_secret"])
    auth_client.post("/auth/me/card/setup")  # opened and abandoned

    assert _run_job(auth_client) == {"deleted": 0, "failed": 0}
    assert _run_job(auth_client, days_later=2) == {"deleted": 2, "failed": 0}
    assert stripe_stub.payment_methods == {}
    assert stripe_stub.setup_intents["seti_2"]["status"] == "canceled"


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


def test_guests_cannot_save_a_card(client, stripe_stub):
    assert client.post("/auth/guest").status_code == 200
    assert client.post("/auth/me/card/setup").status_code == 403


def test_card_forms_are_limited(auth_client, stripe_stub, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "rate_limit_card_setup", 2)
    codes = [auth_client.post("/auth/me/card/setup").status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_a_form_that_keeps_failing_is_closed(auth_client, stripe_stub, monkeypatch):
    auth_client.post("/auth/me/card/setup")
    for attempt in range(1, 6):
        send_stripe_event(auth_client, monkeypatch, "setup_intent.setup_failed", {"id": "seti_1"})
        status = stripe_stub.setup_intents["seti_1"]["status"]
        assert status == ("canceled" if attempt == 5 else "requires_payment_method")


def test_a_card_removed_in_stripe_is_forgotten(auth_client, stripe_stub, monkeypatch):
    save_card(auth_client, stripe_stub)
    for _ in range(2):  # Stripe can repeat itself.
        send_stripe_event(auth_client, monkeypatch, "payment_method.detached", {"id": "pm_1"})
        assert _label(auth_client) is None


def test_a_reissued_card_is_followed_but_a_new_brand_is_not(
    auth_client, stripe_stub, monkeypatch
):
    save_card(auth_client, stripe_stub)

    def reissue(**card) -> None:
        send_stripe_event(
            auth_client,
            monkeypatch,
            "payment_method.automatically_updated",
            {"id": "pm_1", "card": card},
        )

    reissue(brand="visa", last4="1111")
    assert _label(auth_client) == "Visa ending in 1111"
    reissue(brand="mastercard", last4="2222")
    assert _label(auth_client) is None
    assert stripe_stub.payment_methods == {}


def test_card_form_needs_the_publishable_key(auth_client, stripe_stub, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "stripe_publishable_key", "")
    assert auth_client.post("/auth/me/card/setup").status_code == 503
    assert _cards() == []


def test_a_late_failure_message_keeps_a_good_card(auth_client, stripe_stub, monkeypatch):
    form = auth_client.post("/auth/me/card/setup").json()
    setup_intent_id = form["client_secret"].removesuffix("_secret")
    failed = ("setup_intent.setup_failed", {"id": setup_intent_id})
    for _ in range(4):
        send_stripe_event(auth_client, monkeypatch, *failed)
    stripe_stub.finish_card_form(form["client_secret"])
    auth_client.put("/auth/me/card", json={"setup_intent_id": setup_intent_id})
    send_stripe_event(auth_client, monkeypatch, *failed)
    assert _label(auth_client) == "Visa ending in 4242"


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
