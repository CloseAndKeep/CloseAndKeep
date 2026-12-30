"""Repeat every OAuth write in the new oauth_* tables. Goes away when they take over.

The old mcp_oauth_* tables still decide everything. Call these before the commit, so both
tables change together. Each one saves the old row first and only then touches the new
tables: the backfill locks the old tables, so a write that waited for it sees its rows,
and the two never wait for each other.
"""

from __future__ import annotations

from uuid import uuid4

from sqlalchemy import JSON, DateTime, bindparam, select, text, update
from sqlalchemy.orm import Session

from .models import (
    McpOAuthAuthCodeModel,
    McpOAuthClientModel,
    McpOAuthTokenModel,
    OAuthAuthorizationCodeModel,
    OAuthTokenModel,
)

# Two requests can copy the same client at once; the second one does nothing.
_INSERT_CLIENT = text(
    "INSERT INTO oauth_clients"
    " (client_id, client_secret_hash, client_id_issued_at, client_metadata)"
    " VALUES (:client_id, :client_secret_hash, :client_id_issued_at, :client_metadata)"
    " ON CONFLICT (client_id) DO NOTHING"
).bindparams(
    bindparam("client_id_issued_at", type_=DateTime(timezone=True)),
    bindparam("client_metadata", type_=JSON),
)


def copy_client(db: Session, client_id: str) -> None:
    db.flush()
    old = db.scalars(
        select(McpOAuthClientModel).where(McpOAuthClientModel.client_id == client_id)
    ).one()
    db.execute(
        _INSERT_CLIENT,
        {
            "client_id": old.client_id,
            "client_secret_hash": old.client_secret_hash,
            "client_id_issued_at": old.created_at,
            "client_metadata": {
                "client_name": old.client_name,
                "redirect_uris": old.redirect_uris,
                "token_endpoint_auth_method": old.token_endpoint_auth_method,
            },
        },
    )


def copy_code(db: Session, old: McpOAuthAuthCodeModel) -> None:
    copy_client(db, old.client_id)
    db.add(
        OAuthAuthorizationCodeModel(
            user_id=old.user_id,
            client_id=old.client_id,
            grant_id=uuid4().hex,
            code_hash=old.code_hash,
            redirect_uri=old.redirect_uri,
            scope=old.scopes,
            resource=old.resource,
            code_challenge=old.code_challenge,
            code_challenge_method=old.code_challenge_method,
            issued_at=old.created_at,
        )
    )


def copy_token(db: Session, old: McpOAuthTokenModel, grant_id: str | None) -> None:
    """``grant_id`` is None when the code or token before this one was never copied."""
    copy_client(db, old.client_id)
    db.add(
        OAuthTokenModel(
            user_id=old.user_id,
            client_id=old.client_id,
            grant_id=grant_id or uuid4().hex,
            access_token_hash=old.access_token_hash,
            refresh_token_hash=old.refresh_token_hash,
            scope=old.scopes,
            resource=old.resource,
            issued_at=old.created_at,
            expires_at=old.access_expires_at,
            refresh_token_expires_at=old.refresh_expires_at,
        )
    )


def mark_code_used(db: Session, old: McpOAuthAuthCodeModel) -> str | None:
    """Return the code's grant_id, or None if the code was never copied."""
    db.flush()
    return db.scalar(
        update(OAuthAuthorizationCodeModel)
        .where(OAuthAuthorizationCodeModel.code_hash == old.code_hash)
        .values(used_at=old.used_at)
        .returning(OAuthAuthorizationCodeModel.grant_id)
    )


def _update_token(db: Session, old: McpOAuthTokenModel, **values) -> str | None:
    db.flush()
    return db.scalar(
        update(OAuthTokenModel)
        .where(OAuthTokenModel.access_token_hash == old.access_token_hash)
        .values(**values)
        .returning(OAuthTokenModel.grant_id)
    )


def mark_token_revoked(db: Session, old: McpOAuthTokenModel) -> str | None:
    """Return the token's grant_id, or None if the token was never copied."""
    return _update_token(
        db,
        old,
        access_token_revoked_at=old.revoked_at,
        refresh_token_revoked_at=old.revoked_at,
    )


def mark_token_used(db: Session, old: McpOAuthTokenModel) -> None:
    _update_token(db, old, last_used_at=old.last_used_at)
