"""Log in or sign up with a one-time link sent by email."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .accounts import claim_unverified_account
from .models import MagicLinkModel, UserModel
from .web_urls import safe_next_path, web_origin

# OWASP ASVS 6.5.5 allows at most 10 minutes.
LINK_TTL_MINUTES = 10
LINK_PATH = "/login/link"


class InvalidLinkError(Exception):
    """The link is unknown, expired, or already used."""


class WrongEmailError(Exception):
    """The email given is not the one the link was sent to. The link still works."""


class DetailsRequiredError(Exception):
    """A new account needs a name and company. The link still works."""


def _hash(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


def create_link(
    db: Session,
    *,
    email: str,
    name: str | None,
    company: str | None,
    next_path: str | None,
    origin: str | None,
    is_signup: bool = False,
) -> str:
    """Save a new link and return its URL. Only a hash of the token is stored."""
    now = datetime.now(UTC)
    token = token_urlsafe(32)
    db.execute(delete(MagicLinkModel).where(MagicLinkModel.expires_at <= now))
    db.add(
        MagicLinkModel(
            token_hash=_hash(token),
            email=email,
            name=name,
            company=company,
            next_path=safe_next_path(next_path),
            expires_at=now + timedelta(minutes=LINK_TTL_MINUTES),
        )
    )
    db.commit()
    # After "#", so browsers never send the token to a server in a page address.
    # "signup" only changes the wording on the page.
    signup = "&signup=1" if is_signup else ""
    return f"{web_origin(origin)}{LINK_PATH}#token={token}{signup}"


def use_link(
    db: Session, *, token: str, email: str, name: str | None, company: str | None
) -> tuple[UserModel, str]:
    """Use up a link. Returns its account and the page to open. The caller commits.

    ``email`` must match, so nobody can be tricked into a stranger's account:
    https://firebase.google.com/docs/auth/web/email-link-auth#security_concerns
    """
    link = db.scalar(
        select(MagicLinkModel).where(
            MagicLinkModel.token_hash == _hash(token),
            MagicLinkModel.expires_at > datetime.now(UTC),
        )
    )
    if link is None:
        raise InvalidLinkError
    if link.email != email:
        raise WrongEmailError
    next_path = link.next_path
    name = link.name or name
    company = link.company or company

    user = db.scalar(select(UserModel).where(UserModel.email == email))
    if user is not None and user.role == "guest":
        raise InvalidLinkError
    is_new = user is None or user.email_verified_at is None
    if is_new and not (name and company):
        raise DetailsRequiredError

    # Only one request can delete the row, so two clicks cannot both use it.
    if db.execute(delete(MagicLinkModel).where(MagicLinkModel.id == link.id)).rowcount != 1:
        raise InvalidLinkError
    db.execute(delete(MagicLinkModel).where(MagicLinkModel.email == email))

    if user is None:
        user = UserModel(
            email=email,
            password_hash=None,
            name=name,
            company=company,
            role="user",
            email_verified_at=datetime.now(UTC),
        )
        db.add(user)
    elif user.email_verified_at is None:
        claim_unverified_account(user, name=name, company=company)
    return user, next_path
