"""When cards are charged: only when our team presses Charge card, one gift at a time."""

from __future__ import annotations

import pytest
import stripe

from conftest import (
    create_order,
    new_card,
    order_with_unknown_address,
    place_order,
    save_card,
    send_stripe_event,
    signup,
    what_was_shown,
)

ADDRESS = {
    "shipping_street": "123 Main St",
    "shipping_city": "Austin",
    "shipping_state": "TX",
    "shipping_postal_code": "78701",
}


def _to(outbox: list[dict], address: str) -> list[str]:
    return [email["subject"] for email in outbox if address in email["to"]]


def _team(outbox: list[dict]) -> list[str]:
    return _to(outbox, "team@example.com")


def _ready_gift(client, stripe_stub, prospect_id: int) -> dict:
    created = create_order(client, prospect_id)
    place_order(client, stripe_stub, created["review_url"])
    return client.get(f"/gift-orders/{created['id']}").json()


def _five_ready_gifts(client, stripe_stub) -> list[int]:
    rows = "".join(
        f'Buyer {n},buyer{n}@example.com,4,"{n} Main St, Austin, TX 78701"\n' for n in range(5)
    )
    imported = client.post(
        "/gift-orders/import",
        files={"file": ("g.csv", ("Name,Email,Cookies,Address\n" + rows).encode(), "text/csv")},
    ).json()
    place_order(client, stripe_stub, imported["review_url"])
    return [gift["id"] for gift in imported["created"]]


def _charge(admin, gift_id: int, expect: int = 200) -> dict:
    resp = admin.post(f"/admin/gift-orders/{gift_id}/charge")
    assert resp.status_code == expect, resp.text
    return resp.json()


def _set_status(admin, gift_id: int, status: str) -> int:
    return admin.patch(f"/admin/gift-orders/{gift_id}", json={"status": status}).status_code


def _cancel(admin, gift_id: int) -> int:
    return admin.post(f"/admin/gift-orders/{gift_id}/cancel").status_code


def _state(admin, gift_id: int) -> tuple[str, str]:
    gift = admin.get(f"/admin/gift-orders/{gift_id}").json()
    return gift["status"], gift["payment_status"]


def _edit(gift_id: int, **values) -> None:
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        gift = db.get(GiftOrderModel, gift_id)
        for name, value in values.items():
            setattr(gift, name, value)
        db.commit()


def _use_another_card(client, stripe_stub, gift_id: int, expect: int = 200, **choices) -> dict:
    path = f"/reviews/{gift_id}"
    setup_intent_id = new_card(client, stripe_stub, last4="1111")
    shown = {**what_was_shown(client, path), "setup_intent_id": setup_intent_id, **choices}
    resp = client.post(f"{path}/card", json=shown)
    assert resp.status_code == expect, resp.text
    return resp.json()


# --- The rule --------------------------------------------------------------


def test_placing_with_a_known_address_does_not_charge(
    auth_client, admin_client, prospect_id, stripe_stub, outbox
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)

    assert stripe_stub.payments == {}
    assert _state(admin_client, gift["id"]) == ("ready", "pending")
    emails = [email for email in outbox if "team@example.com" in email["to"]]
    assert [email["subject"] for email in emails] == [
        f"New cookie order #{gift['id']}"
    ]
    assert "Payment_status: pending" in emails[0]["text"]


def test_orders_placed_together_are_one_team_email(auth_client, stripe_stub, outbox):
    _five_ready_gifts(auth_client, stripe_stub)
    assert _team(outbox) == ["New cookie orders (5)"]


def test_receiving_an_address_does_not_charge_and_tells_the_team(
    auth_client, client, admin_client, prospect_id, stripe_stub, outbox
):
    gift = order_with_unknown_address(auth_client, stripe_stub, prospect_id)
    assert _team(outbox) == [f"New cookie order #{gift['id']} — no shipping address yet"]
    outbox.clear()

    for _ in range(2):
        client.post(f"/public/redeem/{gift['redeem_code']}", json=ADDRESS)

    assert stripe_stub.payments == {}
    assert _state(admin_client, gift["id"]) == ("ready", "pending")
    assert _team(outbox) == [f"New cookie order #{gift['id']}"]


def test_adding_or_replacing_a_card_does_not_charge(auth_client, prospect_id, stripe_stub):
    _ready_gift(auth_client, stripe_stub, prospect_id)
    save_card(auth_client, stripe_stub, last4="1111")
    assert stripe_stub.payments == {}


def test_five_ready_gifts_are_five_separate_charges(auth_client, admin_client, stripe_stub):
    gifts = _five_ready_gifts(auth_client, stripe_stub)

    _charge(admin_client, gifts[0])
    assert stripe_stub.charged == [100]
    for gift_id in gifts[1:]:
        _charge(admin_client, gift_id)

    assert stripe_stub.charged == [100] * 5
    charged_for = [p["metadata"]["gift_order_id"] for p in stripe_stub.payments.values()]
    assert charged_for == [str(gift_id) for gift_id in gifts]


def test_being_paid_does_not_email_the_team(
    auth_client, admin_client, prospect_id, stripe_stub, outbox
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    outbox.clear()

    _charge(admin_client, gift["id"])

    assert _team(outbox) == []


# --- Charging one gift -----------------------------------------------------


def test_charge_card_takes_the_locked_price_and_makes_it_ok_to_order(
    auth_client, admin_client, prospect_id, stripe_stub, outbox
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    outbox.clear()
    stripe_stub.retrieved_price["unit_amount"] = 999

    charged = _charge(admin_client, gift["id"])

    assert (charged["status"], charged["payment_status"]) == ("queued", "paid")
    assert charged["card_label"] == "Visa ending in 4242"
    assert charged["paid_at"]
    [payment] = stripe_stub.payments.values()
    assert (payment["amount"], payment["currency"], payment["off_session"]) == (100, "usd", True)
    assert payment["statement_descriptor_suffix"] == f"ORDER {gift['id']}"
    assert _to(outbox, "seller@example.com") == [f"Receipt — order #{gift['id']}"]
    assert _set_status(admin_client, gift["id"], "ordered") == 200


def test_marking_an_unpaid_gift_sent_charges_nothing(
    auth_client, admin_client, prospect_id, stripe_stub, outbox
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    outbox.clear()
    for status in ("ordered", "shipped", "delivered"):
        assert _set_status(admin_client, gift["id"], status) == 200
        assert _state(admin_client, gift["id"]) == (status, "pending")
        _charge(admin_client, gift["id"], expect=409)
    assert stripe_stub.payments == {}
    assert outbox == []

    # Setting it back lets the team charge it after all.
    assert _set_status(admin_client, gift["id"], "ready") == 200
    _charge(admin_client, gift["id"])
    assert stripe_stub.charged == [100]


def test_only_the_team_can_charge(auth_client, client, prospect_id, stripe_stub):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    assert auth_client.post(f"/admin/gift-orders/{gift['id']}/charge").status_code == 403


@pytest.mark.parametrize("status", ["draft", "no_address", "canceled"])
def test_a_gift_that_is_not_ready_cannot_be_charged(
    auth_client, admin_client, prospect_id, stripe_stub, status
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    _edit(gift["id"], status=status)
    _charge(admin_client, gift["id"], expect=409)
    assert stripe_stub.payments == {}


# --- Never twice -----------------------------------------------------------


def test_pressing_charge_again_does_not_charge_again(
    auth_client, admin_client, prospect_id, stripe_stub, outbox
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    for _ in range(3):
        _charge(admin_client, gift["id"])
    assert stripe_stub.charged == [100]
    assert len([s for s in _to(outbox, "seller@example.com") if "Receipt" in s]) == 1


def test_a_teammate_pressing_while_it_is_charging_does_not_charge_again(
    auth_client, admin_client, prospect_id, stripe_stub, monkeypatch
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    create = stripe.PaymentIntent.create
    keys = []

    def slow_create(**params):
        keys.append(params["idempotency_key"])
        if len(keys) > 1:
            # Stripe's answer while the first request with this key is still running.
            raise stripe.error.IdempotencyError("Key in use.")
        # The teammate presses while Stripe is still working on the first press.
        meanwhile = _charge(admin_client, gift["id"])
        assert meanwhile["payment_status"] == "charging"
        assert _cancel(admin_client, gift["id"]) == 409
        assert _set_status(admin_client, gift["id"], "ordered") == 409
        return create(**params)

    monkeypatch.setattr(stripe.PaymentIntent, "create", staticmethod(slow_create))
    _charge(admin_client, gift["id"])

    assert len(keys) == 2 and len(set(keys)) == 1
    assert stripe_stub.charged == [100]
    assert _state(admin_client, gift["id"]) == ("queued", "paid")


def test_repeated_and_early_stripe_messages_count_once(
    auth_client, admin_client, prospect_id, stripe_stub, outbox, monkeypatch
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    outbox.clear()
    create = stripe.PaymentIntent.create

    def message_first(**params):
        payment = create(**params)
        send_stripe_event(admin_client, monkeypatch, "payment_intent.succeeded", payment)
        return payment

    monkeypatch.setattr(stripe.PaymentIntent, "create", staticmethod(message_first))
    _charge(admin_client, gift["id"])
    [payment] = stripe_stub.payments.values()
    send_stripe_event(admin_client, monkeypatch, "payment_intent.succeeded", payment)

    assert _state(admin_client, gift["id"]) == ("queued", "paid")
    assert len(outbox) == 1  # The receipt.


# --- When Stripe's answer gets lost ----------------------------------------


def test_a_lost_answer_blocks_everything_until_we_find_the_charge(
    auth_client, admin_client, prospect_id, stripe_stub
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    stripe_stub.next_charge = "lost"

    assert _charge(admin_client, gift["id"])["payment_status"] == "charging"
    assert _set_status(admin_client, gift["id"], "ordered") == 409
    assert _cancel(admin_client, gift["id"]) == 409

    assert _charge(admin_client, gift["id"])["payment_status"] == "paid"
    assert stripe_stub.charged == [100]


def test_a_lost_answer_after_a_decline_is_not_mixed_up_with_the_decline(
    auth_client, admin_client, prospect_id, stripe_stub
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    for _ in range(2):
        stripe_stub.next_charge = "declined"
        _charge(admin_client, gift["id"])
        _use_another_card(auth_client, stripe_stub, gift["id"])
    stripe_stub.next_charge = "lost"
    _charge(admin_client, gift["id"])

    assert _charge(admin_client, gift["id"])["payment_status"] == "paid"
    assert stripe_stub.charged == [100]


def test_a_lost_decline_is_found_too(auth_client, admin_client, prospect_id, stripe_stub):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    stripe_stub.next_charge = "declined"
    create = stripe_stub._payment_create

    def declined_but_lost(**params):
        with pytest.raises(stripe.error.CardError):
            create(**params)
        raise stripe.error.APIConnectionError("Connection reset.")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(stripe.PaymentIntent, "create", staticmethod(declined_but_lost))
        assert _charge(admin_client, gift["id"])["payment_status"] == "charging"
    found = _charge(admin_client, gift["id"])
    assert (found["status"], found["card_problem"]) == ("needs_card", "declined")


def test_too_many_requests_could_hide_a_charge_so_nobody_charges_again(
    auth_client, admin_client, prospect_id, stripe_stub, monkeypatch
):
    """Stripe's library retries by itself, so this can be the answer to a second try."""
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    charge = stripe_stub._payment_create

    def charged_but_refused(**params):
        charge(**params)
        raise stripe.error.RateLimitError("Too many requests")

    monkeypatch.setattr(stripe.PaymentIntent, "create", staticmethod(charged_but_refused))
    assert _charge(admin_client, gift["id"])["payment_status"] == "charging"
    assert _charge(admin_client, gift["id"])["payment_status"] == "paid"
    assert len(stripe_stub.charged) == 1


def test_a_charge_stripe_never_got_is_sent_again(
    auth_client, admin_client, prospect_id, stripe_stub
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    stripe_stub.next_charge = stripe.error.APIConnectionError("No route.")
    assert _charge(admin_client, gift["id"])["payment_status"] == "charging"

    stripe_stub.next_charge = "succeeded"
    assert _charge(admin_client, gift["id"])["payment_status"] == "paid"
    assert stripe_stub.charged == [100]


def test_a_request_stripe_refuses_leaves_the_gift_ready(
    auth_client, admin_client, prospect_id, stripe_stub
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    stripe_stub.next_charge = stripe.error.InvalidRequestError("Bad amount.", param="amount")
    assert "Nothing was charged" in _charge(admin_client, gift["id"], expect=502)["detail"]
    assert _state(admin_client, gift["id"]) == ("ready", "pending")


# --- Declined --------------------------------------------------------------


def test_a_decline_stops_that_gift_only(
    auth_client, admin_client, stripe_stub, outbox
):
    gifts = _five_ready_gifts(auth_client, stripe_stub)
    outbox.clear()

    stripe_stub.next_charge = "declined"
    declined = _charge(admin_client, gifts[0])
    _charge(admin_client, gifts[1])
    stripe_stub.next_charge = "succeeded"
    _charge(admin_client, gifts[2])

    assert (declined["status"], declined["card_problem"]) == ("needs_card", "declined")
    _charge(admin_client, gifts[0], expect=409)
    assert stripe_stub.charged == [100]
    assert _to(outbox, "seller@example.com") == [f"Receipt — order #{gifts[2]}"]
    # The order page links the seller to where they can fix the card.
    assert auth_client.get(f"/gift-orders/{gifts[0]}").json()["review_url"]


def test_changing_the_card_stops_if_a_charge_starts_meanwhile(
    auth_client, admin_client, stripe_stub, monkeypatch
):
    gifts = _five_ready_gifts(auth_client, stripe_stub)
    stripe_stub.next_charge = "approval"
    _charge(admin_client, gifts[0])
    close = stripe_stub._payment_cancel

    def charge_starts(payment_id, **kwargs):
        _edit(gifts[1], payment_status="charging")
        return close(payment_id, **kwargs)

    monkeypatch.setattr(stripe.PaymentIntent, "cancel", staticmethod(charge_starts))
    _use_another_card(auth_client, stripe_stub, gifts[0], expect=409)


def test_another_card_puts_gifts_back_to_ready_without_charging(
    auth_client, admin_client, stripe_stub
):
    gifts = _five_ready_gifts(auth_client, stripe_stub)
    stripe_stub.next_charge = "declined"
    _charge(admin_client, gifts[0])
    _charge(admin_client, gifts[1])
    stripe_stub.next_charge = "succeeded"
    _charge(admin_client, gifts[2])

    review = auth_client.get(f"/reviews/{gifts[0]}").json()
    assert review["state"] == "needs_card"
    # Four of the five gifts aren't paid yet.
    assert review["total_cents"] == 400

    fixed = _use_another_card(auth_client, stripe_stub, gifts[0])

    assert fixed["state"] == "placed"
    assert stripe_stub.charged == [100]
    assert _state(admin_client, gifts[0]) == ("ready", "pending")

    paid = _charge(admin_client, gifts[0])
    assert paid["card_label"] == "Visa ending in 1111"
    # One gift, charged once, whatever happened before.
    assert stripe_stub.charged == [100, 100]
    # The seller's saved card is unchanged.
    assert auth_client.get("/auth/me/card").json()["label"] == "Visa ending in 4242"


def test_the_same_card_can_be_tried_again(auth_client, admin_client, prospect_id, stripe_stub):
    """The seller calls their bank, then keeps their saved card."""
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    stripe_stub.next_charge = "declined"
    _charge(admin_client, gift["id"])
    _use_another_card(auth_client, stripe_stub, gift["id"], setup_intent_id=None)
    assert "pm_1" in stripe_stub.payment_methods

    stripe_stub.next_charge = "succeeded"
    assert _charge(admin_client, gift["id"])["payment_status"] == "paid"
    assert stripe_stub.charged == [100]


def test_a_new_card_also_covers_other_orders_on_the_old_one(
    auth_client, admin_client, prospect_id, stripe_stub
):
    first = _ready_gift(auth_client, stripe_stub, prospect_id)
    second = _ready_gift(auth_client, stripe_stub, prospect_id)
    waiting = order_with_unknown_address(auth_client, stripe_stub, prospect_id)
    save_card(auth_client, stripe_stub, last4="2222")
    other_card = _ready_gift(auth_client, stripe_stub, prospect_id)
    stripe_stub.next_charge = "declined"
    _charge(admin_client, first["id"])

    review = auth_client.get(f"/reviews/{first['id']}").json()
    same_card = [first["id"], second["id"], waiting["id"]]
    assert [gift["id"] for gift in review["gifts"]] == same_card
    assert review["total_cents"] == 300
    _use_another_card(auth_client, stripe_stub, first["id"])

    cards = [
        auth_client.get(f"/gift-orders/{gift_id}").json()["card_label"]
        for gift_id in [*same_card, other_card["id"]]
    ]
    assert cards == ["Visa ending in 1111"] * 3 + ["Visa ending in 2222"]
    assert _state(admin_client, waiting["id"]) == ("no_address", "pending")
    # Nothing uses the first card now.
    assert "pm_1" not in stripe_stub.payment_methods


def test_changing_the_card_needs_the_total_that_was_shown(
    auth_client, admin_client, prospect_id, stripe_stub
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    stripe_stub.next_charge = "declined"
    _charge(admin_client, gift["id"])
    _use_another_card(auth_client, stripe_stub, gift["id"], expect=409, total_cents=1)
    assert _state(admin_client, gift["id"]) == ("needs_card", "pending")


def test_order_pages_open_when_stripe_is_down(
    auth_client, admin_client, prospect_id, stripe_stub, monkeypatch
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    _charge(admin_client, gift["id"])

    def down(*_args, **_kwargs):
        raise stripe.error.APIConnectionError("Down.")

    monkeypatch.setattr(stripe.PaymentIntent, "retrieve", staticmethod(down))
    for client, path in ((auth_client, "/gift-orders"), (admin_client, "/admin/gift-orders")):
        order = client.get(f"{path}/{gift['id']}").json()
        assert (order["payment_status"], order["card_label"]) == ("paid", None)


# --- The bank wants the seller to approve ----------------------------------


@pytest.fixture
def waiting_for_approval(auth_client, admin_client, prospect_id, stripe_stub) -> dict:
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    stripe_stub.next_charge = "approval"
    _charge(admin_client, gift["id"])
    stripe_stub.next_charge = "succeeded"
    return auth_client.get(f"/gift-orders/{gift['id']}").json()


def test_the_seller_approves_the_charge_already_started(
    auth_client, admin_client, stripe_stub, waiting_for_approval
):
    gift = waiting_for_approval
    assert gift["card_problem"] == "approval"
    path = f"/gift-orders/{gift['id']}/approval"
    review_path = f"/reviews/{gift['id']}"
    assert auth_client.get(review_path).json()["gifts"][0]["needs_approval"] is True

    [payment] = stripe_stub.payments.values()
    assert auth_client.post(path).json()["client_secret"] == payment["client_secret"]
    assert auth_client.post(f"{path}/check").status_code == 204
    assert auth_client.get(review_path).json()["state"] == "needs_card"

    payment["status"] = "succeeded"  # The seller finishes their bank's step.
    assert auth_client.post(f"{path}/check").status_code == 204
    assert auth_client.get(review_path).json()["state"] == "placed"

    assert _state(admin_client, gift["id"]) == ("queued", "paid")
    assert len(stripe_stub.payments) == 1


def test_approval_that_we_only_hear_about_from_stripe(
    auth_client, admin_client, stripe_stub, waiting_for_approval, monkeypatch
):
    [payment] = stripe_stub.payments.values()
    payment["status"] = "succeeded"
    send_stripe_event(auth_client, monkeypatch, "payment_intent.succeeded", payment)
    assert _state(admin_client, waiting_for_approval["id"]) == ("queued", "paid")


def test_using_another_card_closes_the_unapproved_charge(
    auth_client, admin_client, stripe_stub, waiting_for_approval
):
    _use_another_card(auth_client, stripe_stub, waiting_for_approval["id"])

    [old_payment] = stripe_stub.payments.values()
    assert old_payment["status"] == "canceled"
    _charge(admin_client, waiting_for_approval["id"])
    assert stripe_stub.charged == [100]


def test_approving_just_before_using_another_card_charges_once(
    auth_client, admin_client, stripe_stub, waiting_for_approval
):
    [payment] = stripe_stub.payments.values()
    payment["status"] = "succeeded"
    _use_another_card(auth_client, stripe_stub, waiting_for_approval["id"])

    assert _state(admin_client, waiting_for_approval["id"]) == ("queued", "paid")
    _charge(admin_client, waiting_for_approval["id"])
    assert stripe_stub.charged == [100]


def test_canceling_closes_the_unapproved_charge(
    admin_client, stripe_stub, waiting_for_approval
):
    assert _cancel(admin_client, waiting_for_approval["id"]) == 200
    [payment] = stripe_stub.payments.values()
    assert payment["status"] == "canceled"


def test_charging_again_closes_the_charge_that_failed(
    admin_client, stripe_stub, waiting_for_approval
):
    """The seller could still approve the first charge from a page they left open."""
    gift_id = waiting_for_approval["id"]
    assert _set_status(admin_client, gift_id, "ordered") == 200
    assert _set_status(admin_client, gift_id, "ready") == 200
    stripe_stub.next_charge = "succeeded"
    _charge(admin_client, gift_id)
    assert [p["status"] for p in stripe_stub.payments.values()] == ["canceled", "succeeded"]


def test_charging_again_finds_the_approval_that_just_went_through(
    admin_client, stripe_stub, waiting_for_approval
):
    gift_id = waiting_for_approval["id"]
    _set_status(admin_client, gift_id, "ordered")
    _set_status(admin_client, gift_id, "ready")
    [payment] = stripe_stub.payments.values()
    payment["status"] = "succeeded"
    _charge(admin_client, gift_id)
    assert _state(admin_client, gift_id) == ("queued", "paid")
    assert stripe_stub.charged == [100]


# --- Canceled gifts and missing cards --------------------------------------


def test_money_for_a_canceled_gift_is_logged_once(
    auth_client, admin_client, stripe_stub, waiting_for_approval, caplog, monkeypatch
):
    gift = waiting_for_approval
    [payment] = stripe_stub.payments.values()
    _edit(gift["id"], status="canceled")
    payment["status"] = "succeeded"

    for _ in range(2):
        send_stripe_event(auth_client, monkeypatch, "payment_intent.succeeded", payment)

    assert _state(admin_client, gift["id"])[0] == "canceled"
    assert caplog.text.count("Refund needed") == 1


def test_payments_we_did_not_start_are_ignored(
    auth_client, admin_client, prospect_id, stripe_stub, monkeypatch
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    metadata = {"gift_order_id": str(gift["id"]), "charge_key": "k"}
    ours = {"id": "pi_x", "status": "succeeded", "customer": "cus_test_123", "metadata": metadata}
    for other in (
        {**ours, "customer": "cus_someone_else"},
        {**ours, "metadata": {"gift_order_id": str(gift["id"])}},
        {**ours, "metadata": {}},
    ):
        send_stripe_event(auth_client, monkeypatch, "payment_intent.succeeded", other)
    assert _state(admin_client, gift["id"]) == ("ready", "pending")


def test_a_card_removed_in_profile_is_asked_for_when_we_charge(
    auth_client, admin_client, prospect_id, stripe_stub
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    auth_client.delete("/auth/me/card")

    charged = _charge(admin_client, gift["id"])

    assert (charged["status"], charged["card_problem"]) == ("needs_card", "removed")
    assert stripe_stub.payments == {}
    _use_another_card(auth_client, stripe_stub, gift["id"])
    assert _charge(admin_client, gift["id"])["payment_status"] == "paid"


def test_a_card_gone_at_stripe_is_not_charged(
    auth_client, admin_client, prospect_id, stripe_stub
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    stripe_stub.payment_methods.clear()
    charged = _charge(admin_client, gift["id"])
    assert (charged["status"], charged["card_problem"]) == ("needs_card", "removed")
    assert stripe_stub.payments == {}


def test_a_card_we_cannot_check_is_not_charged(
    auth_client, admin_client, prospect_id, stripe_stub, monkeypatch
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)

    def down(*_args, **_kwargs):
        raise stripe.error.APIConnectionError("Down.")

    monkeypatch.setattr(stripe.PaymentMethod, "retrieve", staticmethod(down))
    _charge(admin_client, gift["id"], expect=502)
    assert _state(admin_client, gift["id"]) == ("ready", "pending")
    assert stripe_stub.payments == {}


def test_a_card_used_once_is_deleted_after_its_gift_is_paid(
    auth_client, admin_client, prospect_id, stripe_stub
):
    created = create_order(auth_client, prospect_id)
    setup_intent_id = new_card(auth_client, stripe_stub)
    place_order(auth_client, stripe_stub, created["review_url"], setup_intent_id=setup_intent_id)
    assert len(stripe_stub.payment_methods) == 1

    # The page still names the card that was charged.
    assert _charge(admin_client, created["id"])["card_label"] == "Visa ending in 4242"
    assert stripe_stub.payment_methods == {}


def test_nobody_can_fix_or_approve_another_sellers_order(
    make_client, stripe_stub, waiting_for_approval
):
    gift_id = waiting_for_approval["id"]
    stranger = make_client()
    signup(stranger, "stranger@example.com")
    save_card(stranger, stripe_stub)
    assert stranger.post(f"/reviews/{gift_id}/card", json={"total_cents": 100}).status_code == 404
    assert stranger.post(f"/gift-orders/{gift_id}/approval").status_code == 404
    assert stranger.post(f"/gift-orders/{gift_id}/approval/check").status_code == 404


def test_a_gift_paid_for_before_saved_cards_is_not_charged_again(
    auth_client, admin_client, client, prospect_id, stripe_stub, outbox
):
    gift = order_with_unknown_address(auth_client, stripe_stub, prospect_id)
    _edit(gift["id"], payment_status="paid")
    outbox.clear()
    client.post(f"/public/redeem/{gift['redeem_code']}", json=ADDRESS)

    assert _state(admin_client, gift["id"]) == ("queued", "paid")
    assert "Payment_status: paid" in outbox[-1]["text"]
    _charge(admin_client, gift["id"])
    assert stripe_stub.payments == {}
