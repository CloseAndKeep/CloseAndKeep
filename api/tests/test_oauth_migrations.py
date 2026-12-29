"""The OAuth table migrations, run on an empty SQLite database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

SCRIPTS = ScriptDirectory(str(Path(__file__).resolve().parent.parent / "alembic"))
NEW_TABLES = {"oauth_clients", "oauth_authorization_codes", "oauth_tokens"}


@pytest.fixture
def conn():
    from app.models import UserModel

    engine = sa.create_engine("sqlite://")
    with engine.connect() as connection:
        UserModel.__table__.create(connection)
        yield connection
    engine.dispose()


def _run(conn, revision: str, direction: str = "upgrade") -> None:
    with Operations.context(MigrationContext.configure(conn)):
        getattr(SCRIPTS.get_revision(revision).module, direction)()


def _tables(conn) -> set[str]:
    return set(sa.inspect(conn).get_table_names())


def test_there_is_one_migration_head():
    assert len(SCRIPTS.get_heads()) == 1


def test_new_tables_match_the_models(conn):
    from app.db import Base

    _run(conn, "0041_oauth_tables")
    context = MigrationContext.configure(
        conn,
        opts={
            "include_name": lambda name, kind, _parents: kind != "table" or name in NEW_TABLES,
            "include_object": lambda _obj, name, kind, _reflected, _other: (
                kind != "table" or name in NEW_TABLES
            ),
        },
    )
    assert compare_metadata(context, Base.metadata) == []

    _run(conn, "0041_oauth_tables", "downgrade")
    assert _tables(conn) == {"users"}


# --- Copying the old data ----------------------------------------------------

NOW = datetime.now(UTC)
LATER = NOW + timedelta(days=1)
EARLIER = NOW - timedelta(days=1)


def _reflect(conn, table: str) -> sa.Table:
    return sa.Table(table, sa.MetaData(), autoload_with=conn)


def _insert(conn, table: str, **values) -> None:
    conn.execute(_reflect(conn, table).insert().values(**values))


def _old_client(conn, client_id: str, **values) -> None:
    _insert(
        conn,
        "mcp_oauth_clients",
        client_id=client_id,
        client_name="App",
        redirect_uris=["https://app.example/cb"],
        token_endpoint_auth_method="none",
        created_at=EARLIER,
        **values,
    )


def _old_code(conn, name: str, *, client_id: str = "app", expires_at=LATER, used_at=None) -> None:
    _insert(
        conn,
        "mcp_oauth_auth_codes",
        code_hash=name,
        client_id=client_id,
        user_id=1,
        redirect_uri="https://app.example/cb",
        scopes="orders:read",
        resource="https://api.example/mcp",
        code_challenge="challenge",
        code_challenge_method="S256",
        expires_at=expires_at,
        used_at=used_at,
        created_at=EARLIER,
    )


def _old_token(conn, name: str, *, client_id: str = "app", expires_at=LATER, revoked_at=None):
    _insert(
        conn,
        "mcp_oauth_tokens",
        access_token_hash=f"access-{name}",
        refresh_token_hash=f"refresh-{name}",
        client_id=client_id,
        user_id=1,
        scopes="orders:read",
        resource="https://api.example/mcp",
        access_expires_at=EARLIER,
        refresh_expires_at=expires_at,
        revoked_at=revoked_at,
        last_used_at=EARLIER,
        created_at=EARLIER,
    )


def _all(conn, table: str) -> list:
    reflected = _reflect(conn, table)
    return conn.execute(sa.select(reflected).order_by(reflected.c.id)).all()


@pytest.fixture
def old_data(conn):
    # SQLite has no now(); every row here sets created_at itself.
    conn.connection.driver_connection.create_function("now", 0, lambda: None)
    _run(conn, "0029_mcp_oauth")
    _run(conn, "0041_oauth_tables")
    _insert(conn, "users", id=1, email="seller@example.com", role="user", auto_order_enabled=False)
    _old_client(conn, "app", client_secret_hash="secret")
    return conn


def test_live_data_is_copied(old_data):
    conn = old_data
    _old_code(conn, "good")
    _old_code(conn, "used", used_at=NOW)
    _old_code(conn, "expired", expires_at=EARLIER)
    _old_token(conn, "good")
    _old_token(conn, "good2")
    _old_token(conn, "revoked", revoked_at=NOW)
    _old_token(conn, "expired", expires_at=EARLIER)
    _old_code(conn, "no-client", client_id="gone")
    _old_token(conn, "no-client", client_id="gone")

    _run(conn, "0042_copy_oauth_data")

    earlier, later = EARLIER.replace(tzinfo=None), LATER.replace(tzinfo=None)
    (client,) = _all(conn, "oauth_clients")
    assert client[1:] == (
        "app",
        "secret",
        earlier,
        {
            "client_name": "App",
            "redirect_uris": ["https://app.example/cb"],
            "token_endpoint_auth_method": "none",
        },
    )
    (code,) = _all(conn, "oauth_authorization_codes")
    assert code._mapping == {
        "id": 1,
        "user_id": 1,
        "client_id": "app",
        "grant_id": code.grant_id,
        "code_hash": "good",
        "redirect_uri": "https://app.example/cb",
        "scope": "orders:read",
        "resource": "https://api.example/mcp",
        "code_challenge": "challenge",
        "code_challenge_method": "S256",
        "issued_at": earlier,
        "used_at": None,
    }
    token, token2 = _all(conn, "oauth_tokens")
    assert token._mapping == {
        "id": 1,
        "user_id": 1,
        "client_id": "app",
        "grant_id": token.grant_id,
        "access_token_hash": "access-good",
        "refresh_token_hash": "refresh-good",
        "scope": "orders:read",
        "resource": "https://api.example/mcp",
        "issued_at": earlier,
        "expires_at": earlier,
        "refresh_token_expires_at": later,
        "access_token_revoked_at": None,
        "refresh_token_revoked_at": None,
        "last_used_at": earlier,
    }
    grants = {code.grant_id, token.grant_id, token2.grant_id}
    assert len(grants) == 3 and all(len(grant) == 32 for grant in grants)


def test_running_it_again_only_adds_what_is_missing(old_data):
    conn = old_data
    _old_code(conn, "one")
    _old_token(conn, "one")
    _run(conn, "0042_copy_oauth_data")
    before = [_all(conn, table) for table in sorted(NEW_TABLES)]
    _run(conn, "0042_copy_oauth_data", "downgrade")
    _run(conn, "0042_copy_oauth_data")
    assert [_all(conn, table) for table in sorted(NEW_TABLES)] == before

    _old_client(conn, "app2")
    _old_token(conn, "two", client_id="app2")
    _run(conn, "0042_copy_oauth_data")
    assert [c.client_id for c in _all(conn, "oauth_clients")] == ["app", "app2"]
    tokens = _all(conn, "oauth_tokens")
    assert [t.access_token_hash for t in tokens] == ["access-one", "access-two"]


def test_copied_rows_catch_up_with_used_codes_and_revoked_tokens(old_data):
    conn = old_data
    for name in ("one", "two"):
        _old_code(conn, name)
        _old_token(conn, name)
    _run(conn, "0042_copy_oauth_data")
    codes = _reflect(conn, "mcp_oauth_auth_codes")
    conn.execute(codes.update().where(codes.c.code_hash == "one").values(used_at=NOW))
    tokens = _reflect(conn, "mcp_oauth_tokens")
    conn.execute(tokens.update().where(tokens.c.id == 1).values(revoked_at=NOW))
    _run(conn, "0042_copy_oauth_data")

    now = NOW.replace(tzinfo=None)
    assert [c.used_at for c in _all(conn, "oauth_authorization_codes")] == [now, None]
    assert [
        (t.access_token_revoked_at, t.refresh_token_revoked_at) for t in _all(conn, "oauth_tokens")
    ] == [(now, now), (None, None)]


# --- Dropping the old tables -------------------------------------------------


def _shape(conn) -> dict[str, tuple]:
    inspector = sa.inspect(conn)
    return {
        table: (
            [{**column, "type": repr(column["type"])} for column in inspector.get_columns(table)],
            sorted(inspector.get_indexes(table), key=lambda index: index["name"]),
            sorted(c["column_names"] for c in inspector.get_unique_constraints(table)),
            inspector.get_foreign_keys(table),
        )
        for table in inspector.get_table_names()
    }


def test_old_tables_are_dropped_and_can_be_recreated(old_data):
    conn = old_data
    _run(conn, "0010_api_keys")
    before = _shape(conn)

    _run(conn, "0043_drop_old_oauth_tables")
    assert _tables(conn) == {"users", "mcp_order_drafts", *NEW_TABLES}

    _run(conn, "0043_drop_old_oauth_tables", "downgrade")
    assert _shape(conn) == before
    assert _all(conn, "mcp_oauth_clients") == []
