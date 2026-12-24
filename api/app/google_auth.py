"""Sign in with Google: OpenID Connect server flow and account matching.

Follows https://developers.google.com/identity/openid-connect/openid-connect.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import compare_digest, token_urlsafe
from urllib.parse import urlencode

import httpx
from google.auth.exceptions import GoogleAuthError
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token
from sqlalchemy import select
from sqlalchemy.orm import Session

from .accounts import claim_unverified_account
from .config import settings
from .models import UserModel
from .web_urls import safe_next_path, web_origin

ISSUER = "https://accounts.google.com"
DISCOVERY_URL = f"{ISSUER}/.well-known/openid-configuration"
SCOPES = "openid email profile"
STATE_COOKIE_NAME = "closeandkeep_google_signin"
STATE_TTL_SECONDS = 600
CALLBACK_PATH = "/auth/google/callback"
# The web app proxies this prefix to the API (see web/next.config.mjs).
WEB_PROXY_PREFIX = "/__cak_api"
HTTP_TIMEOUT_SECONDS = 10
CLOCK_SKEW_SECONDS = 10


class GoogleSignInError(Exception):
    """Sign-in cannot continue. ``code`` is shown to the web app as ``?error=``."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code


@dataclass(frozen=True)
class PendingSignIn:
    """What the browser that started sign-in must bring back to the callback."""

    state: str
    nonce: str
    code_verifier: str
    origin: str
    next_path: str
    # Set when a signed-in user is connecting Google from Profile.
    link_user_id: int | None = None


@dataclass(frozen=True)
class GoogleIdentity:
    sub: str
    email: str
    name: str | None
    # True only when Google controls the address (Gmail or Google Workspace).
    # Other addresses may have changed hands since Google checked them.
    email_is_authoritative: bool


def is_configured() -> bool:
    return bool(settings.google_client_id and settings.google_client_secret)


# --- Where sign-in starts and returns ----------------------------------------


def redirect_uri(origin: str) -> str:
    """Must exactly match an authorized redirect URI on the Google OAuth client."""
    if settings.app_env.lower() == "production":
        return f"{origin}{WEB_PROXY_PREFIX}{CALLBACK_PATH}"
    return f"{settings.api_base_url.rstrip('/')}{CALLBACK_PATH}"


# --- State cookie ------------------------------------------------------------


def state_cookie_name() -> str:
    """Browsers let only this exact host set a ``__Host-`` cookie, not a subdomain.

    The prefix requires ``Secure``, so local http development goes without it.
    """
    return f"__Host-{STATE_COOKIE_NAME}" if settings.session_cookie_secure else STATE_COOKIE_NAME


def new_pending_sign_in(
    *, origin: str | None, next_path: str | None, link_user_id: int | None = None
) -> PendingSignIn:
    return PendingSignIn(
        state=token_urlsafe(32),
        nonce=token_urlsafe(32),
        code_verifier=token_urlsafe(32),
        origin=web_origin(origin),
        next_path=safe_next_path(next_path),
        link_user_id=link_user_id,
    )


def encode_pending(pending: PendingSignIn) -> str:
    raw = json.dumps(asdict(pending), separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_pending(cookie: str | None) -> PendingSignIn | None:
    if not cookie:
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(cookie.encode("ascii")))
        link_user_id = data["link_user_id"]
        return PendingSignIn(
            state=str(data["state"]),
            nonce=str(data["nonce"]),
            code_verifier=str(data["code_verifier"]),
            origin=web_origin(str(data["origin"])),
            next_path=safe_next_path(str(data["next_path"])),
            link_user_id=None if link_user_id is None else int(link_user_id),
        )
    except (ValueError, KeyError, TypeError):
        return None


def matches(expected: str, received: str | None) -> bool:
    return bool(expected and received) and compare_digest(
        expected.encode("utf-8"), received.encode("utf-8")
    )


# --- Talking to Google -------------------------------------------------------

_discovery: dict | None = None
_discovery_expires_at = datetime.min.replace(tzinfo=UTC)


def discovery_document() -> dict:
    """Fetch Google's endpoints, cached for as long as its headers allow."""
    global _discovery, _discovery_expires_at
    now = datetime.now(UTC)
    if _discovery is not None and now < _discovery_expires_at:
        return _discovery
    try:
        response = httpx.get(DISCOVERY_URL, timeout=HTTP_TIMEOUT_SECONDS)
        response.raise_for_status()
        document = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise GoogleSignInError("google_failed", f"discovery request failed: {exc}") from exc
    # Required by OpenID Connect Discovery section 4.3.
    if document.get("issuer") != ISSUER:
        raise GoogleSignInError("google_failed", "discovery issuer mismatch")
    max_age = re.search(r"max-age=(\d+)", response.headers.get("cache-control", ""))
    _discovery = document
    _discovery_expires_at = now + timedelta(seconds=int(max_age.group(1)) if max_age else 0)
    return document


def code_challenge(code_verifier: str) -> str:
    """PKCE S256 challenge (RFC 7636 section 4.2)."""
    digest = sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def authorization_url(pending: PendingSignIn) -> str:
    params = {
        "client_id": settings.google_client_id,
        "response_type": "code",
        "scope": SCOPES,
        "redirect_uri": redirect_uri(pending.origin),
        "state": pending.state,
        "nonce": pending.nonce,
        "code_challenge": code_challenge(pending.code_verifier),
        "code_challenge_method": "S256",
        # Always show which Google account is being used.
        "prompt": "select_account",
    }
    return f"{discovery_document()['authorization_endpoint']}?{urlencode(params)}"


def fetch_identity(*, code: str, pending: PendingSignIn) -> GoogleIdentity:
    """Exchange the one-time code and return the verified Google user."""
    try:
        response = httpx.post(
            discovery_document()["token_endpoint"],
            data={
                "code": code,
                "code_verifier": pending.code_verifier,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "redirect_uri": redirect_uri(pending.origin),
                "grant_type": "authorization_code",
            },
            timeout=HTTP_TIMEOUT_SECONDS,
        )
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise GoogleSignInError("google_failed", f"token request failed: {exc}") from exc
    if response.status_code != 200 or not body.get("id_token"):
        raise GoogleSignInError(
            "google_failed",
            f"token endpoint returned {response.status_code} {body.get('error')}",
        )
    return verify_identity(body["id_token"], nonce=pending.nonce)


def verify_identity(raw_id_token: str, *, nonce: str) -> GoogleIdentity:
    try:
        # Checks the signature, aud, exp and iss.
        claims = google_id_token.verify_oauth2_token(
            raw_id_token,
            google_requests.Request(),
            settings.google_client_id,
            clock_skew_in_seconds=CLOCK_SKEW_SECONDS,
        )
    except (ValueError, GoogleAuthError) as exc:
        raise GoogleSignInError("google_failed", f"ID token rejected: {exc}") from exc
    if not matches(nonce, claims.get("nonce")):
        raise GoogleSignInError("google_failed", "ID token nonce mismatch")

    email = str(claims.get("email") or "").strip().lower()
    if not email:
        raise GoogleSignInError("google_failed", "ID token has no email")
    return GoogleIdentity(
        sub=str(claims["sub"]),
        email=email,
        name=str(claims.get("name") or "").strip()[:255] or None,
        email_is_authoritative=claims.get("email_verified") is True
        and (email.endswith("@gmail.com") or bool(claims.get("hd"))),
    )


# --- Matching a Google user to an account ------------------------------------


def user_for_identity(db: Session, identity: GoogleIdentity) -> UserModel:
    """Find or create the account for a Google user. The caller commits.

    Accounts are keyed by Google's ``sub``. Email is only used to find an
    existing account the first time, and only when Google controls the address.
    """
    user = db.scalar(select(UserModel).where(UserModel.google_sub == identity.sub))
    if user is not None:
        if (
            user.email_verified_at is None
            and identity.email_is_authoritative
            and user.email == identity.email
        ):
            user.email_verified_at = datetime.now(UTC)
        return user

    user = db.scalar(select(UserModel).where(UserModel.email == identity.email))
    if user is None:
        user = UserModel(
            email=identity.email,
            password_hash=None,
            google_sub=identity.sub,
            name=identity.name,
            role="user",
            email_verified_at=(
                datetime.now(UTC) if identity.email_is_authoritative else None
            ),
        )
        db.add(user)
        return user

    if not identity.email_is_authoritative:
        raise GoogleSignInError("google_use_password")
    if user.email_verified_at is None:
        claim_unverified_account(user, name=identity.name, company=None)
    elif user.google_sub is not None:
        raise GoogleSignInError("google_other_account")
    user.google_sub = identity.sub
    return user


def link_identity(db: Session, user: UserModel, identity: GoogleIdentity) -> None:
    """Connect Google to a signed-in user's account. The caller commits."""
    owner = db.scalar(select(UserModel).where(UserModel.google_sub == identity.sub))
    if owner is not None and owner.id != user.id:
        raise GoogleSignInError("google_in_use")
    if user.google_sub is not None and user.google_sub != identity.sub:
        raise GoogleSignInError("google_already_connected")
    user.google_sub = identity.sub
