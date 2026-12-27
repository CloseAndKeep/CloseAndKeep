"""When cards are charged: only when our team presses Charge card, one gift at a time."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import stripe

from conftest import (
    create_order,
    create_prospect,
    make_order_payload,
    order_with_unknown_address,
    place_order,
    save_card,
    send_stripe_event,
    signup,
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


def _state(admin, gift_id: int) -> tuple[str, str]:
    gift = admin.get(f"/admin/gift-orders/{gift_id}").json()
    return gift["status"], gift["payment_status"]


def _run_job(client) -> dict:
    resp = client.post("/internal/jobs/payments")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _edit(gift_id: int, **values) -> None:
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        gift = db.get(GiftOrderModel, gift_id)
        for name, value in values.items():
            setattr(gift, name, value)
        db.commit()


def _review_path(gift: dict) -> str:
    return f"/reviews/{gift['review_url'].rsplit('/', 1)[1]}"


def _use_another_card(client, stripe_stub, gift_id: int, expect: int = 200, **choices) -> dict:
    path = _review_path(client.get(f"/gift-orders/{gift_id}").json())
    form = client.post(f"{path}/card-setup").json()
    setup_intent_id = stripe_stub.finish_card_form(form["client_secret"], last4="1111")
    resp = client.post(
        f"{path}/card",
        json={
            "setup_intent_id": setup_intent_id,
            "agreement": client.get(path).json()["new_card_agreement"] or "",
            **choices,
        },
    )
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
        f"Ready to fulfill: order #{gift['id']}, 4 cookies for Dana Buyer"
    ]
    assert f"/admin/orders/{gift['id']}" in emails[0]["text"]
    assert "isn't charged yet" in emails[0]["text"]


def test_receiving_an_address_does_not_charge_and_tells_the_team_once(
    auth_client, client, admin_client, prospect_id, stripe_stub, outbox
):
    gift = order_with_unknown_address(auth_client, stripe_stub, prospect_id)
    assert _team(outbox) == []

    for _ in range(2):
        client.post(f"/public/redeem/{gift['redeem_code']}", json=ADDRESS)
    _run_job(client)

    assert stripe_stub.payments == {}
    assert _state(admin_client, gift["id"]) == ("ready", "pending")
    assert len(_team(outbox)) == 1


def test_adding_or_replacing_a_card_does_not_charge(auth_client, prospect_id, stripe_stub):
    _ready_gift(auth_client, stripe_stub, prospect_id)
    save_card(auth_client, stripe_stub, last4="1111")
    assert stripe_stub.payments == {}


def test_the_payments_job_never_charges(auth_client, prospect_id, stripe_stub):
    _ready_gift(auth_client, stripe_stub, prospect_id)
    _run_job(auth_client)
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
    assert charged["charged_card"] == "Visa ending in 4242"
    assert charged["paid_at"]
    [payment] = stripe_stub.payments.values()
    assert (payment["amount"], payment["currency"], payment["off_session"]) == (100, "usd", True)
    assert payment["statement_descriptor_suffix"] == f"ORDER {gift['id']}"
    assert _to(outbox, "seller@example.com") == [f"Receipt — order #{gift['id']}, $1.00"]
    assert _set_status(admin_client, gift["id"], "ordered") == 200


def test_an_unpaid_gift_cannot_be_marked_ordered(
    auth_client, admin_client, prospect_id, stripe_stub
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    assert _set_status(admin_client, gift["id"], "ordered") == 400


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

    def slow_create(**params):
        # The teammate presses while Stripe is still working on the first press.
        meanwhile = _charge(admin_client, gift["id"])
        assert meanwhile["payment_status"] == "charging"
        assert _set_status(admin_client, gift["id"], "canceled") == 409
        assert _set_status(admin_client, gift["id"], "ordered") == 400
        return create(**params)

    monkeypatch.setattr(stripe.PaymentIntent, "create", staticmethod(slow_create))
    _charge(admin_client, gift["id"])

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
    assert _set_status(admin_client, gift["id"], "ordered") == 400
    assert _set_status(admin_client, gift["id"], "canceled") == 409

    _edit(gift["id"], charging_since=datetime.now(UTC) - timedelta(minutes=3))
    assert _run_job(auth_client)["charges_checked"] == 1

    assert _state(admin_client, gift["id"]) == ("queued", "paid")
    assert stripe_stub.charged == [100]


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


def test_the_team_hears_when_a_lost_charge_is_found(
    auth_client, admin_client, prospect_id, stripe_stub, outbox
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    stripe_stub.next_charge = "lost"
    _charge(admin_client, gift["id"])
    outbox.clear()
    _edit(gift["id"], charging_since=datetime.now(UTC) - timedelta(minutes=3))
    _run_job(auth_client)
    assert _state(admin_client, gift["id"]) == ("queued", "paid")
    assert len(_team(outbox)) == 1
    _run_job(auth_client)
    assert len(_team(outbox)) == 1


def test_a_charge_stripe_never_got_can_be_tried_again(
    auth_client, admin_client, prospect_id, stripe_stub
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    stripe_stub.next_charge = stripe.error.APIConnectionError("No route.")
    _charge(admin_client, gift["id"])

    # Too early to be sure that nothing was charged.
    _edit(gift["id"], charging_since=datetime.now(UTC) - timedelta(minutes=5))
    _run_job(auth_client)
    assert _state(admin_client, gift["id"]) == ("ready", "charging")

    _edit(gift["id"], charging_since=datetime.now(UTC) - timedelta(minutes=11))
    _run_job(auth_client)
    assert _state(admin_client, gift["id"]) == ("ready", "pending")

    stripe_stub.next_charge = "succeeded"
    _charge(admin_client, gift["id"])
    assert stripe_stub.charged == [100]


def test_a_request_stripe_refuses_leaves_the_gift_ready(
    auth_client, admin_client, prospect_id, stripe_stub
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    stripe_stub.next_charge = stripe.error.InvalidRequestError("Bad amount.", param="amount")
    assert "Nothing was charged" in _charge(admin_client, gift["id"], expect=502)["detail"]
    assert _state(admin_client, gift["id"]) == ("ready", "pending")


# --- Declined --------------------------------------------------------------


def test_a_decline_stops_that_gift_only_and_emails_the_seller_once(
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
    assert _set_status(admin_client, gifts[0], "ordered") == 400
    _charge(admin_client, gifts[0], expect=409)
    assert stripe_stub.charged == [100]
    assert _to(outbox, "seller@example.com") == [
        "Your card was declined — gift for Buyer 0",
        f"Receipt — order #{gifts[2]}, $1.00",
    ]
    review_url = auth_client.get(f"/gift-orders/{gifts[0]}").json()["review_url"]
    assert review_url in outbox[0]["text"]


def test_a_decline_days_later_is_emailed_too(auth_client, admin_client, stripe_stub, outbox):
    gifts = _five_ready_gifts(auth_client, stripe_stub)
    stripe_stub.next_charge = "declined"
    _charge(admin_client, gifts[0])
    _edit(gifts[0], card_problem_emailed_at=datetime.now(UTC) - timedelta(days=6))
    outbox.clear()
    _charge(admin_client, gifts[1])
    assert _to(outbox, "seller@example.com") == ["Your card was declined — gift for Buyer 1"]


def test_a_card_email_that_fails_is_sent_later(
    auth_client, admin_client, prospect_id, stripe_stub, outbox, monkeypatch
):
    import resend

    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    stripe_stub.next_charge = "declined"
    outbox.clear()
    with monkeypatch.context() as broken:
        broken.setattr(resend.Emails, "send", staticmethod(lambda _payload: 1 / 0))
        _charge(admin_client, gift["id"])
    assert outbox == []
    for _ in range(2):
        _run_job(auth_client)
    assert len(_to(outbox, "seller@example.com")) == 1


def test_changing_the_card_stops_if_a_charge_starts_meanwhile(
    auth_client, admin_client, stripe_stub, monkeypatch
):
    gifts = _five_ready_gifts(auth_client, stripe_stub)
    stripe_stub.next_charge = "approval"
    _charge(admin_client, gifts[0])
    close = stripe_stub._payment_cancel

    def charge_starts(payment_id, **kwargs):
        _edit(gifts[1], payment_status="charging", charging_since=datetime.now(UTC))
        return close(payment_id, **kwargs)

    monkeypatch.setattr(stripe.PaymentIntent, "cancel", staticmethod(charge_starts))
    _use_another_card(auth_client, stripe_stub, gifts[0], expect=409)


def test_a_gift_fixed_while_the_job_runs_is_not_canceled(
    auth_client, admin_client, stripe_stub, monkeypatch
):
    from app import charges

    gifts = _five_ready_gifts(auth_client, stripe_stub)
    stripe_stub.next_charge = "declined"
    _charge(admin_client, gifts[0])
    _edit(gifts[0], card_problem_at=datetime.now(UTC) - timedelta(days=8))

    def seller_fixes_it(gift, _db):
        _edit(gift.id, status="ready")

    monkeypatch.setattr(charges, "_stop_waiting_for_approval", seller_fixes_it)
    _run_job(auth_client)
    assert _state(admin_client, gifts[0]) == ("ready", "pending")


def test_another_card_puts_gifts_back_to_ready_without_charging(
    auth_client, admin_client, stripe_stub, outbox
):
    gifts = _five_ready_gifts(auth_client, stripe_stub)
    stripe_stub.next_charge = "declined"
    _charge(admin_client, gifts[0])
    _charge(admin_client, gifts[1])
    stripe_stub.next_charge = "succeeded"
    _charge(admin_client, gifts[2])
    outbox.clear()

    review = auth_client.get(
        _review_path(auth_client.get(f"/gift-orders/{gifts[0]}").json())
    ).json()
    assert review["state"] == "needs_card"
    # Four of the five gifts aren't paid yet.
    assert "up to $4.00" in review["new_card_agreement"]

    fixed = _use_another_card(auth_client, stripe_stub, gifts[0])

    assert (fixed["state"], fixed["card_label"]) == ("placed", "Visa ending in 1111")
    assert stripe_stub.charged == [100]
    assert _state(admin_client, gifts[0]) == ("ready", "pending")
    # The team was told not to order these two, so it hears they are ready again.
    assert len(_team(outbox)) == 2

    paid = _charge(admin_client, gifts[0])
    assert paid["charged_card"] == "Visa ending in 1111"
    # One gift, charged once, whatever happened before.
    assert stripe_stub.charged == [100, 100]
    # The seller's saved card is unchanged.
    assert auth_client.get("/auth/me/card").json()["label"] == "Visa ending in 4242"


def test_a_changed_card_is_recorded_word_for_word(
    auth_client, admin_client, prospect_id, stripe_stub
):
    from app.db import SessionLocal
    from app.models import PaymentAgreementModel

    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    stripe_stub.next_charge = "declined"
    _charge(admin_client, gift["id"])
    path = _review_path(auth_client.get(f"/gift-orders/{gift['id']}").json())
    shown = auth_client.get(path).json()["new_card_agreement"]
    _use_another_card(auth_client, stripe_stub, gift["id"])

    with SessionLocal() as db:
        agreed = db.query(PaymentAgreementModel).filter_by(kind="change_card").one()
        assert (agreed.text, agreed.amount_cents, agreed.card_last4) == (shown, 100, "1111")


def test_a_decline_not_fixed_in_seven_days_cancels_the_gift(
    auth_client, admin_client, prospect_id, stripe_stub
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    stripe_stub.next_charge = "declined"
    _charge(admin_client, gift["id"])

    _edit(gift["id"], card_problem_at=datetime.now(UTC) - timedelta(days=6))
    assert _run_job(auth_client)["canceled_without_new_card"] == 0
    _edit(gift["id"], card_problem_at=datetime.now(UTC) - timedelta(days=7, minutes=1))
    assert _run_job(auth_client)["canceled_without_new_card"] == 1

    assert _state(admin_client, gift["id"])[0] == "canceled"
    _charge(admin_client, gift["id"], expect=409)
    assert stripe_stub.charged == []


# --- The bank wants the seller to approve ----------------------------------


@pytest.fixture
def waiting_for_approval(auth_client, admin_client, prospect_id, stripe_stub, outbox) -> dict:
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    stripe_stub.next_charge = "approval"
    _charge(admin_client, gift["id"])
    stripe_stub.next_charge = "succeeded"
    return auth_client.get(f"/gift-orders/{gift['id']}").json()


def test_the_seller_approves_the_charge_already_started(
    auth_client, admin_client, stripe_stub, waiting_for_approval, outbox
):
    gift = waiting_for_approval
    assert gift["card_problem"] == "approval"
    assert _to(outbox, "seller@example.com")[-1].startswith("Your bank needs you to approve")
    outbox.clear()
    path = f"{_review_path(gift)}/gifts/{gift['id']}/approval"

    [payment] = stripe_stub.payments.values()
    assert auth_client.post(path).json()["client_secret"] == payment["client_secret"]
    assert auth_client.post(f"{path}/check").json()["state"] == "needs_card"

    payment["status"] = "succeeded"  # The seller finishes their bank's step.
    assert auth_client.post(f"{path}/check").json()["state"] == "placed"

    assert _state(admin_client, gift["id"]) == ("queued", "paid")
    assert len(stripe_stub.payments) == 1
    [team_email] = [email for email in outbox if "team@example.com" in email["to"]]
    assert "already paid, so don't charge it again" in team_email["text"]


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
    assert _set_status(admin_client, waiting_for_approval["id"], "canceled") == 200
    [payment] = stripe_stub.payments.values()
    assert payment["status"] == "canceled"


# --- Canceled gifts and missing cards --------------------------------------


def test_money_for_a_canceled_gift_alerts_the_team_once(
    auth_client, admin_client, stripe_stub, waiting_for_approval, outbox, monkeypatch
):
    gift = waiting_for_approval
    [payment] = stripe_stub.payments.values()
    _edit(gift["id"], status="canceled")
    payment["status"] = "succeeded"
    outbox.clear()

    for _ in range(2):
        send_stripe_event(auth_client, monkeypatch, "payment_intent.succeeded", payment)

    assert _state(admin_client, gift["id"])[0] == "canceled"
    assert len(outbox) == 1
    assert "Refund needed" in outbox[0]["subject"]


def test_a_refund_alert_that_fails_is_sent_when_stripe_tells_us_again(
    auth_client, admin_client, stripe_stub, waiting_for_approval, outbox, monkeypatch
):
    import resend

    gift = waiting_for_approval
    [payment] = stripe_stub.payments.values()
    _edit(gift["id"], status="canceled")
    payment["status"] = "succeeded"
    outbox.clear()
    event = ("payment_intent.succeeded", payment)
    with monkeypatch.context() as broken:
        broken.setattr(resend.Emails, "send", staticmethod(lambda _payload: 1 / 0))
        send_stripe_event(auth_client, monkeypatch, *event, expect=503)
    send_stripe_event(auth_client, monkeypatch, *event)
    assert ["Refund needed" in subject for subject in _team(outbox)] == [True]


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


def test_removing_the_card_in_profile_asks_the_seller_for_another(
    auth_client, admin_client, prospect_id, stripe_stub, outbox
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    outbox.clear()
    auth_client.delete("/auth/me/card")
    for _ in range(2):
        _run_job(auth_client)

    assert _state(admin_client, gift["id"]) == ("needs_card", "pending")
    assert _to(outbox, "seller@example.com") == ["Your order needs a card — gift for Dana Buyer"]


@pytest.mark.parametrize("change", ["removed", "new brand"])
def test_a_card_gone_or_changed_at_stripe_is_not_charged(
    auth_client, admin_client, prospect_id, stripe_stub, change
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    if change == "removed":
        stripe_stub.payment_methods.clear()
    else:
        stripe_stub.payment_methods["pm_1"]["card"]["brand"] = "mastercard"

    charged = _charge(admin_client, gift["id"])

    assert (charged["status"], charged["card_problem"]) == ("needs_card", "removed")
    assert stripe_stub.payments == {}
    assert auth_client.get("/auth/me/card").json()["label"] is None


def test_a_card_used_once_is_deleted_after_its_gift_is_paid(
    auth_client, admin_client, prospect_id, stripe_stub
):
    created = create_order(auth_client, prospect_id)
    path = _review_path(created)
    form = auth_client.post(f"{path}/card-setup").json()
    place_order(
        auth_client,
        stripe_stub,
        created["review_url"],
        setup_intent_id=stripe_stub.finish_card_form(form["client_secret"]),
    )
    _run_job(auth_client)
    assert len(stripe_stub.payment_methods) == 1

    _charge(admin_client, created["id"])
    _run_job(auth_client)
    assert stripe_stub.payment_methods == {}


def test_nobody_can_fix_or_approve_another_sellers_order(
    make_client, stripe_stub, waiting_for_approval
):
    gift = waiting_for_approval
    stranger = make_client()
    signup(stranger, "stranger@example.com")
    save_card(stranger, stripe_stub)
    path = _review_path(gift)
    assert stranger.post(f"{path}/card", json={"agreement": ""}).status_code == 404
    assert stranger.post(f"{path}/gifts/{gift['id']}/approval").status_code == 404
    assert stranger.post(f"{path}/gifts/{gift['id']}/approval/check").status_code == 404


def test_a_gift_from_another_order_cannot_be_approved_through_this_one(
    make_client, stripe_stub, waiting_for_approval
):
    stranger = make_client()
    signup(stranger, "stranger@example.com")
    prospect = create_prospect(stranger, email="other@example.com")
    own = stranger.post("/gift-orders", json=make_order_payload(prospect["id"])).json()
    url = f"{_review_path(own)}/gifts/{waiting_for_approval['id']}/approval"
    assert stranger.post(url).status_code == 404


def test_a_gift_paid_for_before_saved_cards_is_not_charged_again(
    auth_client, admin_client, client, prospect_id, stripe_stub, outbox
):
    gift = order_with_unknown_address(auth_client, stripe_stub, prospect_id)
    _edit(gift["id"], payment_status="paid")
    outbox.clear()
    client.post(f"/public/redeem/{gift['redeem_code']}", json=ADDRESS)

    assert _state(admin_client, gift["id"]) == ("queued", "paid")
    assert "already paid" in outbox[-1]["text"]
    _charge(admin_client, gift["id"])
    assert stripe_stub.payments == {}
