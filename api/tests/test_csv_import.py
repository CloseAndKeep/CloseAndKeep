"""Bulk CSV import for cookie gift orders."""

from __future__ import annotations

import io

from conftest import create_prospect


def _csv_bytes(text: str) -> io.BytesIO:
    return io.BytesIO(text.encode("utf-8"))


def _upload(client, csv_text: str, filename: str = "orders.csv"):
    return client.post(
        "/gift-orders/import",
        files={"file": (filename, _csv_bytes(csv_text), "text/csv")},
    )


def test_template_and_example_downloads(auth_client):
    template = auth_client.get("/gift-orders/import/template")
    assert template.status_code == 200
    assert "text/csv" in template.headers["content-type"]
    assert "cookie-orders-template.csv" in template.headers["content-disposition"]
    header = (
        "Name,Email,Cookies,Company,Street,Street2,City,State,Postal Code,"
        "Note: 150 char"
    )
    assert header in template.text
    assert "Do not rename that column" in template.text
    assert "Note: 150 char is optional" in template.text
    # Reminder plus header. No sample orders.
    assert "jane@example.com" not in template.text
    assert template.text.count("\n") == 2

    example = auth_client.get("/gift-orders/import/example")
    assert example.status_code == 200
    assert "cookie-orders-example.csv" in example.headers["content-disposition"]
    body = example.text
    assert header in body
    assert "Do not rename that column" in body
    assert "jane@example.com" in body
    assert "bob@example.com" in body
    assert "Thanks for the great meeting!" in body


def test_import_creates_orders_with_and_without_address(auth_client, stripe_stub):
    csv_text = (
        "Name,Email,Cookies,Comment,Address\n"
        'Jane Smith,jane@example.com,4,Thanks for the demo!,"123 Main St, Springfield, IL 62704"\n'
        "Bob Jones,bob@example.com,4,,\n"
        "Alex Rivera,alex@example.com,12,,456 Oak Ave\n"
    )
    resp = _upload(auth_client, csv_text)
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert len(data["created"]) == 3
    assert data["errors"] == []
    assert data["batch_checkout_url"] == stripe_stub.created_session["url"]

    by_email = {o["recipient_email"]: o for o in data["created"]}
    jane = by_email["jane@example.com"]
    assert jane["gift_id"] == "cookies-4"
    assert jane["status"] == "pending_payment"
    assert jane["note"] == "Thanks for the demo!"
    assert "123 Main St" in (jane["shipping_address"] or "")
    assert jane["checkout_url"] == data["batch_checkout_url"]

    bob = by_email["bob@example.com"]
    assert bob["gift_id"] == "cookies-4"
    assert bob["status"] == "no_address"
    assert bob["shipping_address"] is None
    assert bob["note"] == "Enjoy these cookies — a small thank-you from us."
    assert bob["checkout_url"]

    alex = by_email["alex@example.com"]
    assert alex["gift_id"] == "cookies-12"
    assert alex["status"] == "pending_payment"
    assert alex["note"] == "Enjoy these cookies — a small thank-you from us."
    assert alex["checkout_url"] == data["batch_checkout_url"]

    # One batched immediate-capture session for Jane+Alex, one manual-capture for Bob.
    assert len(stripe_stub.session_create_calls) == 2
    batch_call = next(
        c for c in stripe_stub.session_create_calls if c["metadata"].get("defer_capture") == "false"
    )
    address_call = next(
        c for c in stripe_stub.session_create_calls if c["metadata"].get("defer_capture") == "true"
    )
    assert len(batch_call["line_items"]) == 2
    assert "payment_intent_data" not in batch_call
    assert address_call["payment_intent_data"] == {"capture_method": "manual"}
    assert set(batch_call["metadata"]["gift_order_ids"].split(",")) == {
        str(jane["id"]),
        str(alex["id"]),
    }


def test_batch_checkout_webhook_marks_all_known_address_orders_paid(
    auth_client, stripe_stub, monkeypatch
):
    csv_text = (
        "Name,Email,Cookies,Address\n"
        "Jane Smith,jane@example.com,4,123 Main St\n"
        "Alex Rivera,alex@example.com,12,456 Oak Ave\n"
    )
    resp = _upload(auth_client, csv_text)
    assert resp.status_code == 201, resp.text
    created = resp.json()["created"]
    order_ids = [o["id"] for o in created]
    session_id = "cs_test_created"

    import stripe
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        for oid in order_ids:
            order = db.get(GiftOrderModel, oid)
            assert order.stripe_checkout_session_id == session_id

    event = {
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": session_id,
                "mode": "payment",
                "metadata": {
                    "gift_order_ids": ",".join(str(i) for i in order_ids),
                    "gift_order_id": str(order_ids[0]),
                    "defer_capture": "false",
                },
                "payment_status": "paid",
                "amount_total": 200,
                "currency": "usd",
            }
        },
    }
    monkeypatch.setattr(
        stripe.Webhook,
        "construct_event",
        staticmethod(lambda payload, sig, secret: event),
    )
    webhook = auth_client.post(
        "/billing/webhook",
        content=b"{}",
        headers={"Stripe-Signature": "t=1,v1=validsig"},
    )
    assert webhook.status_code == 200

    for oid in order_ids:
        fetched = auth_client.get(f"/gift-orders/{oid}").json()
        assert fetched["payment_status"] == "paid"
        assert fetched["status"] == "queued"

def test_import_rejects_invalid_cookie_count(auth_client, stripe_stub):
    csv_text = (
        "Name,Email,Cookies,Address\n"
        "Jane Smith,jane@example.com,2,123 Main St\n"
    )
    resp = _upload(auth_client, csv_text)
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert detail["message"].startswith("CSV validation failed")
    assert any("4" in e["message"] and "12" in e["message"] for e in detail["errors"])
    assert stripe_stub.session_create_calls == []

    listed = auth_client.get("/gift-orders")
    assert listed.status_code == 200
    assert listed.json() == []


def test_import_rejects_missing_headers(auth_client):
    resp = _upload(auth_client, "Foo,Bar\n1,2\n")
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert any("Missing required column" in e["message"] for e in detail["errors"])


def test_import_rejects_invalid_email(auth_client):
    csv_text = "Name,Email,Cookies,Address\nJane,not-an-email,4,123 Main\n"
    resp = _upload(auth_client, csv_text)
    assert resp.status_code == 400
    assert any("Invalid email" in e["message"] for e in resp.json()["detail"]["errors"])


def test_import_reuses_prospect_with_same_name_and_email(auth_client, stripe_stub):
    prospect = create_prospect(auth_client, name="Jane Smith", email="jane@example.com")
    csv_text = (
        "Name,Email,Cookies,Address\n"
        "jane smith,JANE@example.com,4,123 Main St\n"
    )
    resp = _upload(auth_client, csv_text)
    assert resp.status_code == 201, resp.text
    order = resp.json()["created"][0]
    assert order["prospect_id"] == prospect["id"]


def test_import_adds_prospect_when_name_differs(auth_client, stripe_stub):
    prospect = create_prospect(auth_client, name="Existing", email="jane@example.com")
    csv_text = (
        "Name,Email,Cookies,Address\n"
        "Jane Smith,jane@example.com,4,123 Main St\n"
    )
    resp = _upload(auth_client, csv_text)
    assert resp.status_code == 201, resp.text
    order = resp.json()["created"][0]
    assert order["prospect_id"] != prospect["id"]


def test_guest_cannot_import(client, stripe_stub):
    assert client.post("/auth/guest").status_code == 200
    csv_text = (
        "Name,Email,Cookies,Address\n"
        "Jane Smith,jane@example.com,4,123 Main St\n"
    )
    resp = _upload(client, csv_text)
    assert resp.status_code == 403


def test_import_rejects_non_csv_filename(auth_client):
    resp = auth_client.post(
        "/gift-orders/import",
        files={"file": ("orders.txt", _csv_bytes("Name,Email,Cookies,Address\n"), "text/plain")},
    )
    assert resp.status_code == 400
    assert "csv" in resp.json()["detail"].lower()


def test_second_import_accepts_google_sheets_two_row_csv(auth_client, stripe_stub):
    first = _upload(
        auth_client,
        "Name,Email,Cookies\nJane Smith,jane@example.com,4\n",
        filename="cookie-orders-template.csv",
    )
    assert first.status_code == 201, first.text
    assert len(first.json()["created"]) == 1

    sheets = (
        "Cookie orders\r\n"
        "Name;Email;Cookies;Company;Street;Street2;City;State;Postal Code\r\n"
        "Bob Jones;bob@example.com;4;;123 Main St;;Springfield;IL;62704\r\n"
        "Alex Rivera;alex@example.com;12;;;;;;\r\n"
    )
    raw = b"\xef\xbb\xbf" + sheets.encode("utf-8")
    second = auth_client.post(
        "/gift-orders/import",
        files={
            "file": (
                "Untitled spreadsheet - Sheet1.csv",
                io.BytesIO(raw),
                "application/vnd.ms-excel",
            )
        },
    )
    assert second.status_code == 201, second.text
    created = second.json()["created"]
    assert len(created) == 2
    by_email = {order["recipient_email"]: order for order in created}
    assert by_email["bob@example.com"]["status"] == "pending_payment"
    assert "Springfield" in (by_email["bob@example.com"]["shipping_address"] or "")
    assert by_email["alex@example.com"]["status"] == "no_address"
    listed = auth_client.get("/gift-orders")
    assert len(listed.json()) == 3


def test_import_rejects_excel_workbook_with_sheets_hint(auth_client):
    resp = auth_client.post(
        "/gift-orders/import",
        files={
            "file": (
                "Orders.xlsx",
                io.BytesIO(b"PK\x03\x04not-a-csv"),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert ".xlsx" in detail
    assert "CSV UTF-8" in detail
    assert "Comma-separated values" in detail

    renamed = auth_client.post(
        "/gift-orders/import",
        files={
            "file": (
                "Orders.csv",
                io.BytesIO(b"PK\x03\x04not-a-csv"),
                "application/vnd.ms-excel",
            )
        },
    )
    assert renamed.status_code == 400
    renamed_detail = renamed.json()["detail"]
    assert "Renaming" in renamed_detail
    assert "CSV UTF-8" in renamed_detail
    assert "Comma-separated values" in renamed_detail

    numbers = auth_client.post(
        "/gift-orders/import",
        files={"file": ("Orders.numbers", io.BytesIO(b"not-a-csv"), "application/octet-stream")},
    )
    assert numbers.status_code == 400
    assert "Export To" in numbers.json()["detail"]


def test_import_requires_authentication(client):
    csv_text = "Name,Email,Cookies,Address\nJane,jane@example.com,4,1 Main\n"
    resp = _upload(client, csv_text)
    assert resp.status_code == 401


def test_import_rolls_back_when_stripe_unavailable(auth_client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "stripe_secret_key", "")
    csv_text = (
        "Name,Email,Cookies,Address\n"
        "Jane Smith,jane@example.com,4,123 Main St\n"
    )
    resp = _upload(auth_client, csv_text)
    assert resp.status_code == 503
    assert auth_client.get("/gift-orders").json() == []


def test_import_only_address_rows_still_batch_checkouts(auth_client, stripe_stub):
    csv_text = (
        "Name,Email,Cookies,Address\n"
        "Jane Smith,jane@example.com,4,123 Main St\n"
        "Alex Rivera,alex@example.com,12,456 Oak Ave\n"
    )
    resp = _upload(auth_client, csv_text)
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["batch_checkout_url"]
    assert all(o["checkout_url"] == data["batch_checkout_url"] for o in data["created"])
    assert len(stripe_stub.session_create_calls) == 1


def test_mixed_import_sends_address_emails_only_after_authorize(
    auth_client, stripe_stub, monkeypatch
):
    """Rows without an address email the recipient after authorize — not at upload.

    Known-address rows share one paid Checkout and must not get address-request
    emails. Deferred rows each authorize separately and each get one email.
    """
    recipient_mails: list[dict] = []
    import app.stripe_payments as sp
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    monkeypatch.setattr(
        sp,
        "send_recipient_address_request",
        lambda **kw: recipient_mails.append(dict(kw)),
    )
    monkeypatch.setattr(sp, "send_orderer_receipt", lambda **kw: None)
    ops_singles: list[dict] = []
    ops_batches: list[dict] = []
    monkeypatch.setattr(
        "app.fulfillment.send_new_order_notification",
        lambda **kw: ops_singles.append(dict(kw)) or True,
    )
    monkeypatch.setattr(
        "app.fulfillment.send_new_orders_batch_notification",
        lambda **kw: ops_batches.append(dict(kw)) or True,
    )

    csv_text = (
        "Name,Email,Cookies,Address\n"
        "Jane Smith,jane@example.com,4,123 Main St\n"
        "Bob Jones,bob@example.com,4,\n"
        "Casey Lee,casey@example.com,12,\n"
        "Alex Rivera,alex@example.com,12,456 Oak Ave\n"
    )
    resp = _upload(auth_client, csv_text)
    assert resp.status_code == 201, resp.text
    created = resp.json()["created"]
    by_email = {order["recipient_email"]: order for order in created}

    assert by_email["jane@example.com"]["status"] == "pending_payment"
    assert by_email["alex@example.com"]["status"] == "pending_payment"
    assert by_email["bob@example.com"]["status"] == "no_address"
    assert by_email["casey@example.com"]["status"] == "no_address"
    assert recipient_mails == []

    # Batch + two deferred checkouts must not share a Stripe session id.
    with SessionLocal() as db:
        session_ids = {
            email: db.get(GiftOrderModel, by_email[email]["id"]).stripe_checkout_session_id
            for email in by_email
        }
    assert session_ids["jane@example.com"] == session_ids["alex@example.com"]
    assert session_ids["bob@example.com"] != session_ids["jane@example.com"]
    assert session_ids["casey@example.com"] != session_ids["jane@example.com"]
    assert session_ids["bob@example.com"] != session_ids["casey@example.com"]

    for email in ("bob@example.com", "casey@example.com"):
        order = by_email[email]
        with SessionLocal() as db:
            row = db.get(GiftOrderModel, order["id"])
            sp.fulfill_order_from_checkout_session(
                {
                    "id": row.stripe_checkout_session_id,
                    "mode": "payment",
                    "status": "complete",
                    "payment_status": "unpaid",
                    "payment_intent": f"pi_test_{order['id']}",
                    "amount_total": 100,
                    "currency": "usd",
                    "metadata": {
                        "gift_order_id": str(order["id"]),
                        "gift_order_ids": str(order["id"]),
                        "defer_capture": "true",
                    },
                },
                db,
            )

    assert {mail["recipient_email"] for mail in recipient_mails} == {
        "bob@example.com",
        "casey@example.com",
    }
    for mail in recipient_mails:
        assert "/ship/" in mail["address_form_url"]
        assert mail["redeem_code"]
        assert mail["sender_name"] == "Test Seller"

    for email in ("bob@example.com", "casey@example.com"):
        fetched = auth_client.get(f"/gift-orders/{by_email[email]['id']}").json()
        assert fetched["payment_status"] == "authorized"
        assert fetched["status"] == "no_address"

    # Each deferred authorize gets its own ops email (no address yet).
    assert len(ops_singles) == 2
    assert {mail["recipient_name"] for mail in ops_singles} == {"Bob Jones", "Casey Lee"}
    assert all(mail["shipping_address"] == "" for mail in ops_singles)
    assert ops_batches == []

    before = len(recipient_mails)
    jane = by_email["jane@example.com"]
    alex = by_email["alex@example.com"]
    with SessionLocal() as db:
        jane_row = db.get(GiftOrderModel, jane["id"])
        sp.fulfill_order_from_checkout_session(
            {
                "id": jane_row.stripe_checkout_session_id,
                "mode": "payment",
                "status": "complete",
                "payment_status": "paid",
                "amount_total": 200,
                "currency": "usd",
                "metadata": {
                    "gift_order_id": str(jane["id"]),
                    "gift_order_ids": f"{jane['id']},{alex['id']}",
                    "defer_capture": "false",
                },
            },
            db,
        )

    assert len(recipient_mails) == before
    for email in ("jane@example.com", "alex@example.com"):
        fetched = auth_client.get(f"/gift-orders/{by_email[email]['id']}").json()
        assert fetched["payment_status"] == "paid"
        assert fetched["status"] == "queued"

    # Known-address CSV rows share one Checkout → one ops digest with both addresses.
    assert len(ops_singles) == 2
    assert len(ops_batches) == 1
    batch_names = {row["recipient_name"] for row in ops_batches[0]["orders"]}
    assert batch_names == {"Jane Smith", "Alex Rivera"}
    assert all(
        (row.get("shipping_address") or "").strip()
        for row in ops_batches[0]["orders"]
    )
