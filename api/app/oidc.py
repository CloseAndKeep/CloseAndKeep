"""OpenID Connect steps shared by Google and Microsoft sign-in."""

from __future__ import annotations

import base64
import json
from dataclasses import asdict, dataclass
from hashlib import sha256
from secrets import compare_digest, token_urlsafe

from .config import settings
from .web_urls import safe_next_path, web_origin

SCOPES = "openid email profile"
STATE_TTL_SECONDS = 600
# The web app proxies this prefix to the API (see web/next.config.mjs).
WEB_PROXY_PREFIX = "/__cak_api"
HTTP_TIMEOUT_SECONDS = 10
CLOCK_SKEW_SECONDS = 10


class SignInError(Exception):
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
    # Set when a signed-in user is connecting a provider from Profile.
    link_user_id: int | None = None


def redirect_uri(origin: str, provider: str) -> str:
    """Must exactly match a redirect URI registered with the provider."""
    path = f"/auth/{provider}/callback"
    if settings.app_env.lower() == "production":
        return f"{origin}{WEB_PROXY_PREFIX}{path}"
    return f"{settings.api_base_url.rstrip('/')}{path}"


def state_cookie_name(provider: str) -> str:
    """Browsers let only this exact host set a ``__Host-`` cookie, not a subdomain.

    The prefix requires ``Secure``, so local http development goes without it. Each
    provider has its own cookie, so a response from one cannot finish the other's.
    """
    name = f"closeandkeep_{provider}_signin"
    return f"__Host-{name}" if settings.session_cookie_secure else name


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


def authorization_params(pending: PendingSignIn, *, provider: str, client_id: str) -> dict[str, str]:
    return {
        "client_id": client_id,
        "response_type": "code",
        "scope": SCOPES,
        "redirect_uri": redirect_uri(pending.origin, provider),
        "state": pending.state,
        "nonce": pending.nonce,
        "code_challenge": code_challenge(pending.code_verifier),
        "code_challenge_method": "S256",
        # Always show which account is being used.
        "prompt": "select_account",
    }


def code_challenge(code_verifier: str) -> str:
    """PKCE S256 challenge (RFC 7636 section 4.2)."""
    digest = sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
