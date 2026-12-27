"""Sign in with Google: OpenID Connect server flow and account matching.

Follows https://developers.google.com/identity/openid-connect/openid-connect.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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
from .oidc import (
    CLOCK_SKEW_SECONDS,
    HTTP_TIMEOUT_SECONDS,
    PendingSignIn,
    SignInError,
    authorization_params,
    matches,
    redirect_uri,
)

NAME = "google"
ISSUER = "https://accounts.google.com"
DISCOVERY_URL = f"{ISSUER}/.well-known/openid-configuration"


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
        raise SignInError("google_failed", f"discovery request failed: {exc}") from exc
    # Required by OpenID Connect Discovery section 4.3.
    if document.get("issuer") != ISSUER:
        raise SignInError("google_failed", "discovery issuer mismatch")
    max_age = re.search(r"max-age=(\d+)", response.headers.get("cache-control", ""))
    _discovery = document
    _discovery_expires_at = now + timedelta(seconds=int(max_age.group(1)) if max_age else 0)
    return document


def authorization_url(pending: PendingSignIn) -> str:
    params = authorization_params(pending, provider=NAME, client_id=settings.google_client_id)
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
                "redirect_uri": redirect_uri(pending.origin, NAME),
                "grant_type": "authorization_code",
            },
            timeout=HTTP_TIMEOUT_SECONDS,
        )
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SignInError("google_failed", f"token request failed: {exc}") from exc
    if response.status_code != 200 or not body.get("id_token"):
        raise SignInError(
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
        raise SignInError("google_failed", f"ID token rejected: {exc}") from exc
    if not matches(nonce, claims.get("nonce")):
        raise SignInError("google_failed", "ID token nonce mismatch")

    email = str(claims.get("email") or "").strip().lower()
    if not email:
        raise SignInError("google_failed", "ID token has no email")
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
        raise SignInError("google_use_email")
    if user.email_verified_at is None:
        claim_unverified_account(user, name=identity.name, company=None)
    elif user.google_sub is not None:
        raise SignInError("google_other_account")
    user.google_sub = identity.sub
    return user
