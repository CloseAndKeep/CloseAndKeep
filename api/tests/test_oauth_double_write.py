"""Every OAuth write reaches the new tables too, while the old ones still decide."""

from __future__ import annotations

import pytest
from sqlalchemy import event, select

from tests.conftest import mcp_connect


def _rows(model_name: str) -> list:
    from app import models
    from app.db import SessionLocal

    model = getattr(models, model_name)
    with SessionLocal() as db:
        return list(db.scalars(select(model).order_by(model.id)))


def _forget_new_rows(*model_names: str) -> None:
    """Make existing connections look like ones from before the double write."""
    from app import models
    from app.db import SessionLocal

    with SessionLocal() as db:
        for name in model_names or (
            "OAuthTokenModel",
            "OAuthAuthorizationCodeModel",
            "OAuthClientModel",
        ):
            db.query(getattr(models, name)).delete()
        db.commit()


def _assert_tables_agree() -> None:
    clients = {
        (
            old.client_id,
            old.client_secret_hash,
            old.created_at,
            old.client_name,
            tuple(old.redirect_uris),
            old.token_endpoint_auth_method,
        )
        for old in _rows("McpOAuthClientModel")
    }
    assert clients == {
        (
            new.client_id,
            new.client_secret_hash,
            new.client_id_issued_at,
            new.client_metadata["client_name"],
            tuple(new.client_metadata["redirect_uris"]),
            new.client_metadata["token_endpoint_auth_method"],
        )
        for new in _rows("OAuthClientModel")
    }

    same = ("user_id", "client_id", "resource")
    code_same = (*same, "code_hash", "redirect_uri", "code_challenge", "code_challenge_method")
    old_codes, new_codes = _rows("McpOAuthAuthCodeModel"), _rows("OAuthAuthorizationCodeModel")
    assert len(old_codes) == len(new_codes)
    for old, new in zip(old_codes, new_codes):
        assert [getattr(old, c) for c in code_same] == [getattr(new, c) for c in code_same]
        assert (old.scopes, old.created_at, old.used_at) == (new.scope, new.issued_at, new.used_at)

    token_same = (*same, "access_token_hash", "refresh_token_hash", "last_used_at")
    old_tokens, new_tokens = _rows("McpOAuthTokenModel"), _rows("OAuthTokenModel")
    assert len(old_tokens) == len(new_tokens)
    for old, new in zip(old_tokens, new_tokens):
        assert [getattr(old, c) for c in token_same] == [getattr(new, c) for c in token_same]
        assert (old.scopes, old.created_at) == (new.scope, new.issued_at)
        assert old.access_expires_at == new.expires_at
        assert old.refresh_expires_at == new.refresh_token_expires_at
        assert old.revoked_at == new.access_token_revoked_at == new.refresh_token_revoked_at


def _ping(client, tokens: dict) -> int:
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    return client.post("/mcp", headers=headers, json=body).status_code


def _refresh(client, tokens: dict) -> dict:
    res = client.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": tokens["client_id"],
        },
    )
    assert res.status_code == 200, res.text
    return {"client_id": tokens["client_id"], **res.json()}


def _disconnect(client, _tokens: dict) -> None:
    connection_id = client.get("/mcp/connections").json()[0]["id"]
    assert client.delete(f"/mcp/connections/{connection_id}").status_code == 204


def _revoke(client, tokens: dict) -> None:
    assert client.post("/oauth/revoke", data={"token": tokens["refresh_token"]}).status_code == 200


def test_both_tables_agree_after_every_step(auth_client):
    tokens = mcp_connect(auth_client)
    _assert_tables_agree()
    assert _rows("OAuthAuthorizationCodeModel")[0].used_at is not None

    assert _ping(auth_client, tokens) == 200
    _assert_tables_agree()
    assert _rows("OAuthTokenModel")[0].last_used_at is not None

    tokens = _refresh(auth_client, tokens)
    _assert_tables_agree()
    first, second = _rows("OAuthTokenModel")
    assert first.refresh_token_revoked_at is not None
    assert second.refresh_token_revoked_at is None

    _disconnect(auth_client, tokens)
    _assert_tables_agree()

    _revoke(auth_client, mcp_connect(auth_client))
    _assert_tables_agree()
    assert all(row.refresh_token_revoked_at for row in _rows("OAuthTokenModel"))


def test_a_client_with_a_secret_is_copied(client):
    body = {
        "client_name": "Some app",
        "redirect_uris": ["https://app.example/cb"],
        "token_endpoint_auth_method": "client_secret_post",
    }
    assert client.post("/oauth/register", json=body).status_code == 200
    _assert_tables_agree()
    assert _rows("OAuthClientModel")[0].client_secret_hash


def test_a_client_first_seen_on_the_consent_page_is_copied(auth_client, monkeypatch):
    from app import mcp_oauth

    client_id, redirect_uri = "https://app.example/client", "https://app.example/cb"
    document = {"client_id": client_id, "client_name": "App", "redirect_uris": [redirect_uri]}
    monkeypatch.setattr(mcp_oauth, "fetch_client_metadata", lambda url: document)
    body = {"client_id": client_id, "redirect_uri": redirect_uri, "code_challenge": "x" * 43}
    for _ in range(2):
        assert auth_client.post("/oauth/mcp/consent", json=body).status_code == 200
    _assert_tables_agree()
    assert len(_rows("OAuthClientModel")) == 1


def test_one_connection_keeps_its_grant_id(auth_client):
    tokens = mcp_connect(auth_client)
    _refresh(auth_client, _refresh(auth_client, tokens))
    mcp_connect(auth_client)

    code, other_code = _rows("OAuthAuthorizationCodeModel")
    grants = [row.grant_id for row in _rows("OAuthTokenModel")]
    assert grants == [code.grant_id] * 3 + [other_code.grant_id]
    assert code.grant_id != other_code.grant_id


@pytest.mark.parametrize("stop", [_disconnect, _revoke])
def test_a_connection_that_was_never_copied_still_works(auth_client, stop):
    tokens = mcp_connect(auth_client)
    _forget_new_rows()

    assert _ping(auth_client, tokens) == 200
    assert _rows("OAuthTokenModel") == []

    # The refresh copies the client too, which the new token needs.
    tokens = _refresh(auth_client, tokens)
    assert _ping(auth_client, tokens) == 200
    (new,) = _rows("OAuthTokenModel")
    assert len(new.grant_id) == 32
    assert len(_rows("OAuthClientModel")) == 1

    _forget_new_rows()
    stop(auth_client, tokens)
    assert _ping(auth_client, tokens) == 401


def test_a_code_that_was_never_copied_still_works(auth_client, monkeypatch):
    from app import mcp_routes

    exchange = mcp_routes.exchange_authorization_code

    def forget_then_exchange(**kwargs):
        _forget_new_rows()
        return exchange(**kwargs)

    monkeypatch.setattr(mcp_routes, "exchange_authorization_code", forget_then_exchange)
    assert _ping(auth_client, mcp_connect(auth_client)) == 200
    assert _rows("OAuthAuthorizationCodeModel") == []
    assert len(_rows("OAuthTokenModel")) == 1


def test_a_new_row_cannot_be_saved_without_the_old_one(auth_client):
    """Both writes are in one transaction: when the second fails, neither is kept."""
    from app.db import engine

    tokens = mcp_connect(auth_client)
    before = len(_rows("McpOAuthTokenModel"))

    def fail(_conn, _cursor, statement, *_args):
        if statement.startswith("INSERT INTO oauth_tokens"):
            raise RuntimeError("no")

    event.listen(engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError):
            _refresh(auth_client, tokens)
    finally:
        event.remove(engine, "before_cursor_execute", fail)
    assert len(_rows("McpOAuthTokenModel")) == len(_rows("OAuthTokenModel")) == before


def test_old_rows_are_written_before_new_tables_are_touched(auth_client):
    """The backfill's lock on the old tables relies on this order."""
    from app.db import engine

    transactions: list[list[str]] = [[]]

    def record(_conn, _cursor, statement, *_args):
        transactions[-1].append(statement)

    def end(_conn):
        transactions.append([])

    event.listen(engine, "before_cursor_execute", record)
    event.listen(engine, "commit", end)
    try:
        tokens = mcp_connect(auth_client)
        _ping(auth_client, tokens)
        tokens = _refresh(auth_client, tokens)
        _disconnect(auth_client, tokens)
        _revoke(auth_client, mcp_connect(auth_client))
    finally:
        event.remove(engine, "before_cursor_execute", record)
        event.remove(engine, "commit", end)

    checked = 0
    for statements in transactions:
        new = [i for i, s in enumerate(statements) if " oauth_" in s]
        old_writes = [
            i
            for i, s in enumerate(statements)
            if s.startswith(("INSERT INTO mcp_oauth_", "UPDATE mcp_oauth_"))
        ]
        if new:
            checked += 1
            assert old_writes and max(old_writes) < min(new), statements
    # register, consent, code used and token issued, twice; then use, refresh (2), 2 revokes.
    assert checked == 13
