"""Account rules shared by every way of signing in."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import UserModel
from .oidc import SignInError


def claim_unverified_account(user: UserModel, *, name: str | None, company: str | None) -> None:
    """Give an unverified account to someone who just proved they own its email.

    Whoever created it never proved that, so remove every way they could get in, as
    https://firebase.google.com/docs/auth/web/email-link-auth#security_concerns does.
    """
    user.google_sub = None
    user.microsoft_sub = None
    user.name = name
    user.company = company
    user.email_verification_token_hash = None
    user.email_verification_expires_at = None
    user.email_verified_at = datetime.now(UTC)


def user_for_verified_email(
    db: Session, *, provider: str, sub: str, email: str, name: str | None
) -> UserModel:
    """Find or create the account for a first sign-in, when the provider verified the email.

    The caller has already looked for ``sub``, and commits.
    """
    column = f"{provider}_sub"
    user = db.scalar(select(UserModel).where(UserModel.email == email))
    if user is None:
        user = UserModel(email=email, name=name, role="user", email_verified_at=datetime.now(UTC))
        db.add(user)
    elif user.email_verified_at is None:
        claim_unverified_account(user, name=name, company=None)
    elif getattr(user, column) is not None:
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
