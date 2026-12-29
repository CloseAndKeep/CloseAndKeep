"""Session lifecycle — expiry, renewal, and purge helpers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


def test_expired_session_is_rejected(auth_client, monkeypatch):
    from app.config import settings
    from app.db import SessionLocal
    from app.models import SessionRecordModel

    cookie_name = settings.session_cookie_name
    session_id = auth_client.cookies.get(cookie_name)
    assert session_id

    with SessionLocal() as db:
        record = db.get(SessionRecordModel, session_id)
        record.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.add(record)
        db.commit()

    assert auth_client.get("/auth/me").status_code == 401


def _expires_in(session_id: str) -> timedelta:
    from app.db import SessionLocal
    from app.models import SessionRecordModel

    with SessionLocal() as db:
        expires_at = db.get(SessionRecordModel, session_id).expires_at
    return expires_at.replace(tzinfo=UTC) - datetime.now(UTC)


def _set_expires_in(session_id: str, delta: timedelta) -> None:
    from app.db import SessionLocal
    from app.models import SessionRecordModel

    with SessionLocal() as db:
        db.get(SessionRecordModel, session_id).expires_at = datetime.now(UTC) + delta
        db.commit()


def test_login_lasts_thirty_days(auth_client):
    from app.config import settings

    session_id = auth_client.cookies.get(settings.session_cookie_name)
    assert timedelta(days=29, hours=23) < _expires_in(session_id) <= timedelta(days=30)
    cookie = auth_client.get("/auth/me").headers["set-cookie"]
    assert f"Max-Age={30 * 24 * 60 * 60}" in cookie


def test_using_the_site_renews_the_same_session_once_a_day(auth_client):
    from app.config import settings

    session_id = auth_client.cookies.get(settings.session_cookie_name)
    # Renewed less than a day ago: nothing to write.
    _set_expires_in(session_id, timedelta(days=29, hours=1))
    assert auth_client.get("/auth/me").status_code == 200
    assert _expires_in(session_id) < timedelta(days=29, hours=2)

    # Also covers sessions from when a login lasted 24 hours.
    for left in (timedelta(days=28, hours=23), timedelta(minutes=5)):
        _set_expires_in(session_id, left)
        assert auth_client.get("/auth/me").status_code == 200
        # The same id, so other requests from the same page keep working.
        assert auth_client.cookies.get(settings.session_cookie_name) == session_id
        assert _expires_in(session_id) > timedelta(days=29, hours=23)


def test_logging_out_during_a_renewal_wins(auth_client, monkeypatch):
    from app import session_store
    from app.config import settings

    session_id = auth_client.cookies.get(settings.session_cookie_name)
    _set_expires_in(session_id, timedelta(days=1))
    stale = session_store.get_session(session_id)
    session_store.delete_session(session_id)
    monkeypatch.setattr(session_store, "get_session", lambda _id: stale)
    assert session_store.refresh_session_if_needed(session_id) is None


def test_purge_expired_sessions_removes_stale_rows(auth_client):
    from app.db import SessionLocal
    from app.models import SessionRecordModel
    from app.session_store import purge_expired_sessions
    from app.config import settings

    session_id = auth_client.cookies.get(settings.session_cookie_name)
    with SessionLocal() as db:
        record = db.get(SessionRecordModel, session_id)
        record.expires_at = datetime.now(UTC) - timedelta(hours=1)
        db.add(record)
        db.commit()

    removed = purge_expired_sessions()
    assert removed >= 1

    with SessionLocal() as db:
        assert db.get(SessionRecordModel, session_id) is None
