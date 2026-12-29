"""One Connect is one grant: reuse and Disconnect end all of it, and nothing else."""

from __future__ import annotations

import base64
import hashlib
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


def test_reused_code_ends_the_connection(auth_client):
    params = _code_params(auth_client)
    first = _exchange(auth_client, params)
    second = _refresh(auth_client, first)
    other = mcp_connect(auth_client)

    _assert_invalid_grant(auth_client.post("/oauth/token", data=params))
    assert _ping(auth_client, second) == 401
    _assert_invalid_grant(_refresh_response(auth_client, second))
    assert _ping(auth_client, other) == 200


def test_reused_code_that_does_not_match_changes_nothing(auth_client):
    params = _code_params(auth_client)
    tokens = _exchange(auth_client, params)
    other_client = _code_params(auth_client)["client_id"]

    for change in (
        {"client_id": other_client},
        {"redirect_uri": "http://localhost:8787/other"},
        {"code_verifier": "b" * 64},
    ):
        _assert_invalid_grant(auth_client.post("/oauth/token", data={**params, **change}))
        assert _ping(auth_client, tokens) == 200


def test_reused_code_after_it_expired_changes_nothing(auth_client):
    from app.db import SessionLocal
    from app.models import OAuthAuthorizationCodeModel

    params = _code_params(auth_client)
    tokens = _exchange(auth_client, params)
    with SessionLocal() as db:
        issued_at = datetime.now(UTC) - timedelta(minutes=10)
        db.execute(update(OAuthAuthorizationCodeModel).values(issued_at=issued_at))
        db.commit()
    _assert_invalid_grant(auth_client.post("/oauth/token", data=params))
    assert _ping(auth_client, tokens) == 200


def test_reused_refresh_token_ends_the_connection(auth_client):
    first = mcp_connect(auth_client)
    third = _refresh(auth_client, _refresh(auth_client, first))
    other = mcp_connect(auth_client)

    _assert_invalid_grant(_refresh_response(auth_client, first))
    assert _ping(auth_client, third) == 401
    _assert_invalid_grant(_refresh_response(auth_client, third))
    assert _ping(auth_client, other) == 200


def test_reused_refresh_token_from_another_client_changes_nothing(auth_client):
    first = mcp_connect(auth_client)
    second = _refresh(auth_client, first)
    other = mcp_connect(auth_client)

    _assert_invalid_grant(_refresh_response(auth_client, first, client_id=other["client_id"]))
    assert _ping(auth_client, second) == 200


def test_reused_refresh_token_without_the_client_secret_changes_nothing(auth_client):
    from app.db import SessionLocal
    from app.mcp_oauth import hash_secret
    from app.models import OAuthClientModel

    first = mcp_connect(auth_client)
    second = _refresh(auth_client, first)
    with SessionLocal() as db:
        app = db.scalar(select(OAuthClientModel))
        app.client_secret_hash = hash_secret("secret")
        app.client_metadata = {
            **app.client_metadata,
            "token_endpoint_auth_method": "client_secret_post",
        }
        db.commit()

    assert _refresh_response(auth_client, first).status_code == 401
    assert _ping(auth_client, second) == 200
    _assert_invalid_grant(_refresh_response(auth_client, first, client_secret="secret"))
    assert _ping(auth_client, second) == 401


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


def test_a_code_used_twice_at_once_works_once(auth_client, monkeypatch):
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
    assert _ping(auth_client, tokens) == 401


def test_a_refresh_token_used_twice_at_once_works_once(auth_client, monkeypatch):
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
    assert _ping(auth_client, tokens) == 401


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
