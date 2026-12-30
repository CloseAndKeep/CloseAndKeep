"""MCP Connect: OAuth endpoints return RFC 6749 / 7591 / 7009 error responses."""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest

REDIRECT = "http://localhost:8787/callback"
VERIFIER = "a" * 64
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode("ascii")).digest())
    .rstrip(b"=")
    .decode("ascii")
)


def _assert_error(res, status: int, error: str) -> None:
    assert res.status_code == status, res.text
    assert res.headers["content-type"] == "application/json"
    assert res.headers["cache-control"] == "no-store"
    body = res.json()
    assert set(body) == {"error", "error_description"}
    assert body["error"] == error
    description = body["error_description"]
    assert description
    assert all(" " <= c <= "~" and c not in '"\\' for c in description)


def _register(client, method: str = "none") -> dict:
    res = client.post(
        "/oauth/register",
        json={"redirect_uris": [REDIRECT], "token_endpoint_auth_method": method},
    )
    assert res.status_code == 200, res.text
    return res.json()


def _code_params(auth_client, client_id: str) -> dict:
    """A code exchange that would succeed as is."""
    res = auth_client.post(
        "/oauth/mcp/consent",
        json={"client_id": client_id, "redirect_uri": REDIRECT, "code_challenge": CHALLENGE},
    )
    assert res.status_code == 200, res.text
    return {
        "grant_type": "authorization_code",
        "code": parse_qs(urlparse(res.json()["redirect_url"]).query)["code"][0],
        "redirect_uri": REDIRECT,
        "client_id": client_id,
        "code_verifier": VERIFIER,
    }


def _token(client, params: dict):
    return client.post("/oauth/token", data=params)


@pytest.fixture
def code_params(auth_client) -> dict:
    return _code_params(auth_client, _register(auth_client)["client_id"])


@pytest.fixture
def refresh_params(auth_client, code_params) -> dict:
    """A refresh that would succeed as is."""
    res = _token(auth_client, code_params)
    assert res.status_code == 200, res.text
    return {
        "grant_type": "refresh_token",
        "refresh_token": res.json()["refresh_token"],
        "client_id": code_params["client_id"],
    }


def _make_old(model_name: str, column: str, age: timedelta) -> None:
    from app import models
    from app.db import SessionLocal

    with SessionLocal() as db:
        db.query(getattr(models, model_name)).update(
            {column: datetime.now(UTC) - age}
        )
        db.commit()


# --- Token endpoint: authorization_code --------------------------------------


@pytest.mark.parametrize(
    ("change", "status", "error"),
    [
        ({"code": "nope"}, 400, "invalid_grant"),
        ({"redirect_uri": "http://localhost:8787/other"}, 400, "invalid_grant"),
        ({"code_verifier": "b" * 64}, 400, "invalid_grant"),
        ({"code_verifier": "é" * 64}, 400, "invalid_grant"),
        ({"resource": "https://evil.example/mcp"}, 400, "invalid_target"),
        ({"client_id": "mcp_unknown"}, 401, "invalid_client"),
        ({"client_id": "https://unknown.example/client"}, 401, "invalid_client"),
        ({"grant_type": "client_credentials"}, 400, "unsupported_grant_type"),
        ({"grant_type": ""}, 400, "invalid_request"),
        ({"client_id": ""}, 400, "invalid_request"),
        ({"code": ""}, 400, "invalid_request"),
        ({"redirect_uri": ""}, 400, "invalid_request"),
        ({"code_verifier": ""}, 400, "invalid_request"),
    ],
)
def test_code_exchange_errors(client, code_params, change, status, error):
    _assert_error(_token(client, {**code_params, **change}), status, error)


def test_reused_code(client, code_params):
    assert _token(client, code_params).status_code == 200
    _assert_error(_token(client, code_params), 400, "invalid_grant")


def test_expired_code(client, code_params):
    _make_old("OAuthAuthorizationCodeModel", "issued_at", timedelta(minutes=10))
    _assert_error(_token(client, code_params), 400, "invalid_grant")


def test_code_issued_to_another_client(client, code_params):
    other = _register(client)["client_id"]
    _assert_error(_token(client, {**code_params, "client_id": other}), 400, "invalid_grant")


def test_code_for_user_who_lost_access(client, code_params):
    from app.db import SessionLocal
    from app.models import UserModel

    with SessionLocal() as db:
        db.query(UserModel).update({"email_verified_at": None})
        db.commit()
    _assert_error(_token(client, code_params), 400, "invalid_grant")


# --- Token endpoint: refresh_token -------------------------------------------


@pytest.mark.parametrize(
    ("change", "status", "error"),
    [
        ({"refresh_token": "mcr_nope"}, 400, "invalid_grant"),
        ({"resource": "https://evil.example/mcp"}, 400, "invalid_target"),
        ({"client_id": "mcp_unknown"}, 401, "invalid_client"),
        ({"client_id": ""}, 400, "invalid_request"),
        ({"refresh_token": ""}, 400, "invalid_request"),
    ],
)
def test_refresh_errors(client, refresh_params, change, status, error):
    _assert_error(_token(client, {**refresh_params, **change}), status, error)


def test_reused_refresh_token(client, refresh_params):
    assert _token(client, refresh_params).status_code == 200
    _assert_error(_token(client, refresh_params), 400, "invalid_grant")


def test_expired_refresh_token(client, refresh_params):
    _make_old("OAuthTokenModel", "refresh_token_expires_at", timedelta(0))
    _assert_error(_token(client, refresh_params), 400, "invalid_grant")


def test_revoked_refresh_token(client, refresh_params):
    revoked = client.post("/oauth/revoke", data={"token": refresh_params["refresh_token"]})
    assert revoked.status_code == 200
    _assert_error(_token(client, refresh_params), 400, "invalid_grant")


def test_refresh_token_issued_to_another_client(client, refresh_params):
    other = _register(client)["client_id"]
    _assert_error(_token(client, {**refresh_params, "client_id": other}), 400, "invalid_grant")


# --- Token endpoint: both grants ---------------------------------------------


@pytest.mark.parametrize("secret", [{}, {"client_secret": "wrong"}])
def test_confidential_client_needs_its_secret(client, auth_client, secret):
    registered = _register(client, "client_secret_post")
    params = _code_params(auth_client, registered["client_id"])
    _assert_error(_token(client, {**params, **secret}), 401, "invalid_client")

    good = _token(client, {**params, "client_secret": registered["client_secret"]})
    assert good.status_code == 200, good.text
    refresh = {
        "grant_type": "refresh_token",
        "refresh_token": good.json()["refresh_token"],
        "client_id": registered["client_id"],
    }
    _assert_error(_token(client, {**refresh, **secret}), 401, "invalid_client")


@pytest.mark.parametrize("path", ["/oauth/token", "/oauth/revoke"])
@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        (b"{", "application/json"),
        (b"[]", "application/json"),
        (b"\xff", "application/x-www-form-urlencoded"),
        (b"", "application/x-www-form-urlencoded"),
    ],
)
def test_malformed_or_empty_body(auth_client, path, body, content_type):
    # Report a crash as a 500 response instead of raising it into the test.
    auth_client._transport.raise_server_exceptions = False
    res = auth_client.post(path, content=body, headers={"Content-Type": content_type})
    _assert_error(res, 400, "invalid_request")


# --- Registration and revocation ---------------------------------------------


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        ({}, "invalid_redirect_uri"),
        ({"redirect_uris": []}, "invalid_redirect_uri"),
        ({"redirect_uris": ["not-a-url"]}, "invalid_redirect_uri"),
        ({"redirect_uris": ['é"\\']}, "invalid_redirect_uri"),
        ({"redirect_uris": "http://localhost/cb"}, "invalid_redirect_uri"),
        (
            {"redirect_uris": [REDIRECT], "token_endpoint_auth_method": "private_key_jwt"},
            "invalid_client_metadata",
        ),
        ({"redirect_uris": [REDIRECT], "client_name": 5}, "invalid_client_metadata"),
        ([], "invalid_client_metadata"),
    ],
)
def test_registration_errors(client, payload, error):
    _assert_error(client.post("/oauth/register", json=payload), 400, error)


def test_registration_malformed_json(client):
    res = client.post(
        "/oauth/register", content=b"{", headers={"Content-Type": "application/json"}
    )
    _assert_error(res, 400, "invalid_client_metadata")


def test_revoking_an_unknown_token_is_not_an_error(client):
    # RFC 7009 §2.2
    assert client.post("/oauth/revoke", data={"token": "mct_nope"}).status_code == 200


def test_consent_page_errors_keep_their_shape(auth_client):
    # Our own web page reads `detail`.
    res = auth_client.post(
        "/oauth/mcp/consent",
        json={"client_id": "mcp_unknown", "redirect_uri": REDIRECT, "code_challenge": CHALLENGE},
    )
    assert res.status_code == 400
    assert set(res.json()) == {"detail"}
