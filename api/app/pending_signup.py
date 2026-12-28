"""Sign-ups that still need a name and company.

Someone new has confirmed their email with a code, a link, Google, or Microsoft. No account
exists until they fill in the rest, and they are not logged in. This is how Clerk handles it:
https://clerk.com/docs/js-frontend/reference/objects/sign-up
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .accounts import create_account
from .config import settings
from .models import PendingSignupModel, UserModel

# Clerk also drops an unfinished sign-up after 2 hours.
TTL_SECONDS = 2 * 60 * 60
# The signup page asks only for what is missing when it is opened with this step.
PAGE_PATH = "/signup"
PAGE_STEP = "details"


def cookie_name() -> str:
    """See ``oidc.state_cookie_name`` for the ``__Host-`` prefix."""
    name = "closeandkeep_signup"
    return f"__Host-{name}" if settings.session_cookie_secure else name


def _hash(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


def create(
    db: Session,
    *,
    email: str,
    email_verified: bool,
    name: str | None,
    next_path: str,
    google_sub: str | None = None,
    microsoft_sub: str | None = None,
) -> str:
    """Save an unfinished sign-up and return the token for its cookie. The caller commits."""
    now = datetime.now(UTC)
    token = token_urlsafe(32)
    db.execute(delete(PendingSignupModel).where(PendingSignupModel.expires_at <= now))
    db.add(
        PendingSignupModel(
            token_hash=_hash(token),
            email=email,
            email_verified=email_verified,
            name=name,
            google_sub=google_sub,
            microsoft_sub=microsoft_sub,
            next_path=next_path,
            expires_at=now + timedelta(seconds=TTL_SECONDS),
        )
    )
    return token


def find(db: Session, token: str | None) -> PendingSignupModel | None:
    if not token:
        return None
    return db.scalar(
        select(PendingSignupModel).where(
            PendingSignupModel.token_hash == _hash(token),
            PendingSignupModel.expires_at > datetime.now(UTC),
        )
    )


def finish(db: Session, token: str | None, *, name: str, company: str) -> tuple[UserModel, str] | None:
    """Create the account. Returns it and the page to open, or None if the sign-up is gone.

    The caller commits.
    """
    pending = find(db, token)
    if pending is None:
        return None
    email, next_path = pending.email, pending.next_path
    details = {
        "email_verified": pending.email_verified,
        "google_sub": pending.google_sub,
        "microsoft_sub": pending.microsoft_sub,
    }
    # Only one request can delete the row, so it cannot be used twice.
    deleted = db.execute(delete(PendingSignupModel).where(PendingSignupModel.id == pending.id))
    if deleted.rowcount != 1:
        return None
    return create_account(db, email=email, name=name, company=company, **details), next_path
