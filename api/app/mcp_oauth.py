"""MCP Connect OAuth 2.1 authorization server helpers (PKCE, DCR, hashed tokens)."""

from __future__ import annotations

import base64
import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from typing import Annotated, NoReturn
from urllib.parse import urlencode, urlparse
from uuid import uuid4

from fastapi import HTTPException
from pydantic import (
    AnyHttpUrl,
    BaseModel,
    StringConstraints,
    TypeAdapter,
    UrlConstraints,
    ValidationError,
)
from sqlalchemy import Row, func, or_, select, update
from sqlalchemy.orm import Session

from .config import settings
from .mcp_client_metadata import ClientMetadataUnavailable, fetch_client_metadata
from .models import (
    OAuthAuthorizationCodeModel,
    OAuthClientModel,
    OAuthTokenModel,
    UserModel,
)

logger = logging.getLogger(__name__)

ACCESS_TOKEN_PREFIX = "mct_"
REFRESH_TOKEN_PREFIX = "mcr_"
AUTH_CODE_TTL = timedelta(minutes=10)
ACCESS_TOKEN_TTL = timedelta(hours=1)
REFRESH_TOKEN_TTL = timedelta(days=30)
DRAFT_TTL = timedelta(minutes=10)

SCOPES_SUPPORTED = ("orders:read", "orders:write")
DEFAULT_SCOPES = "orders:read orders:write"


def mcp_resource_url() -> str:
    return f"{settings.api_base_url.rstrip('/')}/mcp"


def as_issuer() -> str:
    return settings.api_base_url.rstrip("/")


def authorization_endpoint() -> str:
    return f"{settings.web_base_url.rstrip('/')}/oauth/mcp/authorize"


def hash_secret(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _as_utc(value: datetime) -> datetime:
    """SQLite often returns naive datetimes; normalize before compare."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def user_eligible_for_mcp(user: UserModel) -> bool:
    return user.email_verified_at is not None


def eligibility_error(user: UserModel) -> str | None:
    if user.email_verified_at is None:
        return "Log in again to confirm your email before connecting an AI."
    return None


def normalize_scopes(scope: str | None) -> str:
    if not scope or not scope.strip():
        return DEFAULT_SCOPES
    requested = {part for part in scope.split() if part}
    unknown = requested - set(SCOPES_SUPPORTED)
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported scope(s): {', '.join(sorted(unknown))}",
        )
    # Always grant both for v1 once any valid scope is requested.
    return DEFAULT_SCOPES


def _is_loopback(host: str) -> bool:
    return host in {"localhost", "127.0.0.1", "[::1]", "::1"}


def redirect_uri_allowed(registered: list[str], redirect_uri: str) -> bool:
    if redirect_uri in registered:
        return True
    # Claude Desktop / Code: port-agnostic localhost / 127.0.0.1 match.
    try:
        parsed = urlparse(redirect_uri)
    except Exception:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    if not _is_loopback(host):
        return False
    for allowed in registered:
        try:
            other = urlparse(allowed)
        except Exception:
            continue
        other_host = (other.hostname or "").lower()
        if not _is_loopback(other_host):
            continue
        if other.path == parsed.path and other.scheme == parsed.scheme:
            return True
    return False


# The same URL rules browsers use. Keep an empty path so the round-trip check works.
_URL = TypeAdapter(Annotated[AnyHttpUrl, UrlConstraints(preserve_empty_path=True)])

# Hosts that really belong to the assistants we name on the consent page.
_TRUSTED_REDIRECT_HOSTS = {
    "claude.ai": "Claude",
    "claude.com": "Claude",
    "chatgpt.com": "ChatGPT",
    "cursor.com": "Cursor",
    "www.cursor.com": "Cursor",
}


def redirect_host(uri: str) -> str | None:
    """Host a browser would go to, or None if the URL is not safe to use.

    A URL the parser had to rewrite is refused: other code could read it differently.
    """
    try:
        url = _URL.validate_python(uri)
    except ValidationError:
        return None
    if str(url) != uri or url.username is not None or url.password is not None or "#" in uri:
        return None
    host = (url.host or "").strip("[]")
    # Plain http is only for apps on the user's own computer.
    return host if url.scheme == "https" or _is_loopback(host) else None


def is_local_redirect(redirect_uri: str) -> bool:
    return _is_loopback(redirect_host(redirect_uri) or "")


def redirect_label(redirect_uri: str) -> str:
    """Name an app by where it receives the code, never by what it calls itself."""
    host = redirect_host(redirect_uri)
    if host is None:
        return "unknown app"
    if _is_loopback(host):
        return "an app on your computer"
    return _TRUSTED_REDIRECT_HOSTS.get(host, host)


def protected_resource_metadata() -> dict:
    resource = mcp_resource_url()
    return {
        "resource": resource,
        "authorization_servers": [as_issuer()],
        "scopes_supported": list(SCOPES_SUPPORTED),
        "resource_documentation": f"{settings.web_base_url.rstrip('/')}/developers/ai",
        "bearer_methods_supported": ["header"],
    }


def authorization_server_metadata() -> dict:
    issuer = as_issuer()
    return {
        "issuer": issuer,
        "authorization_endpoint": authorization_endpoint(),
        "token_endpoint": f"{issuer}/oauth/token",
        "registration_endpoint": f"{issuer}/oauth/register",
        "revocation_endpoint": f"{issuer}/oauth/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
        "scopes_supported": list(SCOPES_SUPPORTED),
        "client_id_metadata_document_supported": True,
        "authorization_response_iss_parameter_supported": True,
    }


def register_client(
    *,
    db: Session,
    client_name: str | None,
    redirect_uris: list[str],
    token_endpoint_auth_method: str | None = None,
) -> dict:
    if not redirect_uris:
        raise HTTPException(status_code=400, detail="redirect_uris required")
    for uri in redirect_uris:
        if redirect_host(uri) is None:
            raise HTTPException(status_code=400, detail=f"Invalid redirect_uri: {uri}")
    method = (token_endpoint_auth_method or "none").strip() or "none"
    if method not in {"none", "client_secret_post"}:
        raise HTTPException(status_code=400, detail="Unsupported token_endpoint_auth_method")

    client_id = f"mcp_{token_urlsafe(24)}"
    client_secret: str | None = None
    secret_hash: str | None = None
    if method == "client_secret_post":
        client_secret = token_urlsafe(32)
        secret_hash = hash_secret(client_secret)

    metadata = {
        "client_name": (client_name or "MCP client").strip()[:255] or "MCP client",
        "redirect_uris": redirect_uris,
        "token_endpoint_auth_method": method,
    }
    db.add(
        OAuthClientModel(
            client_id=client_id,
            client_secret_hash=secret_hash,
            client_id_issued_at=datetime.now(UTC),
            client_metadata=metadata,
        )
    )
    db.commit()

    body: dict = {
        "client_id": client_id,
        **metadata,
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
    }
    if client_secret:
        body["client_secret"] = client_secret
    return body


def get_client(db: Session, client_id: str) -> OAuthClientModel | None:
    return db.scalar(select(OAuthClientModel).where(OAuthClientModel.client_id == client_id))


def _is_metadata_url(client_id: str) -> bool:
    """Client Identifier URL rules: https and a real path. redirect_host covers the rest."""
    return (
        len(client_id) <= 128
        and redirect_host(client_id) is not None
        and urlparse(client_id).path not in {"", "/"}
    )


class ClientDocument(BaseModel):
    """The parts of a Client ID Metadata Document we rely on."""

    # Plain strings: both must be compared exactly, and URL types would rewrite them.
    client_id: str
    redirect_uris: list[str]
    client_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    token_endpoint_auth_method: str = "none"
    # Replaces the singular field above, which older documents still use.
    token_endpoint_auth_methods_supported: list[str] | None = None
    grant_types: list[str] = ["authorization_code"]
    response_types: list[str] = ["code"]

    def is_usable_by(self, client_id: str) -> bool:
        methods = self.token_endpoint_auth_methods_supported
        if methods is None:
            methods = [self.token_endpoint_auth_method]
        return (
            self.client_id == client_id
            and "none" in methods
            and "authorization_code" in self.grant_types
            and "code" in self.response_types
        )


def verify_client(db: Session, *, client_id: str, redirect_uri: str) -> OAuthClientModel:
    """Return the client only if redirect_uri really belongs to it. Does not write."""
    if redirect_host(redirect_uri) is None:
        raise HTTPException(status_code=400, detail="This Connect link has an invalid redirect_uri.")

    client = get_client(db, client_id)
    if not client_id.startswith("https://"):
        if client is None:
            raise HTTPException(status_code=400, detail="Unknown client_id")
        if not redirect_uri_allowed(client.client_metadata["redirect_uris"], redirect_uri):
            raise HTTPException(status_code=400, detail="redirect_uri not registered")
        return client

    # Client ID Metadata Document: only the document says which redirects are allowed.
    # Stored redirect_uris are ignored: older rows learned them from the request.
    if not _is_metadata_url(client_id):
        raise HTTPException(status_code=400, detail="Invalid client_id")
    try:
        document = ClientDocument.model_validate(fetch_client_metadata(client_id))
    except ClientMetadataUnavailable:
        raise HTTPException(
            status_code=400,
            detail="We could not verify the app asking to connect. Please try again.",
        ) from None
    except ValidationError:
        document = None
    if (
        document is None
        or not document.is_usable_by(client_id)
        or not redirect_uri_allowed(document.redirect_uris, redirect_uri)
    ):
        raise HTTPException(
            status_code=400,
            detail="This Connect link does not match the app it claims to be from.",
        )
    return client or OAuthClientModel(
        client_id=client_id,
        client_id_issued_at=datetime.now(UTC),
        client_metadata={
            "client_name": client_id,
            "redirect_uris": [],
            "token_endpoint_auth_method": "none",
        },
    )


def create_auth_code(
    *,
    db: Session,
    user: UserModel,
    client_id: str,
    redirect_uri: str,
    scopes: str,
    resource: str,
    code_challenge: str,
    code_challenge_method: str,
) -> str:
    if code_challenge_method != "S256":
        raise HTTPException(status_code=400, detail="Only S256 PKCE is supported")
    if resource.rstrip("/") != mcp_resource_url().rstrip("/"):
        raise HTTPException(
            status_code=400,
            detail=f"resource must be {mcp_resource_url()}",
        )
    err = eligibility_error(user)
    if err:
        raise HTTPException(status_code=403, detail=err)

    client = verify_client(db, client_id=client_id, redirect_uri=redirect_uri)
    db.add(client)
    db.flush()  # The code's foreign key needs the client to exist.

    raw_code = token_urlsafe(32)
    db.add(
        OAuthAuthorizationCodeModel(
            user_id=user.id,
            client_id=client.client_id,
            grant_id=uuid4().hex,
            code_hash=hash_secret(raw_code),
            redirect_uri=redirect_uri,
            scope=normalize_scopes(scopes),
            resource=mcp_resource_url(),
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            issued_at=datetime.now(UTC),
        )
    )
    db.commit()
    return raw_code


def build_redirect_url(
    *,
    redirect_uri: str,
    code: str,
    state: str | None,
) -> str:
    params = {"code": code, "iss": as_issuer()}
    if state:
        params["state"] = state
    sep = "&" if "?" in redirect_uri else "?"
    return f"{redirect_uri}{sep}{urlencode(params)}"


def _verify_pkce(code_verifier: str, code_challenge: str) -> bool:
    digest = hashlib.sha256(code_verifier.encode("utf-8")).digest()
    computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return computed == code_challenge


def _issue_token_pair(
    *,
    db: Session,
    user_id: int,
    client_id: str,
    grant_id: str,
    scope: str,
    resource: str,
) -> dict:
    """Commits together with whatever the caller did to use up the code or old token."""
    access_raw = f"{ACCESS_TOKEN_PREFIX}{token_urlsafe(32)}"
    refresh_raw = f"{REFRESH_TOKEN_PREFIX}{token_urlsafe(32)}"
    now = datetime.now(UTC)
    db.add(
        OAuthTokenModel(
            user_id=user_id,
            client_id=client_id,
            grant_id=grant_id,
            access_token_hash=hash_secret(access_raw),
            refresh_token_hash=hash_secret(refresh_raw),
            scope=scope,
            resource=resource,
            issued_at=now,
            expires_at=now + ACCESS_TOKEN_TTL,
            refresh_token_expires_at=now + REFRESH_TOKEN_TTL,
        )
    )
    db.commit()
    return {
        "access_token": access_raw,
        "token_type": "Bearer",
        "expires_in": int(ACCESS_TOKEN_TTL.total_seconds()),
        "refresh_token": refresh_raw,
        "scope": scope,
        "resource": resource,
    }


def _lock_grant(db: Session, grant_id: str) -> None:
    """Make a refresh and a revocation of the same connection wait for each other.

    Locks the connection's first token, which stays the same. Without this, a refresh
    running at the same moment as a revocation could leave its new token working.
    """
    db.scalar(
        select(OAuthTokenModel.id)
        .where(OAuthTokenModel.grant_id == grant_id)
        .order_by(OAuthTokenModel.id)
        .limit(1)
        .with_for_update()
    )


def _revoke_tokens(db: Session, *where) -> int:
    """Revoke the matching tokens that still work. Returns how many there were."""
    now = datetime.now(UTC)
    return db.execute(
        update(OAuthTokenModel)
        .where(OAuthTokenModel.refresh_token_revoked_at.is_(None), *where)
        .values(access_token_revoked_at=now, refresh_token_revoked_at=now)
    ).rowcount


def _end_grant(db: Session, grant_id: str) -> None:
    _lock_grant(db, grant_id)
    _revoke_tokens(db, OAuthTokenModel.grant_id == grant_id)
    db.commit()


def _refuse(what: str, reason: str, client_id: str, grant_id: str | None = None) -> NoReturn:
    """Log the reason. The app is only told invalid_grant."""
    # %r keeps a client_id with line breaks on one line.
    logger.warning(
        "OAuth %s refused: %s (client_id=%r, grant_id=%s)", what, reason, client_id, grant_id
    )
    raise HTTPException(status_code=400, detail="invalid_grant")


def _refuse_used(
    db: Session, what: str, client_id: str, grant_id: str, used_at: datetime
) -> NoReturn:
    """The connection keeps working: a working app may just have sent the same request twice."""
    now = datetime.now(UTC)
    active = db.scalar(
        select(OAuthTokenModel.id)
        .where(
            OAuthTokenModel.grant_id == grant_id,
            OAuthTokenModel.refresh_token_revoked_at.is_(None),
            OAuthTokenModel.refresh_token_expires_at > now,
        )
        .limit(1)
    )
    reason = "connection already ended"
    if active is not None:
        seconds = int((now - _as_utc(used_at)).total_seconds())
        reason = f"already used {seconds} seconds ago, connection still active"
    _refuse(what, reason, client_id, grant_id)


def exchange_authorization_code(
    *,
    db: Session,
    code: str,
    client_id: str,
    redirect_uri: str,
    code_verifier: str,
    resource: str | None,
    client_secret: str | None = None,
) -> dict:
    client = get_client(db, client_id)
    if client is None:
        raise HTTPException(status_code=401, detail="invalid_client")
    if client.client_metadata["token_endpoint_auth_method"] == "client_secret_post":
        if not client_secret or not client.client_secret_hash:
            raise HTTPException(status_code=401, detail="invalid_client")
        if hash_secret(client_secret) != client.client_secret_hash:
            raise HTTPException(status_code=401, detail="invalid_client")

    record = db.scalar(
        select(OAuthAuthorizationCodeModel).where(
            OAuthAuthorizationCodeModel.code_hash == hash_secret(code)
        )
    )
    if record is None:
        _refuse("code", "unknown", client_id)
    if record.client_id != client.client_id:
        _refuse("code", "belongs to another client", client_id, record.grant_id)
    if record.used_at is not None:
        _refuse_used(db, "code", client_id, record.grant_id, record.used_at)
    if _as_utc(record.issued_at) + AUTH_CODE_TTL <= datetime.now(UTC):
        _refuse("code", "expired", client_id, record.grant_id)
    if record.redirect_uri != redirect_uri:
        _refuse("code", "redirect_uri does not match", client_id, record.grant_id)
    if not _verify_pkce(code_verifier, record.code_challenge):
        _refuse("code", "code_verifier does not match", client_id, record.grant_id)

    expected_resource = mcp_resource_url()
    if resource and resource.rstrip("/") != expected_resource.rstrip("/"):
        raise HTTPException(status_code=400, detail="invalid_target")
    if record.resource.rstrip("/") != expected_resource.rstrip("/"):
        raise HTTPException(status_code=400, detail="invalid_target")

    user = db.get(UserModel, record.user_id)
    if user is None or not user_eligible_for_mcp(user):
        _refuse("code", "user can't connect apps", client_id, record.grant_id)

    # Of two requests at the same moment, only one finds the code unused.
    claimed = db.execute(
        update(OAuthAuthorizationCodeModel)
        .where(
            OAuthAuthorizationCodeModel.id == record.id,
            OAuthAuthorizationCodeModel.used_at.is_(None),
        )
        .values(used_at=datetime.now(UTC))
    )
    if not claimed.rowcount:
        db.rollback()  # Read the row again: the other request just changed it.
        _refuse_used(db, "code", client_id, record.grant_id, record.used_at)

    return _issue_token_pair(
        db=db,
        user_id=record.user_id,
        client_id=record.client_id,
        grant_id=record.grant_id,
        scope=record.scope,
        resource=expected_resource,
    )


def refresh_access_token(
    *,
    db: Session,
    refresh_token: str,
    client_id: str,
    resource: str | None = None,
    client_secret: str | None = None,
) -> dict:
    client = get_client(db, client_id)
    if client is None:
        raise HTTPException(status_code=401, detail="invalid_client")
    if client.client_metadata["token_endpoint_auth_method"] == "client_secret_post":
        if not client_secret or hash_secret(client_secret) != client.client_secret_hash:
            raise HTTPException(status_code=401, detail="invalid_client")

    record = db.scalar(
        select(OAuthTokenModel).where(
            OAuthTokenModel.refresh_token_hash == hash_secret(refresh_token)
        )
    )
    what = "refresh token"
    if record is None:
        _refuse(what, "unknown", client_id)
    if record.client_id != client.client_id:
        _refuse(what, "belongs to another client", client_id, record.grant_id)
    if record.refresh_token_revoked_at is not None:
        _refuse_used(db, what, client_id, record.grant_id, record.refresh_token_revoked_at)
    if _as_utc(record.refresh_token_expires_at) <= datetime.now(UTC):
        _refuse(what, "expired", client_id, record.grant_id)

    expected = mcp_resource_url()
    if resource and resource.rstrip("/") != expected.rstrip("/"):
        raise HTTPException(status_code=400, detail="invalid_target")

    # Rotate: revoke old pair, issue new. Of two requests at the same moment, only one
    # finds the old pair still working.
    _lock_grant(db, record.grant_id)
    if not _revoke_tokens(db, OAuthTokenModel.id == record.id):
        db.rollback()  # Read the row again: the other request just changed it.
        _refuse_used(db, what, client_id, record.grant_id, record.refresh_token_revoked_at)

    return _issue_token_pair(
        db=db,
        user_id=record.user_id,
        client_id=record.client_id,
        grant_id=record.grant_id,
        scope=record.scope,
        resource=expected,
    )


def revoke_token(*, db: Session, token: str, client_id: str | None = None) -> None:
    token_hash = hash_secret(token.strip())
    record = db.scalar(
        select(OAuthTokenModel).where(
            or_(
                OAuthTokenModel.access_token_hash == token_hash,
                OAuthTokenModel.refresh_token_hash == token_hash,
            )
        )
    )
    if record is None or record.refresh_token_revoked_at is not None:
        return
    if client_id and record.client_id != client_id:
        return
    _end_grant(db, record.grant_id)


@dataclass
class McpAuthContext:
    user: UserModel
    scopes: set[str]
    client_id: str


def authenticate_mcp_bearer(raw_token: str, db: Session) -> McpAuthContext | None:
    record = db.scalar(
        select(OAuthTokenModel).where(
            OAuthTokenModel.access_token_hash == hash_secret(raw_token.strip())
        )
    )
    if record is None or record.access_token_revoked_at is not None:
        return None
    if _as_utc(record.expires_at) <= datetime.now(UTC):
        return None
    if record.resource.rstrip("/") != mcp_resource_url().rstrip("/"):
        return None
    user = db.get(UserModel, record.user_id)
    if user is None or not user_eligible_for_mcp(user):
        return None
    record.last_used_at = datetime.now(UTC)
    db.commit()
    return McpAuthContext(
        user=user,
        scopes=set(record.scope.split()),
        client_id=record.client_id,
    )


def list_user_grants(db: Session, user_id: int) -> list[Row]:
    """One row for each connection that still works, newest first."""
    live = select(OAuthTokenModel.grant_id).where(
        OAuthTokenModel.user_id == user_id,
        OAuthTokenModel.refresh_token_revoked_at.is_(None),
        OAuthTokenModel.refresh_token_expires_at > datetime.now(UTC),
    )
    connected_at = func.min(OAuthTokenModel.issued_at).label("connected_at")
    return list(
        db.execute(
            select(
                OAuthTokenModel.grant_id,
                OAuthTokenModel.client_id,
                OAuthTokenModel.scope,
                connected_at,
                func.max(OAuthTokenModel.last_used_at).label("last_used_at"),
                func.max(OAuthTokenModel.expires_at).label("access_expires_at"),
            )
            .where(OAuthTokenModel.grant_id.in_(live))
            .group_by(OAuthTokenModel.grant_id, OAuthTokenModel.client_id, OAuthTokenModel.scope)
            .order_by(connected_at.desc())
        )
    )


def revoke_grant(*, db: Session, user: UserModel, grant_id: str) -> None:
    owned = db.scalar(
        select(OAuthTokenModel.id)
        .where(OAuthTokenModel.grant_id == grant_id, OAuthTokenModel.user_id == user.id)
        .limit(1)
    )
    if owned is None:
        raise HTTPException(status_code=404, detail="Connection not found.")
    _end_grant(db, grant_id)


def client_label(db: Session, client_id: str) -> str:
    client = get_client(db, client_id)
    if client is None or client_id.startswith("https://"):
        return client_id
    # Registration is open to anyone, so the client_name it stored proves nothing.
    redirect_uris = client.client_metadata["redirect_uris"]
    labels = {redirect_label(uri) for uri in redirect_uris}
    if len(labels) == 1:
        return labels.pop()
    return ", ".join(sorted({redirect_host(uri) or "unknown" for uri in redirect_uris}))
