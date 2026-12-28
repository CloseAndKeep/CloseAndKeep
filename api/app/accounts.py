"""Account rules shared by every way of signing in."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import UserModel
from .oidc import SignInError


class AccountExistsError(Exception):
    """The email already has an account that this person cannot take over."""


def verified_account(db: Session, email: str) -> UserModel | None:
    """The account whose owner proved this email is theirs, if there is one."""
    user = db.scalar(select(UserModel).where(UserModel.email == email))
    return user if user is not None and user.email_verified_at is not None else None


def create_account(
    db: Session,
    *,
    email: str,
    email_verified: bool,
    name: str,
    company: str,
    google_sub: str | None = None,
    microsoft_sub: str | None = None,
) -> UserModel:
    """Create an account. Every account has a name and company. The caller commits.

    An account nobody verified goes to someone who proved they own its email. Whoever made
    it never proved that, so every way they could get in is replaced, as
    https://firebase.google.com/docs/auth/web/email-link-auth#security_concerns does.
    """
    user = db.scalar(select(UserModel).where(UserModel.email == email))
    if user is None:
        user = UserModel(email=email, role="user")
        db.add(user)
    elif user.email_verified_at is not None or not email_verified:
        raise AccountExistsError
    user.name = name
    user.company = company
    user.google_sub = google_sub
    user.microsoft_sub = microsoft_sub
    user.email_verification_token_hash = None
    user.email_verification_expires_at = None
    user.email_verified_at = datetime.now(UTC) if email_verified else None
    return user


def connect_by_verified_email(
    db: Session, *, provider: str, sub: str, email: str
) -> UserModel | None:
    """Connect a first sign-in to the account with its email, which the provider verified.

    Returns None when this person is new. The caller has already looked for ``sub``, and
    commits.
    """
    user = verified_account(db, email)
    if user is None:
        return None
    column = f"{provider}_sub"
    if getattr(user, column) is not None:
        raise SignInError(f"{provider}_other_account")
    setattr(user, column, sub)
    return user


def link_identity(db: Session, user: UserModel, *, provider: str, sub: str) -> None:
    """Connect Google or Microsoft to a signed-in user's account. The caller commits."""
    column = f"{provider}_sub"
    owner = db.scalar(select(UserModel).where(getattr(UserModel, column) == sub))
    if owner is not None and owner.id != user.id:
        raise SignInError(f"{provider}_in_use")
    if getattr(user, column) not in (None, sub):
        raise SignInError(f"{provider}_already_connected")
    setattr(user, column, sub)
