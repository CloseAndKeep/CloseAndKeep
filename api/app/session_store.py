from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, UTC
from secrets import token_urlsafe

from sqlalchemy import delete, select, update

from .config import settings
from .db import SessionLocal
from .models import SessionRecordModel


@dataclass
class SessionRecord:
    session_id: str
    user_id: int
    expires_at: datetime
    # When the user last logged in; None for sessions older than this field.
    authenticated_at: datetime | None


def _compute_expires_at() -> datetime:
    return datetime.now(UTC) + timedelta(days=settings.session_ttl_days)


def _as_aware_utc(value: datetime) -> datetime:
    """Treat naive datetimes as UTC.

    We always persist UTC timestamps, but SQLite (used for local dev) returns
    them without tzinfo. Comparing a naive value against an aware `datetime.now(UTC)`
    raises `TypeError`, so we normalise here before any comparison.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def create_session(user_id: int) -> SessionRecord:
    """Start a session for a user who just logged in."""
    session = SessionRecord(
        session_id=token_urlsafe(32),
        user_id=user_id,
        expires_at=_compute_expires_at(),
        authenticated_at=datetime.now(UTC),
    )
    with SessionLocal() as db:
        db.add(SessionRecordModel(**asdict(session)))
        db.commit()
    return session


def get_session(session_id: str | None) -> SessionRecord | None:
    if not session_id:
        return None
    with SessionLocal() as db:
        record = db.get(SessionRecordModel, session_id)
        if not record:
            return None
        expires_at = _as_aware_utc(record.expires_at)
        if expires_at <= datetime.now(UTC):
            db.delete(record)
            db.commit()
            return None

        return SessionRecord(
            session_id=record.session_id,
            user_id=record.user_id,
            expires_at=expires_at,
            authenticated_at=(
                _as_aware_utc(record.authenticated_at) if record.authenticated_at else None
            ),
        )


def rotate_session(session_id: str | None, user_id: int) -> SessionRecord:
    delete_session(session_id)
    return create_session(user_id=user_id)


def refresh_session_if_needed(session_id: str | None) -> SessionRecord | None:
    """Return the session, renewed to its full length at most once a day."""
    record = get_session(session_id)
    if not record:
        return None

    expires_at = _compute_expires_at()
    if expires_at - record.expires_at < timedelta(hours=settings.session_renew_after_hours):
        return record
    # Keep the same id: a page sends several requests at once, and a new id would
    # log out the ones still using the old one.
    with SessionLocal() as db:
        renewed = db.execute(
            update(SessionRecordModel)
            .where(SessionRecordModel.session_id == record.session_id)
            .values(expires_at=expires_at)
        ).rowcount
        db.commit()
    # Nothing to renew means another request just logged out.
    return replace(record, expires_at=expires_at) if renewed else None


def delete_session(session_id: str | None) -> None:
    if not session_id:
        return
    with SessionLocal() as db:
        record = db.get(SessionRecordModel, session_id)
        if not record:
            return
        db.delete(record)
        db.commit()


def purge_expired_sessions() -> int:
    now = datetime.now(UTC)
    with SessionLocal() as db:
        expired = db.scalars(select(SessionRecordModel.session_id).where(SessionRecordModel.expires_at <= now)).all()
        count = len(expired)
        if count:
            db.execute(delete(SessionRecordModel).where(SessionRecordModel.expires_at <= now))
        db.commit()
        return count
