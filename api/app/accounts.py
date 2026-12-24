"""Account rules shared by every way of signing in."""

from __future__ import annotations

from datetime import UTC, datetime

from .models import UserModel


def claim_unverified_account(user: UserModel, *, name: str | None, company: str | None) -> None:
    """Give an unverified account to someone who just proved they own its email.

    Whoever created it never proved that, so remove every way they could get in, as
    https://firebase.google.com/docs/auth/web/email-link-auth#security_concerns does.
    """
    user.password_hash = None
    user.google_sub = None
    user.name = name
    user.company = company
    user.email_verification_token_hash = None
    user.email_verification_expires_at = None
    user.email_verified_at = datetime.now(UTC)
