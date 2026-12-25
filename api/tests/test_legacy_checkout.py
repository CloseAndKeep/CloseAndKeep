"""Checkout Sessions created before the saved-card release (only gift_order_ids metadata)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import stripe
from conftest import create_order
from test_saved_card import _card_on_file, _post_event, _row


@pytest.fixture
def ops_emails(monkeypatch) -> list[dict]:
    import app.stripe_payments as sp

    sent: list[dict] = []
    def send(**kw) -> bool:
        sent.append(kw)
        return True

    monkeypatch.setattr(sp, "send_ops_legacy_checkout_completed", send)
    return sent


def _legacy_session(order: dict, status: str = "complete") -> dict:
    """A hold Checkout as the previous release created it."""
    row = _row(order["id"])
    return {
        "id": "cs_test_created",
        "status": status,
        "mode": "payment",
        "url": "https://checkout.stripe.test/pay/cs_test_created" if status == "open" else None,
        "customer": "cus_test_123",
        "metadata": {
            "gift_order_id": str(order["id"]),
            "gift_order_ids": str(order["id"]),
            "user_id": str(row.owner_user_id),
            "defer_capture": "true",
        },
        # Manual capture: Checkout reports unpaid until the payment is captured.
        "payment_status": "unpaid",
        "payment_intent": {"id": "pi_test_legacy", "payment_method": None},
        "amount_total": 100,
        "currency": "usd",
    }


def test_completed_legacy_checkout_emails_ops_once_and_marks_nothing_paid(
    auth_client, prospect_id, stripe_stub, mail, ops_emails, monkeypatch
):
    order = create_order(auth_client, prospect_id)
    stripe_stub.retrieved_session = _legacy_session(order)

    _post_event(
        auth_client,
        monkeypatch,
        {"type": "checkout.session.completed", "data": {"object": {"id": "cs_test_created"}}},
    )
    landing = auth_client.post("/billing/checkout-sessions/cs_test_created/fulfill")
    fetched = auth_client.get(f"/gift-orders/{order['id']}")

    assert landing.status_code == 200, landing.text
    assert landing.json() == {"charged": False}
    assert fetched.status_code == 200
    assert _row(order["id"]).payment_status == "pending"
    assert mail["receipt"] == []
    assert ops_emails == [
        {
            "session_id": "cs_test_created",
            "payment_intent_id": "pi_test_legacy",
            "gift_order_ids": [order["id"]],
            "amount_total": 100,
            "currency": "usd",
            "payment_status": "unpaid",
        }
    ]


def test_truncated_legacy_order_ids_still_email_ops(
    auth_client, admin_client, prospect_id, stripe_stub, mail, ops_emails, monkeypatch
):
    """The old code cut long id lists to 497 characters plus "..."."""
    order = create_order(auth_client, prospect_id)
    session = _legacy_session(order)
    session["metadata"]["gift_order_ids"] = f"{order['id']},9999,10..."
    stripe_stub.retrieved_session = session

    _post_event(
        auth_client,
        monkeypatch,
        {"type": "checkout.session.completed", "data": {"object": {"id": "cs_test_created"}}},
    )
    responses = [
        auth_client.get(f"/gift-orders/{order['id']}"),
        auth_client.post(f"/gift-orders/{order['id']}/checkout"),
        admin_client.patch(f"/admin/gift-orders/{order['id']}", json={"status": "canceled"}),
    ]

    assert [r.status_code for r in responses] == [200, 409, 200]
    assert [sent["gift_order_ids"] for sent in ops_emails] == [[order["id"], 9999]]


def test_failed_ops_email_is_retried_on_the_next_delivery(
    auth_client, prospect_id, stripe_stub, mail, monkeypatch
):
    import app.stripe_payments as sp

    order = create_order(auth_client, prospect_id)
    stripe_stub.retrieved_session = _legacy_session(order)
    results = iter([False, True])
    attempts: list[str] = []

    def send(**kw) -> bool:
        attempts.append(kw["session_id"])
        return next(results, True)

    monkeypatch.setattr(sp, "send_ops_legacy_checkout_completed", send)
    event = {"type": "checkout.session.completed", "data": {"object": {"id": "cs_test_created"}}}

    for _ in range(3):
        _post_event(auth_client, monkeypatch, event)

    # The first send failed, the second went out, the third delivery sends nothing.
    assert attempts == ["cs_test_created", "cs_test_created"]


def test_card_saved_from_profile_is_not_a_legacy_checkout(
    auth_client, stripe_stub, mail, ops_emails, monkeypatch
):
    """The setup endpoint's session names only user_id: it saves the card as usual."""
    assert auth_client.post("/auth/me/payment-method/setup").status_code == 200
    stripe_stub.complete_session("setup")

    landing = auth_client.post("/billing/checkout-sessions/cs_test_created/fulfill")
    _post_event(
        auth_client,
        monkeypatch,
        {"type": "checkout.session.completed", "data": {"object": {"id": "cs_test_created"}}},
    )

    assert landing.status_code == 200, landing.text
    assert landing.json() == {"charged": False}
    assert _card_on_file() == "pm_test_new"
    assert ops_emails == []


def test_legacy_checkout_payment_failure_emails_ops(
    auth_client, prospect_id, stripe_stub, mail, ops_emails, monkeypatch
):
    order = create_order(auth_client, prospect_id)
    stripe_stub.retrieved_session = {**_legacy_session(order), "payment_intent": "pi_test_legacy"}

    event = {"type": "checkout.session.async_payment_failed", "data": {"object": {"id": "cs_test_created"}}}
    _post_event(auth_client, monkeypatch, event)
    _post_event(auth_client, monkeypatch, event)

    assert [sent["payment_intent_id"] for sent in ops_emails] == ["pi_test_legacy"]
    assert mail["payment_needed"] == []


def test_order_in_a_completed_legacy_checkout_is_not_paid_again(
    auth_client, admin_client, prospect_id, stripe_stub, mail, ops_emails
):
    order = create_order(auth_client, prospect_id)
    stripe_stub.retrieved_session = _legacy_session(order)
    created = len(stripe_stub.session_create_calls)

    pay = auth_client.post(f"/gift-orders/{order['id']}/checkout")

    assert pay.status_code == 409
    assert pay.json()["detail"] == (
        "This order was already paid in an earlier checkout. We're confirming that payment, "
        "so you don't need to pay again."
    )
    assert len(stripe_stub.session_create_calls) == created
    assert len(ops_emails) == 1
    # A cancel goes ahead; ops refunds from the email.
    resp = admin_client.patch(f"/admin/gift-orders/{order['id']}", json={"status": "canceled"})
    assert resp.status_code == 200, resp.text
    assert len(ops_emails) == 1


def test_open_legacy_checkout_is_replaced_not_reused(
    auth_client, prospect_id, stripe_stub, mail, ops_emails
):
    order = create_order(auth_client, prospect_id)
    stripe_stub.retrieved_session = _legacy_session(order, status="open")
    created = len(stripe_stub.session_create_calls)

    pay = auth_client.post(f"/gift-orders/{order['id']}/checkout")

    assert pay.status_code == 200, pay.text
    assert stripe_stub.session_expire_calls == ["cs_test_created"]
    assert len(stripe_stub.session_create_calls) == created + 1
    assert stripe_stub.session_create_calls[-1]["metadata"]["line_item_order_ids"] == str(order["id"])
    assert ops_emails == []


# --- The one-off script -------------------------------------------------------------------


@pytest.fixture
def open_sessions(monkeypatch, stripe_stub):
    sessions = [
        {"id": "cs_legacy", "metadata": {"gift_order_ids": "1", "user_id": "1"}},
        {"id": "cs_legacy_setup", "metadata": {"purpose": "save_payment_method", "user_id": "1"}},
        {"id": "cs_current", "metadata": {"line_item_order_ids": "2", "user_id": "1"}},
        {"id": "cs_current_setup", "metadata": {"waiting_order_ids": "3", "user_id": "1"}},
        # The Profile card setup today: only user_id.
        {"id": "cs_profile_setup", "metadata": {"user_id": "1"}},
        {"id": "cs_not_ours", "metadata": {}},
    ]
    calls = SimpleNamespace(listed=[], expired=[])

    def session_list(**params):
        calls.listed.append(params)
        return SimpleNamespace(auto_paging_iter=lambda: iter(sessions))

    def session_expire(session_id, **_kwargs):
        calls.expired.append(session_id)
        return {"id": session_id, "status": "expired"}

    monkeypatch.setattr(stripe.checkout.Session, "list", staticmethod(session_list))
    monkeypatch.setattr(stripe.checkout.Session, "expire", staticmethod(session_expire))
    return calls


def test_script_dry_run_lists_legacy_sessions_without_expiring(open_sessions, capsys):
    from app.jobs.expire_legacy_checkout_sessions import main

    main([])

    assert open_sessions.listed == [{"status": "open", "limit": 100}]
    assert open_sessions.expired == []
    out = capsys.readouterr().out
    assert "Would expire cs_legacy\n" in out and "Would expire cs_legacy_setup\n" in out
    for current in ("cs_current", "cs_profile_setup", "cs_not_ours"):
        assert current not in out


def test_script_apply_expires_only_legacy_sessions(open_sessions):
    from app.jobs.expire_legacy_checkout_sessions import expire_legacy_checkout_sessions

    result = expire_legacy_checkout_sessions(apply=True)

    assert open_sessions.expired == ["cs_legacy", "cs_legacy_setup"]
    assert result == {
        "legacy": ["cs_legacy", "cs_legacy_setup"],
        "expired": ["cs_legacy", "cs_legacy_setup"],
    }


def test_script_skips_a_session_completed_meanwhile(open_sessions, monkeypatch):
    from app.jobs.expire_legacy_checkout_sessions import expire_legacy_checkout_sessions

    def expire(session_id, **_kwargs):
        raise stripe.error.InvalidRequestError("Only open sessions can be expired.", param=None)

    monkeypatch.setattr(stripe.checkout.Session, "expire", staticmethod(expire))

    result = expire_legacy_checkout_sessions(apply=True)

    assert result["expired"] == []
