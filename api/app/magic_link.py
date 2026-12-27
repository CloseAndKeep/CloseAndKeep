"""Log in or sign up with a one-time link or 6-digit code sent by email.

The rules come from OWASP ASVS 6.5 and 6.6. See docs/google-sign-in.md.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import scrypt, sha256
from secrets import compare_digest, randbelow, token_bytes, token_urlsafe

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from .accounts import claim_unverified_account
from .config import settings
from .models import MagicLinkModel, UserModel
from .rate_limit import limiter
from .web_urls import safe_next_path, web_origin

# OWASP ASVS 6.5.5 allows at most 10 minutes.
LINK_TTL_MINUTES = 10
LINK_PATH = "/login/link"
CODE_MAX_ATTEMPTS = 5
# A code is short enough to guess from a plain hash, so hash it like a password:
# https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html#scrypt
SCRYPT_PARAMS = {"n": 2**14, "r": 8, "p": 5}


@dataclass(frozen=True)
class LoginEmail:
    """What goes in the email, and what the browser that asked keeps."""

    url: str
    code: str
    request_id: str


class InvalidLinkError(Exception):
    """The link or code is unknown, expired, or already used."""


class WrongEmailError(Exception):
    """The email given is not the one the link was sent to. The link still works."""


class DetailsRequiredError(Exception):
    """A new account needs a name and company. The link or code still works."""


class WrongCodeError(Exception):
    """The code is not the one in the email. It can be tried again."""


class TooManyCodesError(Exception):
    """Too many codes were tried. A link in the same email still works."""

    def __init__(self, *, has_link: bool) -> None:
        super().__init__()
        self.has_link = has_link


def _hash(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


def _hash_code(code: str, salt: bytes) -> str:
    return f"{salt.hex()}${scrypt(code.encode('utf-8'), salt=salt, dklen=32, **SCRYPT_PARAMS).hex()}"


def _code_matches(code: str, code_hash: str | None) -> bool:
    if not code_hash:
        return False
    salt = bytes.fromhex(code_hash.split("$", 1)[0])
    return compare_digest(_hash_code(code, salt), code_hash)


def create_link(
    db: Session,
    *,
    email: str,
    name: str | None,
    company: str | None,
    next_path: str | None,
    origin: str | None,
    is_signup: bool = False,
    microsoft_sub: str | None = None,
) -> LoginEmail:
    """Save a new link and code. Only hashes of them are stored.

    With ``microsoft_sub`` the code also connects that Microsoft account. Then do not
    email the link: it works in any browser, so clicking it could connect a stranger's.
    """
    now = datetime.now(UTC)
    token = token_urlsafe(32)
    request_id = token_urlsafe(32)
    code = f"{randbelow(10**6):06d}"
    db.execute(delete(MagicLinkModel).where(MagicLinkModel.expires_at <= now))
    db.add(
        MagicLinkModel(
            token_hash=_hash(token),
            request_hash=_hash(request_id),
            code_hash=_hash_code(code, token_bytes(16)),
            microsoft_sub=microsoft_sub,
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
    return LoginEmail(
        url=f"{web_origin(origin)}{LINK_PATH}#token={token}{signup}",
        code=code,
        request_id=request_id,
    )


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
            MagicLinkModel.microsoft_sub.is_(None),
            MagicLinkModel.expires_at > datetime.now(UTC),
        )
    )
    if link is None:
        raise InvalidLinkError
    if link.email != email:
        raise WrongEmailError
    return _use(db, link, name=name, company=company)


def use_code(
    db: Session, *, request_id: str, code: str, name: str | None, company: str | None
) -> tuple[UserModel, str]:
    """Use up a code. Returns its account and the page to open. The caller commits.

    ``request_id`` ties the code to the browser that asked for it (ASVS 6.6.2).
    """
    link = db.scalar(
        select(MagicLinkModel).where(
            MagicLinkModel.request_hash == _hash(request_id),
            MagicLinkModel.expires_at > datetime.now(UTC),
        )
    )
    if link is None:
        raise InvalidLinkError
    link_id = link.id
    microsoft_sub = link.microsoft_sub
    has_link = microsoft_sub is None
    try:
        limiter.check(
            f"login-code:email:{link.email}",
            limit=settings.rate_limit_login_code_email,
            window_seconds=24 * 60 * 60,
        )
    except HTTPException as exc:
        raise TooManyCodesError(has_link=has_link) from exc
    # Count the try before checking it, so guesses sent together all count.
    counted = db.execute(
        update(MagicLinkModel)
        .where(MagicLinkModel.id == link_id, MagicLinkModel.code_attempts < CODE_MAX_ATTEMPTS)
        .values(code_attempts=MagicLinkModel.code_attempts + 1)
    ).rowcount
    db.commit()
    if counted != 1:
        raise TooManyCodesError(has_link=has_link)
    link = db.get(MagicLinkModel, link_id)
    if link is None:
        raise InvalidLinkError
    if not _code_matches(code, link.code_hash):
        raise WrongCodeError
    try:
        user, next_path = _use(db, link, name=name, company=company)
    except DetailsRequiredError:
        # The code was right and will be sent again with the details.
        link.code_attempts = 0
        db.commit()
        raise
    if microsoft_sub:
        # The person has now proven both accounts. This replaces an older Microsoft
        # account, such as after their company moves to a new Microsoft organization.
        user.microsoft_sub = microsoft_sub
    return user, next_path


def _use(
    db: Session, link: MagicLinkModel, *, name: str | None, company: str | None
) -> tuple[UserModel, str]:
    """Delete the login email and find or create its account."""
    email = link.email
    next_path = link.next_path
    name = link.name or name
    company = link.company or company

    user = db.scalar(select(UserModel).where(UserModel.email == email))
    is_new = user is None or user.email_verified_at is None
    if is_new and not (name and company):
        raise DetailsRequiredError

    # Only one request can delete the row, so it cannot be used twice.
    if db.execute(delete(MagicLinkModel).where(MagicLinkModel.id == link.id)).rowcount != 1:
        raise InvalidLinkError
    db.execute(delete(MagicLinkModel).where(MagicLinkModel.email == email))

    if user is None:
        user = UserModel(
            email=email,
            name=name,
            company=company,
            role="user",
            email_verified_at=datetime.now(UTC),
        )
        db.add(user)
    elif user.email_verified_at is None:
        claim_unverified_account(user, name=name, company=company)
    return user, next_path
