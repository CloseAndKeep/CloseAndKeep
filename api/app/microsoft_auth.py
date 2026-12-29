"""Sign in with Microsoft: OpenID Connect server flow for work, school, and personal accounts.

Follows https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-auth-code-flow.

The admin of any Microsoft organization can set a user's email to someone else's address,
so it is used only when Microsoft verified it. See docs/microsoft-sign-in.md.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import UUID

import httpx
import jwt
from email_validator import EmailNotValidError, validate_email
from sqlalchemy import select
from sqlalchemy.orm import Session

from .accounts import connect_by_verified_email
from .config import settings
from .models import UserModel
from .oidc import (
    CLOCK_SKEW_SECONDS,
    HTTP_TIMEOUT_SECONDS,
    SCOPES,
    PendingSignIn,
    SignInError,
    authorization_params,
    matches,
    redirect_uri,
)

NAME = "microsoft"
AUTHORITY = "https://login.microsoftonline.com"
AUTHORIZE_URL = f"{AUTHORITY}/common/oauth2/v2.0/authorize"
TOKEN_URL = f"{AUTHORITY}/common/oauth2/v2.0/token"
METADATA_URL = f"{AUTHORITY}/common/v2.0/.well-known/openid-configuration"
# The "organization" of every personal account, which Microsoft runs itself:
# https://learn.microsoft.com/en-us/entra/identity-platform/id-token-claims-reference
PERSONAL_ACCOUNTS_TID = "9188040d-6c67-4c5b-b112-36a304b66dad"
# How often Microsoft says to check for new keys:
# https://learn.microsoft.com/en-us/entra/identity-platform/access-tokens
KEYS_TTL = timedelta(hours=24)


@dataclass(frozen=True)
class MicrosoftIdentity:
    sub: str
    # None when the account has no usable address.
    email: str | None
    email_is_verified: bool
    name: str | None


def is_configured() -> bool:
    return bool(settings.microsoft_client_id and settings.microsoft_client_secret)


def authorization_url(pending: PendingSignIn) -> str:
    params = authorization_params(
        pending, provider=NAME, client_id=settings.microsoft_client_id
    )
    return f"{AUTHORIZE_URL}?{urlencode({**params, 'response_mode': 'query'})}"


def fetch_identity(*, code: str, pending: PendingSignIn) -> MicrosoftIdentity:
    """Exchange the one-time code and return the verified Microsoft user."""
    try:
        response = httpx.post(
            TOKEN_URL,
            data={
                "code": code,
                "code_verifier": pending.code_verifier,
                "client_id": settings.microsoft_client_id,
                "client_secret": settings.microsoft_client_secret,
                "redirect_uri": redirect_uri(pending.origin, NAME),
                "grant_type": "authorization_code",
                "scope": SCOPES,
            },
            timeout=HTTP_TIMEOUT_SECONDS,
        )
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SignInError("microsoft_failed", f"token request failed: {exc}") from exc
    if response.status_code != 200 or not body.get("id_token"):
        # An expired client secret shows up here as "invalid_client".
        raise SignInError(
            "microsoft_failed",
            f"token endpoint returned {response.status_code} {body.get('error')}",
        )
    return verify_identity(body["id_token"], nonce=pending.nonce)


# --- Signing keys --------------------------------------------------------------

_keys: dict[str, dict] = {}
_keys_expire_at = datetime.min.replace(tzinfo=UTC)


def _get_json(url: str) -> dict:
    response = httpx.get(url, timeout=HTTP_TIMEOUT_SECONDS)
    response.raise_for_status()
    return response.json()


def _signing_key(kid: str | None) -> dict:
    """Find Microsoft's public key. An unknown one may be new, so fetch again."""
    global _keys, _keys_expire_at
    now = datetime.now(UTC)
    if kid not in _keys or now >= _keys_expire_at:
        try:
            jwks = _get_json(_get_json(METADATA_URL)["jwks_uri"])
            _keys = {key["kid"]: key for key in jwks["keys"]}
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise SignInError("microsoft_failed", f"key request failed: {exc}") from exc
        _keys_expire_at = now + KEYS_TTL
    if kid not in _keys:
        raise SignInError("microsoft_failed", "ID token signed with an unknown key")
    return _keys[kid]


# --- ID token ------------------------------------------------------------------


def _check_issuer(claims: dict, key: dict) -> None:
    """Every Microsoft organization is its own issuer, named by its ``tid``.

    The steps are from "Validate the issuer" and "Validate the signing key issuer" in
    https://learn.microsoft.com/en-us/entra/identity-platform/access-tokens.
    """
    tid = str(claims["tid"])
    try:
        is_guid = str(UUID(tid)) == tid.lower()
    except ValueError:
        is_guid = False
    if not is_guid or claims["iss"] != f"{AUTHORITY}/{tid}/v2.0":
        raise SignInError("microsoft_failed", "ID token issuer mismatch")
    if str(key.get("issuer", "")).replace("{tenantid}", tid) != claims["iss"]:
        raise SignInError("microsoft_failed", "signing key belongs to another issuer")


def _usable_email(value: object) -> str | None:
    try:
        return validate_email(str(value or ""), check_deliverability=False).normalized.lower()
    except EmailNotValidError:
        return None


def _email_is_verified(claims: dict) -> bool:
    """Whether Microsoft verified the email. Call after the issuer is checked.

    Work and school accounts have ``xms_edov``, which the app registration must ask for.
    Personal accounts do not, but no outside admin can set their email:
    https://learn.microsoft.com/en-us/entra/identity-platform/optional-claims-reference
    """
    return claims.get("xms_edov") is True or claims["tid"] == PERSONAL_ACCOUNTS_TID


def verify_identity(raw_id_token: str, *, nonce: str) -> MicrosoftIdentity:
    try:
        key = _signing_key(jwt.get_unverified_header(raw_id_token).get("kid"))
        claims = jwt.decode(
            raw_id_token,
            key=jwt.PyJWK.from_dict(key, algorithm="RS256"),
            algorithms=["RS256"],
            audience=settings.microsoft_client_id,
            leeway=CLOCK_SKEW_SECONDS,
            options={"require": ["aud", "exp", "iat", "iss", "sub", "tid"]},
        )
    except jwt.PyJWTError as exc:
        raise SignInError("microsoft_failed", f"ID token rejected: {exc}") from exc
    _check_issuer(claims, key)
    if not matches(nonce, claims.get("nonce")):
        raise SignInError("microsoft_failed", "ID token nonce mismatch")
    return MicrosoftIdentity(
        sub=claims["sub"],
        email=_usable_email(claims.get("email")),
        email_is_verified=_email_is_verified(claims),
        name=str(claims.get("name") or "").strip()[:255] or None,
    )


# --- Matching a Microsoft user to an account ----------------------------------


def user_for_identity(db: Session, identity: MicrosoftIdentity) -> UserModel | None:
    """Find the account for a Microsoft user, or None if they are new. The caller commits.

    Accounts are keyed by Microsoft's ``sub``. The email is used only the first time,
    and only when Microsoft verified it.
    """
    user = db.scalar(select(UserModel).where(UserModel.microsoft_sub == identity.sub))
    if user is not None:
        return user
    if identity.email is None:
        raise SignInError("microsoft_no_email")
    if not identity.email_is_verified:
        # The same answer whether or not an account exists, so it reveals nothing.
        raise SignInError("microsoft_unverified_email")
    return connect_by_verified_email(
        db, provider=NAME, sub=identity.sub, email=identity.email
    )
