"""The OAuth table migrations, run on an empty SQLite database."""

from __future__ import annotations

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
