""""Ready to fulfill" emails that fail are kept and retried. Resend is stubbed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from conftest import create_order, place_order
from sqlalchemy import select


def _ready_gift(client, stripe_stub, prospect_id: int) -> dict:
    created = create_order(client, prospect_id)
    place_order(client, stripe_stub, created["review_url"])
    return created


@pytest.fixture
def email_is_down(monkeypatch):
    monkeypatch.setattr("app.notify_dead_letter.send_ready_to_fulfill", lambda **_kw: False)


def _dead_letter_rows(order_id: int) -> list[dict]:
    from app.db import SessionLocal
    from app.models import NotifyDeadLetterModel

    with SessionLocal() as db:
        rows = db.scalars(
            select(NotifyDeadLetterModel).where(
                NotifyDeadLetterModel.order_id == order_id
            )
        ).all()
        return [
            {
                "id": row.id,
                "order_id": row.order_id,
                "context": row.context,
                "status": row.status,
                "attempt_count": row.attempt_count,
                "last_error": row.last_error,
            }
            for row in rows
        ]


def _age_dead_letter(order_id: int) -> None:
    from app.db import SessionLocal
    from app.models import NotifyDeadLetterModel

    with SessionLocal() as db:
        row = db.scalar(
            select(NotifyDeadLetterModel).where(
                NotifyDeadLetterModel.order_id == order_id
            )
        )
        assert row is not None
        row.last_attempt_at = datetime.now(UTC) - timedelta(minutes=10)
        db.add(row)
        db.commit()


def test_an_email_that_fails_is_kept(auth_client, prospect_id, stripe_stub, outbox, monkeypatch):
    import resend

    def down(_payload):
        raise RuntimeError("resend down")

    monkeypatch.setattr(resend.Emails, "send", staticmethod(down))
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)

    [row] = _dead_letter_rows(gift["id"])
    assert (row["context"], row["status"], row["attempt_count"]) == ("ready-to-fulfill", "pending", 1)
    assert row["last_error"]


def test_an_email_that_works_is_not_kept(auth_client, prospect_id, stripe_stub, outbox):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    assert _dead_letter_rows(gift["id"]) == []


def test_retry_sends_it_once(auth_client, prospect_id, stripe_stub, email_is_down, monkeypatch):
    from app.db import SessionLocal
    from app.jobs.notify_dead_letters import retry_notify_dead_letters

    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    sent: list[int] = []
    monkeypatch.setattr(
        "app.notify_dead_letter.send_ready_to_fulfill",
        lambda **kw: sent.append(kw["order_id"]) or True,
    )
    for _ in range(2):
        with SessionLocal() as db:
            retry_notify_dead_letters(db, min_interval=timedelta(0))

    assert sent == [gift["id"]]
    [row] = _dead_letter_rows(gift["id"])
    assert (row["status"], row["attempt_count"], row["last_error"]) == ("sent", 2, None)


@pytest.mark.parametrize("status", ["canceled", "ordered", "needs_card"])
def test_retry_skips_a_gift_that_is_no_longer_waiting_for_us(
    auth_client, prospect_id, stripe_stub, email_is_down, status
):
    from app.db import SessionLocal
    from app.jobs.notify_dead_letters import retry_notify_dead_letters
    from app.models import GiftOrderModel

    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    with SessionLocal() as db:
        db.get(GiftOrderModel, gift["id"]).status = status
        db.commit()
        result = retry_notify_dead_letters(db, min_interval=timedelta(0))

    assert (result["skipped"], result["sent"]) == (1, 0)


def test_retry_skips_a_gift_someone_already_charged(
    auth_client, admin_client, prospect_id, stripe_stub, email_is_down
):
    from app.db import SessionLocal
    from app.jobs.notify_dead_letters import retry_notify_dead_letters

    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    assert admin_client.post(f"/admin/gift-orders/{gift['id']}/charge").status_code == 200
    with SessionLocal() as db:
        assert retry_notify_dead_letters(db, min_interval=timedelta(0))["skipped"] == 1


def test_retry_gives_up_after_enough_attempts(
    auth_client, prospect_id, stripe_stub, email_is_down
):
    from app.db import SessionLocal
    from app.jobs.notify_dead_letters import retry_notify_dead_letters
    from app.notify_dead_letter import MAX_NOTIFY_ATTEMPTS

    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    for _ in range(MAX_NOTIFY_ATTEMPTS + 2):
        with SessionLocal() as db:
            retry_notify_dead_letters(db, min_interval=timedelta(0))

    [row] = _dead_letter_rows(gift["id"])
    assert (row["status"], row["attempt_count"]) == ("failed", MAX_NOTIFY_ATTEMPTS)


def test_retry_job_endpoint_and_internal_list(
    auth_client, prospect_id, stripe_stub, email_is_down, monkeypatch
):
    gift = _ready_gift(auth_client, stripe_stub, prospect_id)
    _age_dead_letter(gift["id"])

    [item] = auth_client.get("/internal/jobs/notify-dead-letters").json()["items"]
    assert (item["order_id"], item["status"]) == (gift["id"], "pending")

    monkeypatch.setattr("app.notify_dead_letter.send_ready_to_fulfill", lambda **_kw: True)
    ran = auth_client.post("/internal/jobs/notify-dead-letters")
    assert (ran.json()["sent"], ran.json()["pending"]) == (1, 0)
    assert auth_client.get("/internal/jobs/notify-dead-letters").json()["items"] == []


def test_notify_dead_letters_requires_secret_in_production(client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "cron_secret", "expected-secret")

    denied = client.post("/internal/jobs/notify-dead-letters")
    assert denied.status_code == 401

    ok = client.post(
        "/internal/jobs/notify-dead-letters",
        headers={"X-Cron-Secret": "expected-secret"},
    )
    assert ok.status_code == 200
    assert ok.json()["retried"] == 0
