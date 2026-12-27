"""The review page: the only place an order is placed. Placing never charges."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import stripe
from sqlalchemy import select

from conftest import (
    create_order,
    order_with_unknown_address,
    place_order,
    save_card,
    send_stripe_event,
    signup,
    what_was_shown,
)


@pytest.fixture(autouse=True)
def no_charges(monkeypatch, stripe_stub):
    """Nothing here may take money."""

    def refuse(**_params):
        raise AssertionError("a card was charged")

    monkeypatch.setattr(stripe.PaymentIntent, "create", staticmethod(refuse))


@pytest.fixture
def address_emails(monkeypatch) -> list[str]:
    """Recipients we emailed for their address."""
    import app.stripe_payments as sp

    sent: list[str] = []
    monkeypatch.setattr(
        sp,
        "send_recipient_address_request",
        lambda **kw: sent.append(kw["recipient_email"]) or True,
    )
    return sent


CSV = (
    "Name,Email,Cookies,Address\n"
    "Jane Smith,jane@example.com,4,\"123 Main St, Springfield, IL 62704\"\n"
    "Bob Jones,bob@example.com,12,\n"
)


def _import_csv(client) -> dict:
    resp = client.post(
        "/gift-orders/import", files={"file": ("gifts.csv", CSV.encode(), "text/csv")}
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _path(review_url: str) -> str:
    return f"/reviews/{review_url.rsplit('/', 1)[1]}"


def _db(model, **filters) -> list:
    from app.db import SessionLocal

    with SessionLocal() as db:
        return list(db.scalars(select(model).filter_by(**filters)))


def _new_card(client, stripe_stub, review_url: str, **card) -> str:
    form = client.post(f"{_path(review_url)}/card-setup")
    assert form.status_code == 200, form.text
    return stripe_stub.finish_card_form(form.json()["client_secret"], **card)


def _run_job(client) -> dict:
    return client.post("/internal/jobs/payments").json()


# --- Placing ---------------------------------------------------------------


def test_review_shows_the_gift_total_card_and_agreement(auth_client, prospect_id, stripe_stub):
    order = create_order(auth_client, prospect_id)
    save_card(auth_client, stripe_stub)

    review = auth_client.get(_path(order["review_url"])).json()
    price = stripe_stub.retrieved_price["unit_amount"]
    assert review["state"] == "draft"
    assert review["total_cents"] == price
    assert review["gifts"][0]["shipping_address"] == order["shipping_address"]
    assert review["card_label"] == "Visa ending in 4242"
    agreement = review["saved_card_agreement"]
    assert agreement.startswith("You won't be charged now.")
    assert f"charge your Visa ending in 4242 ${price / 100:,.2f}" in agreement
    assert "when we send it, even if you're not here" in agreement
    assert "charge this card" in review["new_card_agreement"]


def test_placing_with_a_known_address_makes_it_ready_and_charges_nothing(
    auth_client, prospect_id, stripe_stub
):
    order = create_order(auth_client, prospect_id)
    placed = place_order(auth_client, stripe_stub, order["review_url"])

    assert placed["state"] == "placed"
    assert placed["card_label"] == "Visa ending in 4242"
    gift = auth_client.get(f"/gift-orders/{order['id']}").json()
    assert (gift["status"], gift["payment_status"]) == ("ready", "pending")
    assert gift["price_cents"] == stripe_stub.retrieved_price["unit_amount"]
    assert gift["review_url"] is None


def test_placing_with_an_unknown_address_emails_the_recipient_once(
    auth_client, prospect_id, stripe_stub, address_emails
):
    gift = order_with_unknown_address(auth_client, stripe_stub, prospect_id)
    assert gift["status"] == "no_address"
    assert gift["redeem_code"]
    assert address_emails == ["dana@example.com"]


def test_nobody_is_emailed_before_the_order_is_placed(auth_client, stripe_stub, address_emails):
    imported = _import_csv(auth_client)
    assert address_emails == []
    assert all(gift["status"] == "draft" for gift in imported["created"])

    placed = place_order(auth_client, stripe_stub, imported["review_url"])
    assert address_emails == ["bob@example.com"]
    assert [gift["status"] for gift in placed["gifts"]] == ["ready", "no_address"]


def test_agreement_is_recorded_word_for_word(auth_client, stripe_stub):
    from app.models import PaymentAgreementModel

    imported = _import_csv(auth_client)
    save_card(auth_client, stripe_stub)
    shown = auth_client.get(_path(imported["review_url"])).json()
    place_order(auth_client, stripe_stub, imported["review_url"])

    [agreement] = _db(PaymentAgreementModel, kind="place_order")
    assert agreement.text == shown["saved_card_agreement"]
    assert "Each gift is a separate charge." in agreement.text
    assert "Gifts with no address after 7 days are canceled and not charged." in agreement.text
    assert agreement.amount_cents == shown["total_cents"]
    assert (agreement.source, agreement.card_last4) == ("web", "4242")
    assert agreement.placement_id is not None


def test_placing_twice_places_once(auth_client, prospect_id, stripe_stub, address_emails):
    from app.models import PaymentAgreementModel

    gift = order_with_unknown_address(auth_client, stripe_stub, prospect_id)
    from app.models import OrderPlacementModel

    [placement] = _db(OrderPlacementModel)
    again = auth_client.post(
        f"/reviews/{placement.token}/place", json={"total_cents": gift["price_cents"], "agreement": ""}
    )
    assert again.status_code == 200
    assert again.json()["state"] == "placed"
    assert address_emails == ["dana@example.com"]
    assert len(_db(PaymentAgreementModel, kind="place_order")) == 1


def test_placing_again_while_emails_are_sending_emails_each_person_once(
    auth_client, stripe_stub, monkeypatch
):
    import app.stripe_payments as sp

    imported = _import_csv(auth_client)
    save_card(auth_client, stripe_stub)
    path = _path(imported["review_url"])
    shown = what_was_shown(auth_client, path)
    sent: list[str] = []

    def slow_email(**kwargs):
        if not sent:
            sent.append(kwargs["recipient_email"])
            assert auth_client.post(f"{path}/place", json=shown).status_code == 200
        else:
            sent.append(kwargs["recipient_email"])
        return True

    monkeypatch.setattr(sp, "send_recipient_address_request", slow_email)
    assert auth_client.post(f"{path}/place", json=shown).status_code == 200
    assert sent == ["bob@example.com"]


# --- Placing that fails changes nothing -------------------------------------


def _assert_not_placed(client, order_id: int, address_emails: list[str]) -> None:
    from app.models import PaymentAgreementModel

    assert client.get(f"/gift-orders/{order_id}").json()["status"] == "draft"
    assert address_emails == []
    assert _db(PaymentAgreementModel, kind="place_order") == []


def test_a_changed_price_stops_the_order(auth_client, stripe_stub, address_emails):
    imported = _import_csv(auth_client)
    save_card(auth_client, stripe_stub)
    resp = auth_client.post(f"{_path(imported['review_url'])}/place", json={"total_cents": 1, "agreement": ""})
    assert resp.status_code == 409
    assert "The total is now $" in resp.json()["detail"]
    _assert_not_placed(auth_client, imported["created"][1]["id"], address_emails)


def test_a_card_the_seller_was_not_shown_stops_the_order(
    auth_client, stripe_stub, address_emails
):
    imported = _import_csv(auth_client)
    path = _path(imported["review_url"])
    save_card(auth_client, stripe_stub)
    shown = what_was_shown(auth_client, path)
    save_card(auth_client, stripe_stub, brand="mastercard", last4="4444")  # In another tab.

    resp = auth_client.post(f"{path}/place", json=shown)
    assert resp.status_code == 409
    assert "changed since you opened it" in resp.json()["detail"]
    _assert_not_placed(auth_client, imported["created"][1]["id"], address_emails)


def test_no_card_stops_the_order(auth_client, stripe_stub, address_emails):
    imported = _import_csv(auth_client)
    path = _path(imported["review_url"])
    shown = what_was_shown(auth_client, path)
    assert auth_client.post(f"{path}/place", json=shown).status_code == 400
    auth_client.post(f"{path}/card-setup")  # opened, never finished
    unfinished = auth_client.post(
        f"{path}/place", json={**shown, "setup_intent_id": "seti_1"}
    )
    assert unfinished.status_code == 400
    _assert_not_placed(auth_client, imported["created"][1]["id"], address_emails)


def test_an_expired_link_cancels_the_draft(auth_client, prospect_id, stripe_stub, address_emails):
    from app.db import SessionLocal
    from app.models import OrderPlacementModel

    order = create_order(auth_client, prospect_id)
    save_card(auth_client, stripe_stub)
    with SessionLocal() as db:
        db.scalar(select(OrderPlacementModel)).expires_at = datetime.now(UTC) - timedelta(days=1)
        db.commit()
    place_order(auth_client, stripe_stub, order["review_url"], expect=410)

    assert _run_job(auth_client)["expired_drafts"] == 1
    assert auth_client.get(f"/gift-orders/{order['id']}").json()["status"] == "canceled"
    review = auth_client.get(_path(order["review_url"]))
    assert review.json()["state"] == "canceled"
    # Nobody was asked for an address, so there is no expired link to resend.
    assert auth_client.get("/gift-orders/expired-address-requests").json() == []


def test_a_canceled_draft_cannot_be_placed(
    auth_client, admin_client, prospect_id, stripe_stub, address_emails
):
    order = create_order(auth_client, prospect_id)
    save_card(auth_client, stripe_stub)
    admin_client.patch(f"/admin/gift-orders/{order['id']}", json={"status": "canceled"})
    place_order(auth_client, stripe_stub, order["review_url"], expect=409)


def test_nobody_can_see_or_place_another_sellers_order(
    auth_client, make_client, prospect_id, stripe_stub
):
    order = create_order(auth_client, prospect_id)
    path = _path(order["review_url"])
    assert make_client().get(path).status_code == 401

    other = signup(make_client(), "other@example.com")
    save_card(other, stripe_stub)
    assert other.get(path).status_code == 404
    assert other.post(f"{path}/card-setup").status_code == 404
    assert other.post(f"{path}/place", json={"total_cents": 1, "agreement": ""}).status_code == 404


# --- Which card ------------------------------------------------------------


def test_a_card_for_this_order_only_is_not_saved(auth_client, prospect_id, stripe_stub):
    order = create_order(auth_client, prospect_id)
    setup_intent_id = _new_card(auth_client, stripe_stub, order["review_url"])
    placed = place_order(
        auth_client, stripe_stub, order["review_url"], setup_intent_id=setup_intent_id
    )
    assert placed["card_label"] == "Visa ending in 4242"
    assert auth_client.get("/auth/me/card").json()["label"] is None


def test_ticking_the_box_saves_the_card(auth_client, prospect_id, stripe_stub):
    from app.models import PaymentAgreementModel

    order = create_order(auth_client, prospect_id)
    setup_intent_id = _new_card(auth_client, stripe_stub, order["review_url"])
    place_order(
        auth_client,
        stripe_stub,
        order["review_url"],
        setup_intent_id=setup_intent_id,
        save_card=True,
    )
    assert auth_client.get("/auth/me/card").json() == {
        "label": "Visa ending in 4242",
        "gifts_waiting": 1,
    }
    assert len(_db(PaymentAgreementModel, kind="save_card")) == 1


def test_a_different_card_for_one_order_leaves_the_saved_card(
    auth_client, prospect_id, stripe_stub
):
    save_card(auth_client, stripe_stub)
    order = create_order(auth_client, prospect_id)
    setup_intent_id = _new_card(
        auth_client, stripe_stub, order["review_url"], brand="mastercard", last4="4444"
    )
    placed = place_order(
        auth_client, stripe_stub, order["review_url"], setup_intent_id=setup_intent_id
    )
    assert placed["card_label"] == "Mastercard ending in 4444"
    assert auth_client.get("/auth/me/card").json()["label"] == "Visa ending in 4242"


def test_guests_can_place_an_order_but_not_save_the_card(client, stripe_stub):
    from conftest import create_prospect

    client.post("/auth/guest")
    prospect = create_prospect(client, email="guest-prospect@example.com")
    order = create_order(client, prospect["id"])
    assert client.get(_path(order["review_url"])).json()["can_save_card"] is False
    setup_intent_id = _new_card(client, stripe_stub, order["review_url"])
    place_order(
        client,
        stripe_stub,
        order["review_url"],
        setup_intent_id=setup_intent_id,
        save_card=True,
    )
    assert client.get("/auth/me/card").json()["label"] is None


def test_an_order_card_is_kept_until_its_gifts_are_finished(
    auth_client, admin_client, prospect_id, stripe_stub
):
    order = create_order(auth_client, prospect_id)
    setup_intent_id = _new_card(auth_client, stripe_stub, order["review_url"])
    place_order(auth_client, stripe_stub, order["review_url"], setup_intent_id=setup_intent_id)
    assert _run_job(auth_client)["cards"]["deleted"] == 0

    admin_client.patch(f"/admin/gift-orders/{order['id']}", json={"status": "canceled"})
    assert _run_job(auth_client)["cards"]["deleted"] == 1
    assert stripe_stub.payment_methods == {}


def test_replacing_the_saved_card_keeps_the_old_one_for_gifts_already_ordered(
    auth_client, prospect_id, stripe_stub
):
    order = create_order(auth_client, prospect_id)
    place_order(auth_client, stripe_stub, order["review_url"])
    save_card(auth_client, stripe_stub, brand="mastercard", last4="4444")
    _run_job(auth_client)
    assert list(stripe_stub.payment_methods) == ["pm_1", "pm_2"]


# --- After placing ---------------------------------------------------------


def test_receiving_an_address_makes_the_gift_ready_and_charges_nothing(
    auth_client, prospect_id, stripe_stub
):
    gift = order_with_unknown_address(auth_client, stripe_stub, prospect_id)
    price = gift["price_cents"]
    stripe_stub.retrieved_price["unit_amount"] = price + 500  # A later price change doesn't touch this gift.
    auth_client.post(
        f"/public/redeem/{gift['redeem_code']}", json={"shipping_address": "456 Oak Ave"}
    )
    after = auth_client.get(f"/gift-orders/{gift['id']}").json()
    assert (after["status"], after["payment_status"]) == ("ready", "pending")
    assert after["price_cents"] == price


def test_an_address_email_that_failed_is_sent_later(
    auth_client, prospect_id, stripe_stub, monkeypatch
):
    import app.stripe_payments as sp
    from app.db import SessionLocal
    from app.models import OrderPlacementModel

    sent: list[str] = []
    monkeypatch.setattr(sp, "send_recipient_address_request", lambda **_kw: False)
    order_with_unknown_address(auth_client, stripe_stub, prospect_id)
    monkeypatch.setattr(
        sp,
        "send_recipient_address_request",
        lambda **kw: sent.append(kw["recipient_email"]) or True,
    )
    assert _run_job(auth_client)["address_emails_retried"] == 0  # Still being sent.
    with SessionLocal() as db:
        db.scalar(select(OrderPlacementModel)).placed_at = datetime.now(UTC) - timedelta(hours=1)
        db.commit()
    assert _run_job(auth_client)["address_emails_retried"] == 1
    assert _run_job(auth_client)["address_emails_retried"] == 0
    assert sent == ["dana@example.com"]


def test_a_card_removed_in_stripe_is_not_offered(
    auth_client, prospect_id, stripe_stub, monkeypatch
):
    save_card(auth_client, stripe_stub)
    order = create_order(auth_client, prospect_id)
    send_stripe_event(auth_client, monkeypatch, "payment_method.detached", {"id": "pm_1"})
    assert auth_client.get(_path(order["review_url"])).json()["card_label"] is None


def test_a_placed_order_does_not_name_a_removed_card(auth_client, prospect_id, stripe_stub):
    from app.models import OrderPlacementModel

    order_with_unknown_address(auth_client, stripe_stub, prospect_id)
    [placement] = _db(OrderPlacementModel)
    assert auth_client.get(f"/reviews/{placement.token}").json()["card_label"]
    auth_client.delete("/auth/me/card")
    assert auth_client.get(f"/reviews/{placement.token}").json()["card_label"] is None
