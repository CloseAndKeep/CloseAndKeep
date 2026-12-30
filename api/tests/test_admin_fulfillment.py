"""Admin fulfillment tests — Test.MD §8 (queue/detail, status, tracking) and §7.2."""

from __future__ import annotations

import pytest

from conftest import (
    create_order,
    create_prospect,
    mark_order_paid_db,
    order_with_unknown_address,
    place_order,
    save_card,
    signup,
)


def _paid_order(make_client):
    """Create a paid/queued order owned by a regular user; return (owner, order)."""
    owner = signup(make_client(), "owner@example.com")
    prospect = create_prospect(owner, email="p@example.com")
    order = create_order(owner, prospect["id"])
    mark_order_paid_db(order["id"])
    return owner, order


# --- §8.1 Queue and detail ---------------------------------------------------


def test_admin_sees_queued_order_with_fulfillment_fields(admin_client, make_client, stripe_stub):
    _, order = _paid_order(make_client)

    listing = admin_client.get("/admin/gift-orders", params={"status": "queued"})
    assert listing.status_code == 200
    rows = listing.json()
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == order["id"]
    assert row["recipient_name"] == order["recipient_name"]
    assert row["shipping_address"] == order["shipping_address"]
    assert row["note"] == order["note"]
    # Admin view is enriched with owner/prospect context.
    assert row["owner_email"] == "owner@example.com"
    assert "owner_name" in row
    assert "owner_company" in row
    assert "shipping_company" in row
    assert row["prospect_email"] == "p@example.com"


def test_admin_queue_includes_recipient_shipping_company(admin_client, make_client, stripe_stub):
    owner = signup(make_client(), "owner@example.com")
    prospect = create_prospect(owner, email="p@example.com")
    created = owner.post(
        "/gift-orders",
        json={
            "prospect_id": prospect["id"],
            "recipient_name": "Dana Buyer",
            "shipping_company": "Northwind Labs",
            "shipping_street": "123 Main St",
            "shipping_city": "Springfield",
            "shipping_state": "IL",
            "shipping_postal_code": "62704",
            "note": "Thanks for the great meeting!",
        },
    )
    assert created.status_code == 201, created.text
    order = created.json()
    mark_order_paid_db(order["id"])

    rows = admin_client.get("/admin/gift-orders", params={"status": "queued"}).json()
    match = next(row for row in rows if row["id"] == order["id"])
    assert match["shipping_company"] == "Northwind Labs"
    assert match["owner_company"] == "Acme Corp"


def test_admin_status_filter_excludes_other_statuses(admin_client, make_client, stripe_stub):
    _paid_order(make_client)
    assert len(admin_client.get("/admin/gift-orders", params={"status": "queued"}).json()) == 1
    assert admin_client.get("/admin/gift-orders", params={"status": "shipped"}).json() == []
    assert len(admin_client.get("/admin/gift-orders", params={"status": "all"}).json()) == 1


def test_admin_get_missing_order_returns_404(admin_client):
    assert admin_client.get("/admin/gift-orders/999999").status_code == 404


# --- §8.1 Status update + tracking -------------------------------------------


def test_admin_updates_status_and_tracking(admin_client, make_client, stripe_stub):
    owner, order = _paid_order(make_client)

    resp = admin_client.patch(
        f"/admin/gift-orders/{order['id']}",
        json={"status": "shipped", "tracking_number": "1Z999AA10123456784"},
    )
    assert resp.status_code == 200, resp.text
    updated = resp.json()
    assert updated["status"] == "shipped"
    assert updated["tracking_number"] == "1Z999AA10123456784"

    # §7.2 — the owner sees the status change on their order.
    owner_view = owner.get(f"/gift-orders/{order['id']}").json()
    assert owner_view["status"] == "shipped"
    assert owner_view["tracking_number"] == "1Z999AA10123456784"


def test_admin_rejects_invalid_status_value(admin_client, make_client, stripe_stub):
    _, order = _paid_order(make_client)
    resp = admin_client.patch(
        f"/admin/gift-orders/{order['id']}", json={"status": "teleported"}
    )
    assert resp.status_code == 422


# --- §7.2 Setting a status only changes the label ----------------------------


def _edit(order_id: int, **values) -> None:
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        order = db.get(GiftOrderModel, order_id)
        for field, value in values.items():
            setattr(order, field, value)
        db.commit()


def _url(order: dict, action: str = "") -> str:
    return f"/admin/gift-orders/{order['id']}{action}"


def _placed_order(make_client, stripe_stub) -> dict:
    owner = signup(make_client(), "owner@example.com")
    order = create_order(owner, create_prospect(owner, email="p@example.com")["id"])
    place_order(owner, stripe_stub, order["review_url"])
    return order


@pytest.mark.parametrize("payment_status", ["pending", "paid"])
def test_every_status_we_offer_works_and_does_nothing_else(
    admin_client, make_client, stripe_stub, outbox, payment_status
):
    order = _placed_order(make_client, stripe_stub)
    if payment_status == "paid":
        mark_order_paid_db(order["id"])
    outbox.clear()
    start = admin_client.get(_url(order)).json()
    for before in start["status_options"]:
        for after in start["status_options"]:
            _edit(order["id"], status=before)
            changed = admin_client.patch(_url(order), json={"status": after})
            assert changed.status_code == 200, changed.text
            # The card is only shown while an order waits to be charged.
            assert changed.json() | {"card_label": None} == start | {
                "status": after,
                "card_label": None,
            }
    assert outbox == []
    assert stripe_stub.payments == {}


def test_a_status_we_do_not_offer_is_refused(admin_client, make_client, stripe_stub):
    unpaid = _placed_order(make_client, stripe_stub)
    assert admin_client.patch(_url(unpaid), json={"status": "queued"}).status_code == 400
    mark_order_paid_db(unpaid["id"])
    assert admin_client.patch(_url(unpaid), json={"status": "ready"}).status_code == 400


def test_canceling_is_an_action_not_a_status(admin_client, make_client, stripe_stub):
    order = _placed_order(make_client, stripe_stub)
    refused = admin_client.patch(_url(order), json={"status": "canceled"})
    assert refused.status_code == 400
    assert "Cancel order" in refused.json()["detail"]
    for _ in range(2):
        canceled = admin_client.post(_url(order, "/cancel"))
        assert (canceled.status_code, canceled.json()["status"]) == (200, "canceled")


def test_canceling_a_paid_order_keeps_it_paid(admin_client, make_client, stripe_stub, outbox):
    _, order = _paid_order(make_client)
    outbox.clear()
    canceled = admin_client.post(_url(order, "/cancel")).json()
    assert (canceled["status"], canceled["payment_status"]) == ("canceled", "paid")
    assert outbox == []


def test_a_canceled_order_can_be_edited_and_reopened(admin_client, make_client, stripe_stub):
    order = _placed_order(make_client, stripe_stub)
    admin_client.post(_url(order, "/cancel"))

    edited = admin_client.patch(
        _url(order), json={**_shipping_payload(), "admin_notes": "Seller changed their mind"}
    )
    assert edited.status_code == 200, edited.text
    assert (edited.json()["status"], edited.json()["shipping_city"]) == ("canceled", "Austin")
    assert edited.json()["status_options"] == ["ready", "ordered", "shipped", "delivered"]

    assert admin_client.patch(_url(order), json={"status": "ready"}).json()["status"] == "ready"


def test_an_order_whose_link_expired_can_be_reopened_and_charged(
    admin_client, make_client, stripe_stub
):
    from app.address_requests import expire_address_request
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    owner = signup(make_client(), "owner@example.com")
    prospect = create_prospect(owner, email="p@example.com")
    save_card(owner, stripe_stub)
    order = order_with_unknown_address(owner, stripe_stub, prospect["id"])
    with SessionLocal() as db:
        expire_address_request(db.get(GiftOrderModel, order["id"]), db)
    canceled = admin_client.get(_url(order)).json()
    assert canceled["cancel_reason"] == "link_expired"
    assert canceled["status_options"][0] == "no_address"

    admin_client.patch(_url(order), json={"status": "no_address"})
    ready = admin_client.patch(_url(order), json=_shipping_payload()).json()
    assert (ready["status"], ready["payment_status"]) == ("ready", "pending")


def test_a_draft_the_seller_never_placed_cannot_be_made_ready(
    admin_client, make_client, stripe_stub
):
    owner = signup(make_client(), "owner@example.com")
    order = create_order(owner, create_prospect(owner, email="p@example.com")["id"])
    assert admin_client.get(_url(order)).json()["status_options"][0] == "draft"
    assert admin_client.patch(_url(order), json={"status": "ready"}).status_code == 400


# --- Editing and finding orders ----------------------------------------------


def test_notes_can_be_saved_on_a_declined_order(admin_client, make_client, stripe_stub):
    order = _placed_order(make_client, stripe_stub)
    _edit(order["id"], status="needs_card")
    saved = admin_client.patch(
        _url(order), json={"status": "needs_card", "admin_notes": "Called the seller"}
    )
    assert saved.status_code == 200, saved.text
    assert (saved.json()["status"], saved.json()["admin_notes"]) == (
        "needs_card",
        "Called the seller",
    )


def test_admin_can_edit_who_the_gift_is_for(admin_client, make_client, stripe_stub):
    owner, order = _paid_order(make_client)
    details = {"recipient_name": "Dana B.", "recipient_email": "d@example.com", "note": "Hi!"}
    assert admin_client.patch(_url(order), json=details).status_code == 200
    seen = owner.get(f"/gift-orders/{order['id']}").json()
    assert {field: seen[field] for field in details} == details

    assert admin_client.patch(_url(order), json={"recipient_email": None}).status_code == 200
    for bad in ({"recipient_name": " "}, {"note": None}, {"note": "x" * 151}):
        assert admin_client.patch(_url(order), json=bad).status_code == 422


def test_admin_can_search_and_filter_by_several_statuses(admin_client, make_client, stripe_stub):
    _, order = _paid_order(make_client)

    def found(**params) -> list[int]:
        return [o["id"] for o in admin_client.get("/admin/gift-orders", params=params).json()]

    for text in (str(order["id"]), f"#{order['id']}", "DANA", "owner@", "acme", "p@example"):
        assert found(search=text) == [order["id"]], text
    assert found(search="nobody") == []
    assert found(search="%") == []
    assert found(status="ready,queued") == [order["id"]]
    assert found(status="ready,shipped") == []
    assert admin_client.get("/admin/gift-orders/counts").json() == {"queued": 1}


def test_admin_can_set_ordered_then_delivered(admin_client, make_client, stripe_stub):
    _, order = _paid_order(make_client)

    ordered = admin_client.patch(
        f"/admin/gift-orders/{order['id']}", json={"status": "ordered"}
    )
    assert ordered.status_code == 200
    assert ordered.json()["status"] == "ordered"

    delivered = admin_client.patch(
        f"/admin/gift-orders/{order['id']}",
        json={"status": "delivered", "tracking_number": "  TRACK-123  ", "admin_notes": "  left porch  "},
    )
    assert delivered.status_code == 200
    body = delivered.json()
    assert body["status"] == "delivered"
    assert body["tracking_number"] == "TRACK-123"
    assert body["admin_notes"] == "left porch"


def test_admin_detail_includes_owner_and_prospect_context(
    admin_client, make_client, stripe_stub
):
    _, order = _paid_order(make_client)
    detail = admin_client.get(f"/admin/gift-orders/{order['id']}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["owner_email"] == "owner@example.com"
    assert "owner_name" in body
    assert "owner_company" in body
    assert body["prospect_email"] == "p@example.com"
    assert body["prospect_name"]


def test_clearing_tracking_number_sets_null(admin_client, make_client, stripe_stub):
    _, order = _paid_order(make_client)
    admin_client.patch(
        f"/admin/gift-orders/{order['id']}",
        json={"tracking_number": "ABC"},
    )
    cleared = admin_client.patch(
        f"/admin/gift-orders/{order['id']}",
        json={"tracking_number": "   "},
    )
    assert cleared.status_code == 200
    assert cleared.json()["tracking_number"] is None


def _shipping_payload(**overrides) -> dict:
    payload = {
        "shipping_company": "Acme Tower",
        "shipping_street": "456 Oak Ave",
        "shipping_street2": "Suite 9",
        "shipping_city": "Austin",
        "shipping_state": "TX",
        "shipping_postal_code": "78701",
    }
    payload.update(overrides)
    return payload


def test_admin_can_correct_shipping_address_on_queued_order(
    admin_client, make_client, stripe_stub
):
    _, order = _paid_order(make_client)
    resp = admin_client.patch(
        f"/admin/gift-orders/{order['id']}",
        json=_shipping_payload(),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["shipping_street"] == "456 Oak Ave"
    assert body["shipping_city"] == "Austin"
    assert body["shipping_state"] == "TX"
    assert body["shipping_postal_code"] == "78701"
    assert body["shipping_company"] == "Acme Tower"
    assert "456 Oak Ave" in (body["shipping_address"] or "")
    assert body["status"] == "queued"
    assert body["payment_status"] == "paid"


def test_admin_rejects_incomplete_shipping_address(admin_client, make_client, stripe_stub):
    _, order = _paid_order(make_client)
    resp = admin_client.patch(
        f"/admin/gift-orders/{order['id']}",
        json={"shipping_street": "123 Main", "shipping_city": "Austin"},
    )
    assert resp.status_code == 422


def test_admin_adding_address_to_waiting_order_makes_it_ready(
    admin_client, make_client, stripe_stub
):
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    owner = signup(make_client(), "owner-addr@example.com")
    prospect = create_prospect(owner, email="wait@example.com")
    order = order_with_unknown_address(owner, stripe_stub, prospect["id"])
    assert order["status"] == "no_address"

    resp = admin_client.patch(
        f"/admin/gift-orders/{order['id']}",
        # The admin form sends the status it was showing.
        json=_shipping_payload(status="no_address"),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["shipping_street"] == "456 Oak Ave"
    assert body["status"] == "ready"
    assert body["payment_status"] == "pending"

    with SessionLocal() as db:
        row = db.get(GiftOrderModel, order["id"])
        assert row.address_request_token is None
        assert row.redeem_code is None


# --- Telling the seller ------------------------------------------------------


@pytest.mark.parametrize("news", ["shipped", "delivered"])
def test_telling_the_seller_sets_the_status_and_emails_them(
    admin_client, make_client, stripe_stub, outbox, news
):
    _, order = _paid_order(make_client)
    admin_client.patch(_url(order), json={"status": "ordered", "tracking_number": "1Z999"})
    outbox.clear()

    told = admin_client.post(_url(order, "/tell-seller"), json={"news": news})
    assert (told.status_code, told.json()["status"]) == (200, news)
    [email] = outbox
    assert email["to"] == ["owner@example.com"]
    assert email["subject"] == f"Cookies {news} — order #{order['id']}"
    assert "1Z999" in email["text"]


def test_the_seller_is_not_told_about_a_gift_that_was_not_ordered(
    admin_client, make_client, stripe_stub, outbox
):
    _, order = _paid_order(make_client)
    outbox.clear()
    refused = admin_client.post(_url(order, "/tell-seller"), json={"news": "shipped"})
    assert refused.status_code == 409
    assert outbox == []


def test_we_say_so_when_the_email_does_not_go_out(admin_client, make_client, stripe_stub):
    _, order = _paid_order(make_client)
    admin_client.patch(_url(order), json={"status": "ordered"})
    # Tests have no Resend key, so nothing is sent.
    failed = admin_client.post(_url(order, "/tell-seller"), json={"news": "shipped"})
    assert failed.status_code == 502
    assert "didn't go out" in failed.json()["detail"]
    assert admin_client.get(_url(order)).json()["status"] == "shipped"


def test_only_admins_can_use_the_actions(make_client, stripe_stub):
    owner, order = _paid_order(make_client)
    assert owner.post(_url(order, "/cancel")).status_code == 403
    assert owner.post(_url(order, "/tell-seller"), json={"news": "shipped"}).status_code == 403
    assert owner.get("/admin/gift-orders/counts").status_code == 403
