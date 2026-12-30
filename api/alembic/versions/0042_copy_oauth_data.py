"""copy live OAuth data into the new tables

Copies every client, the codes that can still be used and the tokens that can still be
refreshed. Safe to run again: rows already copied are skipped.

Revision ID: 0042_copy_oauth_data
Revises: 0041_oauth_tables
Create Date: 2026-12-29
"""
import logging
from datetime import UTC, datetime
from typing import Sequence, Union
from uuid import uuid4

from alembic import op
import sqlalchemy as sa


revision: str = "0042_copy_oauth_data"
down_revision: Union[str, None] = "0041_oauth_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.copy_oauth_data")

TIME = sa.DateTime(timezone=True)


def _table(name: str, *columns: str, **typed_columns) -> sa.TableClause:
    return sa.table(
        name,
        *(sa.column(c) for c in columns),
        *(sa.column(c, type_) for c, type_ in typed_columns.items()),
    )


old_clients = _table(
    "mcp_oauth_clients",
    "client_id",
    "client_secret_hash",
    "client_name",
    "token_endpoint_auth_method",
    redirect_uris=sa.JSON(),
    created_at=TIME,
)
old_codes = _table(
    "mcp_oauth_auth_codes",
    "code_hash",
    "client_id",
    "user_id",
    "redirect_uri",
    "scopes",
    "resource",
    "code_challenge",
    "code_challenge_method",
    created_at=TIME,
    expires_at=TIME,
    used_at=TIME,
)
old_tokens = _table(
    "mcp_oauth_tokens",
    "access_token_hash",
    "refresh_token_hash",
    "client_id",
    "user_id",
    "scopes",
    "resource",
    created_at=TIME,
    access_expires_at=TIME,
    refresh_expires_at=TIME,
    revoked_at=TIME,
    last_used_at=TIME,
)
new_clients = _table(
    "oauth_clients",
    "client_id",
    "client_secret_hash",
    client_id_issued_at=TIME,
    client_metadata=sa.JSON(),
)
new_codes = _table(
    "oauth_authorization_codes",
    "user_id",
    "client_id",
    "grant_id",
    "code_hash",
    "redirect_uri",
    "scope",
    "resource",
    "code_challenge",
    "code_challenge_method",
    issued_at=TIME,
    used_at=TIME,
)
new_tokens = _table(
    "oauth_tokens",
    "user_id",
    "client_id",
    "grant_id",
    "access_token_hash",
    "refresh_token_hash",
    "scope",
    "resource",
    issued_at=TIME,
    expires_at=TIME,
    refresh_token_expires_at=TIME,
    access_token_revoked_at=TIME,
    refresh_token_revoked_at=TIME,
    last_used_at=TIME,
)


def _insert(conn, table: sa.TableClause, rows: list[dict]) -> None:
    if rows:
        conn.execute(table.insert(), rows)
    logger.info("%s: copied %d", table.name, len(rows))


def upgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name == "postgresql":
        # The live app keeps running. Make its writes wait until the copy is committed, so a
        # token revoked meanwhile is revoked in both tables. Reads are not blocked.
        conn.execute(
            sa.text(
                "LOCK TABLE mcp_oauth_clients, mcp_oauth_auth_codes, mcp_oauth_tokens"
                " IN SHARE ROW EXCLUSIVE MODE"
            )
        )
    now = datetime.now(UTC)

    clients = conn.execute(
        sa.select(old_clients).where(
            old_clients.c.client_id.not_in(sa.select(new_clients.c.client_id))
        )
    ).all()
    _insert(
        conn,
        new_clients,
        [
            {
                "client_id": old.client_id,
                "client_secret_hash": old.client_secret_hash,
                "client_id_issued_at": old.created_at,
                "client_metadata": {
                    "client_name": old.client_name,
                    "redirect_uris": old.redirect_uris,
                    "token_endpoint_auth_method": old.token_endpoint_auth_method,
                },
            }
            for old in clients
        ],
    )

    codes = conn.execute(
        sa.select(old_codes).where(
            old_codes.c.used_at.is_(None),
            old_codes.c.expires_at > now,
            old_codes.c.code_hash.not_in(sa.select(new_codes.c.code_hash)),
            # The old tables never required the client to exist; the new ones do.
            old_codes.c.client_id.in_(sa.select(new_clients.c.client_id)),
        )
    ).all()
    _insert(
        conn,
        new_codes,
        [
            {
                "user_id": old.user_id,
                "client_id": old.client_id,
                "grant_id": uuid4().hex,
                "code_hash": old.code_hash,
                "redirect_uri": old.redirect_uri,
                "scope": old.scopes,
                "resource": old.resource,
                "code_challenge": old.code_challenge,
                "code_challenge_method": old.code_challenge_method,
                "issued_at": old.created_at,
            }
            for old in codes
        ],
    )

    tokens = conn.execute(
        sa.select(old_tokens).where(
            old_tokens.c.revoked_at.is_(None),
            old_tokens.c.refresh_expires_at > now,
            old_tokens.c.access_token_hash.not_in(sa.select(new_tokens.c.access_token_hash)),
            old_tokens.c.client_id.in_(sa.select(new_clients.c.client_id)),
        )
    ).all()
    _insert(
        conn,
        new_tokens,
        [
            {
                "user_id": old.user_id,
                "client_id": old.client_id,
                "grant_id": uuid4().hex,
                "access_token_hash": old.access_token_hash,
                "refresh_token_hash": old.refresh_token_hash,
                "scope": old.scopes,
                "resource": old.resource,
                "issued_at": old.created_at,
                "expires_at": old.access_expires_at,
                "refresh_token_expires_at": old.refresh_expires_at,
                "last_used_at": old.last_used_at,
            }
            for old in tokens
        ],
    )

    # Rows copied earlier can be out of date if the app was rolled back for a while.
    used_at = sa.select(old_codes.c.used_at).where(
        old_codes.c.code_hash == new_codes.c.code_hash, old_codes.c.used_at.is_not(None)
    )
    used = conn.execute(
        new_codes.update()
        .where(new_codes.c.used_at.is_(None), used_at.exists())
        .values(used_at=used_at.scalar_subquery())
    )
    revoked_at = sa.select(old_tokens.c.revoked_at).where(
        old_tokens.c.access_token_hash == new_tokens.c.access_token_hash,
        old_tokens.c.revoked_at.is_not(None),
    )
    revoked = conn.execute(
        new_tokens.update()
        .where(new_tokens.c.refresh_token_revoked_at.is_(None), revoked_at.exists())
        .values(
            access_token_revoked_at=revoked_at.scalar_subquery(),
            refresh_token_revoked_at=revoked_at.scalar_subquery(),
        )
    )
    logger.info("marked %d codes used and %d tokens revoked", used.rowcount, revoked.rowcount)


def downgrade() -> None:
    pass
