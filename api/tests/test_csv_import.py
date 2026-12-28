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
        "Name,Email,Company,Street,Street2,City,State,Postal Code,"
        "Note: 150 char"
    )
    assert header in template.text
    assert "Every row is a 4-cookie order" in template.text
    assert "Note: 150 char is optional" in template.text
    # Reminder plus header. No sample orders.
    assert "jane@example.com" not in template.text
    assert template.text.count("\n") == 2

    example = auth_client.get("/gift-orders/import/example")
    assert example.status_code == 200
    assert "cookie-orders-example.csv" in example.headers["content-disposition"]
    body = example.text
    assert header in body
    assert "Every row is a 4-cookie order" in body
    assert "jane@example.com" in body
    assert "bob@example.com" in body
    assert "Thanks for the great meeting!" in body


def test_import_creates_orders_with_and_without_address(auth_client, stripe_stub):
    csv_text = (
        "Name,Email,Cookies,Comment,Address\n"
        'Jane Smith,jane@example.com,4,Thanks for the demo!,"123 Main St, Springfield, IL 62704"\n'
        "Bob Jones,bob@example.com,4,,\n"
        "Alex Rivera,alex@example.com,4,,456 Oak Ave\n"
    )
    resp = _upload(auth_client, csv_text)
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert len(data["created"]) == 3
    assert data["errors"] == []
    # One page to place the whole file.
    numbers = ",".join(str(order["id"]) for order in data["created"])
    assert data["review_url"].endswith(f"/review/{numbers}")

    by_email = {o["recipient_email"]: o for o in data["created"]}
    jane = by_email["jane@example.com"]
    assert jane["gift_id"] == "cookies-4"
    assert jane["status"] == "draft"
    assert jane["note"] == "Thanks for the demo!"
    assert "123 Main St" in (jane["shipping_address"] or "")

    bob = by_email["bob@example.com"]
    assert bob["gift_id"] == "cookies-4"
    assert bob["status"] == "draft"
    assert bob["shipping_address"] is None
    assert bob["note"] == "Enjoy these cookies — a small thank-you from us."

    alex = by_email["alex@example.com"]
    assert alex["gift_id"] == "cookies-4"
    assert alex["status"] == "draft"
    assert alex["note"] == "Enjoy these cookies — a small thank-you from us."


def test_import_ignores_an_old_cookies_column(auth_client, stripe_stub):
    csv_text = (
        "Name,Email,Cookies,Address\n"
        "Jane Smith,jane@example.com,12,123 Main St\n"
    )
    resp = _upload(auth_client, csv_text)
    assert resp.status_code == 201, resp.text

    listed = auth_client.get("/gift-orders").json()
    assert [order["gift_id"] for order in listed] == ["cookies-4"]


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
        "Alex Rivera;alex@example.com;4;;;;;;\r\n"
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
    assert by_email["bob@example.com"]["status"] == "draft"
    assert "Springfield" in (by_email["bob@example.com"]["shipping_address"] or "")
    assert by_email["alex@example.com"]["status"] == "draft"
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
