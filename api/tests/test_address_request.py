"""Recipient address-request flow: email link or redeem code → address or decline."""

from __future__ import annotations

from conftest import make_order_payload


def _request_payload(prospect_id: int, **overrides) -> dict:
    payload = {
        "prospect_id": prospect_id,
        "recipient_name": "Dana Buyer",
        "note": "Thanks for the great meeting!",
        "request_recipient_address": True,
        "recipient_email": "dana@example.com",
    }
    payload.update(overrides)
    return payload


def _token_for(order_id: int) -> str:
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        return db.get(GiftOrderModel, order_id).address_request_token


def _send_address_request(order_id: int) -> None:
    import app.stripe_payments as sp
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        sp.send_address_request_for_order(db.get(GiftOrderModel, order_id), db)


def test_request_address_creates_unpaid_order_without_checkout(
    auth_client, prospect_id, stripe_stub
):
    resp = auth_client.post("/gift-orders", json=_request_payload(prospect_id))
    assert resp.status_code == 201, resp.text
    order = resp.json()

    assert order["status"] == "no_address"
    assert order["payment_status"] == "pending"
    assert order["shipping_address"] is None
    assert order["recipient_email"] == "dana@example.com"
    assert order["checkout_url"] is None
    assert stripe_stub.session_create_calls == []


def test_address_request_email_has_links_and_sender(
    auth_client, prospect_id, stripe_stub, monkeypatch
):
    recipient_mail: dict = {}
    import app.stripe_payments as sp

    monkeypatch.setattr(
        sp, "send_recipient_address_request", lambda **kw: recipient_mail.update(kw)
    )

    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    assert order["redeem_code"]
    assert order["redeem_code"].startswith("CK-")
    _send_address_request(order["id"])

    assert recipient_mail["recipient_email"] == "dana@example.com"
    assert "/ship/" in recipient_mail["address_form_url"]
    assert recipient_mail["redeem_code"] == order["redeem_code"]
    assert "/redeem" in recipient_mail["redeem_url"]
    assert recipient_mail["sender_name"] == "Test Seller"
    assert recipient_mail["sender_company"] == "CloseAndKeep Test"
    assert recipient_mail["gift_label"]
    assert recipient_mail.get("sender_avatar_data") in (None, b"")


def test_address_request_email_includes_buyer_avatar(
    auth_client, prospect_id, stripe_stub, monkeypatch
):
    from app.db import SessionLocal
    from app.models import UserModel

    tiny_png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00"
        b"\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    me = auth_client.get("/auth/me").json()
    with SessionLocal() as db:
        user = db.get(UserModel, me["user_id"])
        user.avatar_data = tiny_png
        user.avatar_content_type = "image/png"
        db.add(user)
        db.commit()

    recipient_mail: dict = {}
    import app.stripe_payments as sp

    monkeypatch.setattr(
        sp, "send_recipient_address_request", lambda **kw: recipient_mail.update(kw)
    )

    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    _send_address_request(order["id"])

    assert recipient_mail["sender_avatar_data"] == tiny_png
    assert recipient_mail["sender_avatar_content_type"] == "image/png"


def test_request_address_without_email_skips_send_but_mints_redeem_code(
    auth_client, prospect_id, stripe_stub, monkeypatch
):
    recipient_mail: dict = {}
    import app.stripe_payments as sp

    monkeypatch.setattr(
        sp, "send_recipient_address_request", lambda **kw: recipient_mail.update(kw)
    )

    payload = _request_payload(prospect_id)
    del payload["recipient_email"]
    resp = auth_client.post("/gift-orders", json=payload)
    assert resp.status_code == 201, resp.text
    order = resp.json()
    assert order["recipient_email"] is None
    assert order["redeem_code"]
    assert order["status"] == "no_address"

    _send_address_request(order["id"])
    assert recipient_mail == {}
    refreshed = auth_client.get(f"/gift-orders/{order['id']}").json()
    assert refreshed["redeem_code"] == order["redeem_code"]


def test_normal_order_still_requires_shipping_address(auth_client, prospect_id, stripe_stub):
    payload = make_order_payload(prospect_id)
    del payload["shipping_address"]
    resp = auth_client.post("/gift-orders", json=payload)
    assert resp.status_code == 422


def test_no_address_order_cannot_be_checked_out(auth_client, prospect_id, stripe_stub):
    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()

    resp = auth_client.post(f"/gift-orders/{order['id']}/checkout")
    assert resp.status_code == 400
    assert "shipping address" in resp.json()["detail"].lower()
    assert stripe_stub.session_create_calls == []


def test_recipient_submit_records_address_and_waits_for_payment(
    auth_client, prospect_id, stripe_stub
):
    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    token = _token_for(order["id"])
    assert token

    submit = auth_client.post(
        f"/public/address-requests/{token}",
        json={
            "shipping_address": "456 Oak Ave\nAustin, TX 78701",
            "recipient_name": "Dana Buyer",
        },
    )
    assert submit.status_code == 200, submit.text
    assert submit.json()["already_submitted"] is True

    refreshed = auth_client.get(f"/gift-orders/{order['id']}").json()
    assert refreshed["status"] == "pending_payment"
    assert refreshed["shipping_address"] == "456 Oak Ave\nAustin, TX 78701"
    assert refreshed["payment_status"] == "pending"
    assert _token_for(order["id"]) is None


def test_admin_can_filter_no_address_orders(
    auth_client, admin_client, prospect_id, stripe_stub
):
    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()

    listed = admin_client.get("/admin/gift-orders?status=no_address")
    assert listed.status_code == 200
    ids = [row["id"] for row in listed.json()]
    assert order["id"] in ids


def test_public_get_address_request(auth_client, prospect_id, stripe_stub):
    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    token = _token_for(order["id"])

    # Public GET does not require auth.
    auth_client.post("/auth/logout")
    resp = auth_client.get(f"/public/address-requests/{token}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["recipient_name"] == "Dana Buyer"
    assert body["gift_id"] == "cookies-4"
    assert body["already_submitted"] is False


def test_public_address_request_unknown_token_404(client):
    assert client.get("/public/address-requests/not-a-real-token").status_code == 404
    assert (
        client.post(
            "/public/address-requests/not-a-real-token",
            json={"shipping_address": "123 Main"},
        ).status_code
        == 404
    )


def test_resubmit_address_is_idempotent(auth_client, prospect_id, stripe_stub):
    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    token = _token_for(order["id"])

    first = auth_client.post(
        f"/public/address-requests/{token}",
        json={"shipping_address": "456 Oak Ave"},
    )
    assert first.status_code == 200
    assert first.json()["already_submitted"] is True

    second = auth_client.post(
        f"/public/address-requests/{token}",
        json={"shipping_address": "999 Different St"},
    )
    # Token is cleared after a submit so the link cannot re-expose PII.
    assert second.status_code == 404
    refreshed = auth_client.get(f"/gift-orders/{order['id']}").json()
    assert refreshed["shipping_address"] == "456 Oak Ave"


def test_admin_cancel_clears_address_links(
    auth_client, admin_client, prospect_id, stripe_stub
):
    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    code = order["redeem_code"]

    resp = admin_client.patch(
        f"/admin/gift-orders/{order['id']}",
        json={"status": "canceled"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "canceled"
    assert _token_for(order["id"]) is None
    assert auth_client.get(f"/public/redeem/{code}").status_code == 404


def test_blank_shipping_address_on_public_submit_rejected(
    auth_client, prospect_id, stripe_stub
):
    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    token = _token_for(order["id"])

    resp = auth_client.post(
        f"/public/address-requests/{token}",
        json={"shipping_address": "   "},
    )
    assert resp.status_code == 422


def test_recipient_submit_accepts_structured_address(auth_client, prospect_id, stripe_stub):
    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    token = _token_for(order["id"])
    assert token

    submit = auth_client.post(
        f"/public/address-requests/{token}",
        json={
            "shipping_company": "Acme Corp",
            "shipping_street": "456 Oak Ave",
            "shipping_city": "Austin",
            "shipping_state": "TX",
            "shipping_postal_code": "78701",
            "recipient_name": "Dana Buyer",
        },
    )
    assert submit.status_code == 200, submit.text
    refreshed = auth_client.get(f"/gift-orders/{order['id']}").json()
    assert refreshed["shipping_company"] == "Acme Corp"
    assert refreshed["shipping_street"] == "456 Oak Ave"
    assert refreshed["shipping_city"] == "Austin"
    assert refreshed["shipping_state"] == "TX"
    assert refreshed["shipping_postal_code"] == "78701"
    assert refreshed["shipping_address"] == "Acme Corp\n456 Oak Ave\nAustin, TX 78701"
    assert refreshed["status"] == "pending_payment"


def test_public_redeem_by_code_submits_address(auth_client, prospect_id, stripe_stub):
    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    code = order["redeem_code"]

    auth_client.post("/auth/logout")
    assert auth_client.get(f"/public/redeem/{code.lower()}").status_code == 200
    resp = auth_client.post(
        f"/public/redeem/{code}",
        json={"shipping_address": "99 Redeem Lane", "recipient_name": "Dana Buyer"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["already_submitted"] is True

    assert auth_client.get(f"/public/redeem/{code}").status_code == 404


def test_public_redeem_unknown_code_404(client):
    assert client.get("/public/redeem/CK-00000").status_code == 404


def test_decline_redeem_cancels_order(auth_client, prospect_id, stripe_stub, monkeypatch):
    import app.main as main
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    declined_mail: dict = {}
    monkeypatch.setattr(
        main, "send_orderer_gift_declined", lambda **kw: declined_mail.update(kw)
    )

    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    code = order["redeem_code"]

    resp = auth_client.post(f"/public/redeem/{code}/decline")
    assert resp.status_code == 200, resp.text
    assert declined_mail["order_id"] == order["id"]

    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order["id"])
        assert row.status == "canceled"
        assert row.payment_status == "canceled"
        assert row.redeem_code is None
        assert row.address_request_token is None

    assert auth_client.get(f"/public/redeem/{code}").status_code == 404


def test_address_request_followup_after_72_hours(
    auth_client, prospect_id, stripe_stub, monkeypatch
):
    from datetime import UTC, datetime, timedelta

    import app.jobs.address_request_followups as followups
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    followup_mail: dict = {}
    monkeypatch.setattr(
        followups, "send_recipient_address_followup", lambda **kw: followup_mail.update(kw)
    )

    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()

    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order["id"])
        row.address_request_sent_at = datetime.now(UTC) - timedelta(hours=73)
        db.add(row)
        db.commit()

    result = auth_client.post("/internal/jobs/address-request-followups")
    assert result.status_code == 200, result.text
    assert result.json()["sent"] == 1
    assert followup_mail["recipient_email"] == "dana@example.com"
    assert "/ship/" in followup_mail["address_form_url"]
    assert followup_mail["redeem_code"] == order["redeem_code"]

    # Idempotent: second run must not re-send.
    followup_mail.clear()
    again = auth_client.post("/internal/jobs/address-request-followups")
    assert again.status_code == 200
    assert again.json()["sent"] == 0
    assert followup_mail == {}


def test_address_request_followup_skips_before_window(
    auth_client, prospect_id, stripe_stub, monkeypatch
):
    from datetime import UTC, datetime

    import app.jobs.address_request_followups as followups
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    followup_mail: dict = {}
    monkeypatch.setattr(
        followups, "send_recipient_address_followup", lambda **kw: followup_mail.update(kw)
    )

    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order["id"])
        row.address_request_sent_at = datetime.now(UTC)
        db.add(row)
        db.commit()

    result = auth_client.post("/internal/jobs/address-request-followups")
    assert result.status_code == 200
    assert result.json()["sent"] == 0
    assert followup_mail == {}


def test_address_request_followup_skips_expired_link(
    auth_client, prospect_id, stripe_stub, monkeypatch
):
    from datetime import UTC, datetime, timedelta

    import app.jobs.address_request_followups as followups
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    followup_mail: dict = {}
    monkeypatch.setattr(
        followups, "send_recipient_address_followup", lambda **kw: followup_mail.update(kw)
    )

    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()

    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order["id"])
        row.address_request_sent_at = datetime.now(UTC) - timedelta(hours=73)
        row.address_request_expires_at = datetime.now(UTC) - timedelta(hours=1)
        db.add(row)
        db.commit()

    result = auth_client.post("/internal/jobs/address-request-followups")
    assert result.status_code == 200
    assert result.json()["sent"] == 0
    assert followup_mail == {}


def test_expired_public_token_cancels_order(auth_client, prospect_id, stripe_stub):
    from datetime import UTC, datetime, timedelta

    from app.db import SessionLocal
    from app.models import GiftOrderModel

    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()

    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order["id"])
        token = row.address_request_token
        row.address_request_expires_at = datetime.now(UTC) - timedelta(minutes=1)
        db.add(row)
        db.commit()

    assert auth_client.get(f"/public/address-requests/{token}").status_code == 404

    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order["id"])
        assert row.status == "canceled"
        assert row.payment_status == "canceled"
        assert row.address_request_token is None

    assert auth_client.get(f"/public/address-requests/{token}").status_code == 404


def test_followups_cron_expires_link_without_emailing_recipient(
    auth_client, prospect_id, stripe_stub, monkeypatch
):
    from datetime import UTC, datetime, timedelta

    import app.jobs.address_request_followups as followups
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    followup_mail: dict = {}
    monkeypatch.setattr(
        followups, "send_recipient_address_followup", lambda **kw: followup_mail.update(kw)
    )

    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()

    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order["id"])
        row.address_request_sent_at = datetime.now(UTC) - timedelta(hours=73)
        row.address_request_expires_at = datetime.now(UTC) - timedelta(hours=1)
        db.add(row)
        db.commit()

    result = auth_client.post("/internal/jobs/address-request-followups")
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["sent"] == 0
    assert body["expired"] == 1
    assert followup_mail == {}

    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order["id"])
        assert row.status == "canceled"
        assert row.payment_status == "canceled"
        assert row.address_request_token is None


def test_seller_is_told_once_that_the_link_expired(
    auth_client, prospect_id, stripe_stub, monkeypatch
):
    from datetime import UTC, datetime, timedelta

    from app.db import SessionLocal
    from app.models import GiftOrderModel

    sent: list[dict] = []
    monkeypatch.setattr(
        "app.address_requests.send_seller_address_hold_expired", lambda **kw: sent.append(kw)
    )
    order = auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()
    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order["id"])
        row.address_request_expires_at = datetime.now(UTC) - timedelta(hours=1)
        db.commit()

    for _ in range(2):
        auth_client.post("/internal/jobs/address-request-followups")
    assert [(mail["order_id"], mail["seller_email"]) for mail in sent] == [
        (order["id"], "seller@example.com")
    ]


def test_one_order_that_fails_to_expire_does_not_stop_the_rest(
    auth_client, prospect_id, stripe_stub, monkeypatch
):
    from datetime import UTC, datetime, timedelta

    from app.address_requests import expire_address_request
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    ids = [
        auth_client.post("/gift-orders", json=_request_payload(prospect_id)).json()["id"]
        for _ in range(2)
    ]
    with SessionLocal() as db:
        for order_id in ids:
            row = db.get(GiftOrderModel, order_id)
            row.address_request_expires_at = datetime.now(UTC) - timedelta(hours=1)
        db.commit()

    def fail_first(order, db):
        if order.id == ids[0]:
            raise RuntimeError("Something broke")
        expire_address_request(order, db)

    monkeypatch.setattr("app.jobs.address_request_followups.expire_address_request", fail_first)
    result = auth_client.post("/internal/jobs/address-request-followups").json()
    assert result["expired"] == 1
    with SessionLocal() as db:
        assert [db.get(GiftOrderModel, order_id).status for order_id in ids] == [
            "no_address",
            "canceled",
        ]


def test_address_request_followup_requires_secret_in_production(client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "cron_secret", "expected-secret")

    denied = client.post("/internal/jobs/address-request-followups")
    assert denied.status_code == 401

    ok = client.post(
        "/internal/jobs/address-request-followups",
        headers={"X-Cron-Secret": "expected-secret"},
    )
    assert ok.status_code == 200
    assert ok.json()["sent"] == 0
