"""One Connect is one grant: Disconnect ends all of it, and reuse is refused and logged."""

from __future__ import annotations

import base64
import hashlib
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import HTTPException
from sqlalchemy import select, update

from tests.conftest import mcp_connect, signup

REDIRECT = "http://localhost:8787/callback"
VERIFIER = "a" * 64


def _ping(client, tokens: dict) -> int:
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    return client.post("/mcp", headers=headers, json=body).status_code


def _refresh_response(client, tokens: dict, **changes):
    data = {
        "grant_type": "refresh_token",
        "refresh_token": tokens["refresh_token"],
        "client_id": tokens["client_id"],
        **changes,
    }
    return client.post("/oauth/token", data=data)


def _refresh(client, tokens: dict) -> dict:
    res = _refresh_response(client, tokens)
    assert res.status_code == 200, res.text
    return {"client_id": tokens["client_id"], **res.json()}


def _code_params(client) -> dict:
    """A code exchange that would succeed as is."""
    client_id = client.post("/oauth/register", json={"redirect_uris": [REDIRECT]}).json()[
        "client_id"
    ]
    digest = hashlib.sha256(VERIFIER.encode()).digest()
    consent = client.post(
        "/oauth/mcp/consent",
        json={
            "client_id": client_id,
            "redirect_uri": REDIRECT,
            "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
        },
    )
    return {
        "grant_type": "authorization_code",
        "code": parse_qs(urlparse(consent.json()["redirect_url"]).query)["code"][0],
        "redirect_uri": REDIRECT,
        "client_id": client_id,
        "code_verifier": VERIFIER,
    }


def _exchange(client, params: dict) -> dict:
    res = client.post("/oauth/token", data=params)
    assert res.status_code == 200, res.text
    return {"client_id": params["client_id"], **res.json()}


def _assert_invalid_grant(res) -> None:
    assert res.status_code == 400, res.text
    assert res.json()["error"] == "invalid_grant"


def _token_rows() -> list:
    from app.db import SessionLocal
    from app.models import OAuthTokenModel

    with SessionLocal() as db:
        return list(db.scalars(select(OAuthTokenModel).order_by(OAuthTokenModel.id)))


# --- A code or refresh token that comes back ---------------------------------


def _refused(caplog) -> list[str]:
    """The refusals logged since the last call, with changing numbers replaced by N."""
    lines = [r.getMessage() for r in caplog.records if r.name == "app.mcp_oauth"]
    caplog.clear()
    return [re.sub(r"used \d+ seconds", "used N seconds", line) for line in lines]


def _line(what: str, reason: str, client_id: str, grant_id: str | None) -> str:
    return f"OAuth {what} refused: {reason} (client_id={client_id!r}, grant_id={grant_id})"


USED = "already used N seconds ago, connection still active"
ENDED = "connection already ended"


def test_reused_code_is_refused_but_the_connection_keeps_working(auth_client, caplog):
    params = _code_params(auth_client)
    tokens = _refresh(auth_client, _exchange(auth_client, params))

    _assert_invalid_grant(auth_client.post("/oauth/token", data=params))
    grant_id = _token_rows()[0].grant_id
    assert _refused(caplog) == [_line("code", USED, params["client_id"], grant_id)]
    assert _ping(auth_client, tokens) == 200
    _refresh(auth_client, tokens)


def test_reused_refresh_token_is_refused_but_the_connection_keeps_working(auth_client, caplog):
    first = mcp_connect(auth_client)
    second = _refresh(auth_client, first)

    _assert_invalid_grant(_refresh_response(auth_client, first))
    grant_id = _token_rows()[0].grant_id
    assert _refused(caplog) == [_line("refresh token", USED, first["client_id"], grant_id)]
    assert _ping(auth_client, second) == 200
    _refresh(auth_client, second)


def test_the_log_says_how_long_ago_a_token_was_used(auth_client, caplog):
    from app.db import SessionLocal
    from app.models import OAuthTokenModel

    first = mcp_connect(auth_client)
    _refresh(auth_client, first)
    with SessionLocal() as db:
        db.execute(
            update(OAuthTokenModel)
            .where(OAuthTokenModel.refresh_token_revoked_at.is_not(None))
            .values(refresh_token_revoked_at=datetime.now(UTC) - timedelta(seconds=90))
        )
        db.commit()
    _refresh_response(auth_client, first)
    assert re.search(r"already used 9\d seconds ago", caplog.text)


def test_each_refused_refresh_token_is_logged_with_the_reason(auth_client, caplog):
    from app.db import SessionLocal
    from app.models import OAuthTokenModel

    tokens = mcp_connect(auth_client)
    other = _code_params(auth_client)["client_id"]
    client_id, grant_id = tokens["client_id"], _token_rows()[0].grant_id

    _assert_invalid_grant(_refresh_response(auth_client, tokens, refresh_token="mcr_nope"))
    assert _refused(caplog) == [_line("refresh token", "unknown", client_id, None)]

    _assert_invalid_grant(_refresh_response(auth_client, tokens, client_id=other))
    reason = "belongs to another client"
    assert _refused(caplog) == [_line("refresh token", reason, other, grant_id)]

    with SessionLocal() as db:
        db.execute(update(OAuthTokenModel).values(refresh_token_expires_at=datetime.now(UTC)))
        db.commit()
    _assert_invalid_grant(_refresh_response(auth_client, tokens))
    assert _refused(caplog) == [_line("refresh token", "expired", client_id, grant_id)]

    auth_client.post("/oauth/revoke", data={"token": tokens["refresh_token"]})
    _assert_invalid_grant(_refresh_response(auth_client, tokens))
    assert _refused(caplog) == [_line("refresh token", ENDED, client_id, grant_id)]


def test_each_refused_code_is_logged_with_the_reason(auth_client, caplog):
    from app.db import SessionLocal
    from app.models import OAuthAuthorizationCodeModel

    params = _code_params(auth_client)
    other = _code_params(auth_client)["client_id"]
    client_id = params["client_id"]
    with SessionLocal() as db:
        grant_id = db.scalar(
            select(OAuthAuthorizationCodeModel.grant_id).where(
                OAuthAuthorizationCodeModel.client_id == client_id
            )
        )

    def refused(**change) -> list[str]:
        _assert_invalid_grant(auth_client.post("/oauth/token", data={**params, **change}))
        return _refused(caplog)

    def line(reason: str) -> str:
        return _line("code", reason, client_id, grant_id)

    assert refused(code="nope") == [_line("code", "unknown", client_id, None)]
    assert refused(client_id=other) == [_line("code", "belongs to another client", other, grant_id)]
    assert refused(redirect_uri=REDIRECT + "/x") == [line("redirect_uri does not match")]
    assert refused(code_verifier="b" * 64) == [line("code_verifier does not match")]

    tokens = _exchange(auth_client, params)
    auth_client.post("/oauth/revoke", data={"token": tokens["refresh_token"]})
    assert refused() == [line(ENDED)]

    with SessionLocal() as db:
        issued_at = datetime.now(UTC) - timedelta(minutes=10)
        db.execute(update(OAuthAuthorizationCodeModel).values(issued_at=issued_at, used_at=None))
        db.commit()
    assert refused() == [line("expired")]


def test_the_log_has_no_secrets_and_stays_on_one_line(auth_client, caplog):
    from app.db import SessionLocal
    from app.mcp_oauth import hash_secret
    from app.models import OAuthClientModel

    params = _code_params(auth_client)
    first = _exchange(auth_client, params)
    second = _refresh(auth_client, first)
    evil = "https://app.example/x\nWARNING:\r\u2028fake line"
    with SessionLocal() as db:
        db.add(
            OAuthClientModel(
                client_id=evil,
                client_id_issued_at=datetime.now(UTC),
                client_metadata={"redirect_uris": [], "token_endpoint_auth_method": "none"},
            )
        )
        db.commit()

    for client_id in (first["client_id"], evil):
        auth_client.post("/oauth/token", data={**params, "client_id": client_id})
        _refresh_response(auth_client, first, client_id=client_id)
    lines = _refused(caplog)
    assert len(lines) == 4
    assert all(len(line.splitlines()) == 1 for line in lines)

    secrets = [params["code"], VERIFIER]
    secrets += [t[key] for t in (first, second) for key in ("access_token", "refresh_token")]
    secrets += [hash_secret(secret) for secret in secrets]
    for secret in (*secrets, "seller@example.com", "Test Seller"):
        assert secret not in "".join(lines)


# --- Two requests at the same moment -----------------------------------------


def _race(monkeypatch, hook: str, request) -> tuple[dict, HTTPException]:
    """Run ``request`` again, start to finish, while the first one is past its checks.

    ``hook`` is a function that the request calls between reading the row and claiming it.
    """
    from app import mcp_oauth
    from app.db import SessionLocal

    original = getattr(mcp_oauth, hook)
    winner: list[dict] = []

    def run_the_other_request_first(*args):
        monkeypatch.setattr(mcp_oauth, hook, original)
        with SessionLocal() as db:
            winner.append(request(db))
        return original(*args)

    monkeypatch.setattr(mcp_oauth, hook, run_the_other_request_first)
    with SessionLocal() as db, pytest.raises(HTTPException) as loser:
        request(db)
    return winner[0], loser.value


def test_a_code_used_twice_at_once_works_once(auth_client, monkeypatch, caplog):
    from app.mcp_oauth import exchange_authorization_code

    params = _code_params(auth_client)
    del params["grant_type"]
    tokens, error = _race(
        monkeypatch,
        "user_eligible_for_mcp",
        lambda db: exchange_authorization_code(db=db, resource=None, **params),
    )
    assert error.detail == "invalid_grant"
    assert len(_token_rows()) == 1
    assert _ping(auth_client, tokens) == 200
    grant_id = _token_rows()[0].grant_id
    assert _refused(caplog) == [_line("code", USED, params["client_id"], grant_id)]


def test_a_refresh_token_used_twice_at_once_works_once(auth_client, monkeypatch, caplog):
    from app.mcp_oauth import refresh_access_token

    first = mcp_connect(auth_client)
    tokens, error = _race(
        monkeypatch,
        "mcp_resource_url",
        lambda db: refresh_access_token(
            db=db, refresh_token=first["refresh_token"], client_id=first["client_id"]
        ),
    )
    assert error.detail == "invalid_grant"
    assert len(_token_rows()) == 2
    assert _ping(auth_client, tokens) == 200
    grant_id = _token_rows()[0].grant_id
    assert _refused(caplog) == [_line("refresh token", USED, first["client_id"], grant_id)]


# --- Revoking ----------------------------------------------------------------


def test_revoking_sets_both_dates(auth_client):
    refreshed = _refresh(auth_client, mcp_connect(auth_client))
    old, new = _token_rows()
    assert old.access_token_revoked_at and old.refresh_token_revoked_at
    assert new.access_token_revoked_at is None and new.refresh_token_revoked_at is None

    revoked = auth_client.post("/oauth/revoke", data={"token": refreshed["access_token"]})
    assert revoked.status_code == 200
    new = _token_rows()[1]
    assert new.access_token_revoked_at and new.refresh_token_revoked_at
    assert _ping(auth_client, refreshed) == 401
    _assert_invalid_grant(_refresh_response(auth_client, refreshed))


def test_revoking_an_already_replaced_token_changes_nothing(auth_client):
    first = mcp_connect(auth_client)
    second = _refresh(auth_client, first)
    data = {"token": first["refresh_token"]}
    assert auth_client.post("/oauth/revoke", data=data).status_code == 200
    assert _ping(auth_client, second) == 200


def test_revoking_with_another_client_id_changes_nothing(auth_client):
    tokens = mcp_connect(auth_client)
    data = {"token": tokens["refresh_token"], "client_id": "mcp_other"}
    assert auth_client.post("/oauth/revoke", data=data).status_code == 200
    assert _ping(auth_client, tokens) == 200


# --- The connections page ----------------------------------------------------


def test_connections_page_shows_one_row_per_connection(auth_client):
    first = mcp_connect(auth_client)
    connected_at = _token_rows()[0].issued_at
    assert _ping(auth_client, first) == 200
    last_used_at = _token_rows()[0].last_used_at
    _refresh(auth_client, _refresh(auth_client, first))
    newest = _token_rows()[-1]

    assert auth_client.get("/mcp/connections").json() == [
        {
            "id": newest.grant_id,
            "client_id": first["client_id"],
            "client_label": "an app on your computer",
            "scopes": "orders:read orders:write",
            "created_at": connected_at.isoformat(),
            "last_used_at": last_used_at.isoformat(),
            "access_expires_at": newest.expires_at.isoformat(),
        }
    ]

    second = mcp_connect(auth_client)
    rows = auth_client.get("/mcp/connections").json()
    assert [row["client_id"] for row in rows] == [second["client_id"], first["client_id"]]
    assert rows[0]["last_used_at"] is None


def test_connections_page_hides_ended_and_expired_connections(auth_client):
    from app.db import SessionLocal
    from app.models import OAuthTokenModel

    ended = mcp_connect(auth_client)
    auth_client.post("/oauth/revoke", data={"token": ended["refresh_token"]})
    assert auth_client.get("/mcp/connections").json() == []

    mcp_connect(auth_client)
    assert len(auth_client.get("/mcp/connections").json()) == 1
    with SessionLocal() as db:
        db.execute(update(OAuthTokenModel).values(refresh_token_expires_at=datetime.now(UTC)))
        db.commit()
    assert auth_client.get("/mcp/connections").json() == []


def test_disconnect_ends_only_that_connection(auth_client):
    tokens = _refresh(auth_client, mcp_connect(auth_client))
    other = mcp_connect(auth_client)
    grant_id = _token_rows()[0].grant_id

    assert auth_client.delete(f"/mcp/connections/{grant_id}").status_code == 204
    assert _ping(auth_client, tokens) == 401
    _assert_invalid_grant(_refresh_response(auth_client, tokens))
    assert _ping(auth_client, other) == 200
    # Pressing it again, for example in a second tab, is fine.
    assert auth_client.delete(f"/mcp/connections/{grant_id}").status_code == 204


def test_only_the_owner_can_disconnect(auth_client, make_client):
    tokens = mcp_connect(auth_client)
    grant_id = _token_rows()[0].grant_id
    stranger = make_client()
    signup(stranger, "stranger@example.com")

    assert stranger.get("/mcp/connections").json() == []
    for connection_id in (grant_id, "unknown", "1"):
        assert stranger.delete(f"/mcp/connections/{connection_id}").status_code == 404
    assert _ping(auth_client, tokens) == 200
