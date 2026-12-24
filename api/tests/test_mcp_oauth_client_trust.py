"""MCP Connect: only the app named on the consent page may receive the code."""

from __future__ import annotations

import base64
import hashlib
import socket
from urllib.parse import parse_qs, urlparse

import pytest

CLAUDE_ID = "https://claude.ai/oauth/mcp-oauth-client-metadata"
CLAUDE_REDIRECT = "https://claude.ai/api/mcp/auth_callback"
CLAUDE_CODE_ID = "https://claude.ai/oauth/claude-code-client-metadata"
EVIL_REDIRECT = "https://evil.example/steal"
VERIFIER = "a" * 64

# Same shape as the live documents.
DOCUMENTS = {
    CLAUDE_ID: {
        "client_id": CLAUDE_ID,
        "client_name": "Claude",
        "redirect_uris": [CLAUDE_REDIRECT],
    },
    CLAUDE_CODE_ID: {
        "client_id": CLAUDE_CODE_ID,
        "client_name": "Claude Code",
        "redirect_uris": ["http://localhost/callback", "http://127.0.0.1/callback"],
    },
}


@pytest.fixture
def documents(monkeypatch):
    """Serve metadata documents from a dict; a missing URL cannot be fetched."""
    from app import mcp_client_metadata, mcp_oauth

    docs = dict(DOCUMENTS)

    def fake_fetch(url):
        if url not in docs:
            raise mcp_client_metadata.ClientMetadataUnavailable
        return docs[url]

    # raising=False lets this file also run against code that never fetched.
    monkeypatch.setattr(mcp_oauth, "fetch_client_metadata", fake_fetch, raising=False)
    return docs


def _consent(http, client_id, redirect_uri):
    digest = hashlib.sha256(VERIFIER.encode("ascii")).digest()
    return http.post(
        "/oauth/mcp/consent",
        json={
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "client_name": "Claude",
            "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii"),
        },
    )


def _check(http, client_id, redirect_uri):
    return http.post(
        "/oauth/mcp/consent/check",
        json={"client_id": client_id, "redirect_uri": redirect_uri, "client_name": "Claude"},
    )


def _exchange(http, client_id, redirect_uri, code):
    return http.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "code_verifier": VERIFIER,
        },
    )


def _register(http, redirect_uris, name="Claude"):
    res = http.post("/oauth/register", json={"client_name": name, "redirect_uris": redirect_uris})
    assert res.status_code == 200, res.text
    return res.json()["client_id"]


def _assert_refused(http, client_id, redirect_uri):
    for res in (_consent(http, client_id, redirect_uri), _check(http, client_id, redirect_uri)):
        assert res.status_code == 400, res.text


def _store_client(client_id, redirect_uris):
    from app.db import SessionLocal
    from app.models import McpOAuthClientModel

    with SessionLocal() as db:
        db.add(
            McpOAuthClientModel(
                client_id=client_id, client_name=client_id, redirect_uris=redirect_uris
            )
        )
        db.commit()


def test_impersonating_claude_is_rejected(auth_client, documents):
    res = _consent(auth_client, CLAUDE_ID, EVIL_REDIRECT)
    assert res.status_code == 400, res.text
    _assert_refused(auth_client, CLAUDE_ID, EVIL_REDIRECT)


def test_poisoned_stored_redirect_is_rejected(auth_client, documents):
    _store_client(CLAUDE_ID, [CLAUDE_REDIRECT, EVIL_REDIRECT])
    _assert_refused(auth_client, CLAUDE_ID, EVIL_REDIRECT)
    # Nor may it be used when the document cannot be fetched.
    del documents[CLAUDE_ID]
    _assert_refused(auth_client, CLAUDE_ID, EVIL_REDIRECT)


@pytest.mark.parametrize(
    "document",
    [
        {"client_id": CLAUDE_ID, "redirect_uris": [EVIL_REDIRECT]},
        {"redirect_uris": [EVIL_REDIRECT]},
        {"client_id": "https://evil.example/client", "redirect_uris": EVIL_REDIRECT},
        {"client_id": "https://evil.example/client", "redirect_uris": [None, 5, {}]},
        {},
    ],
)
def test_document_that_does_not_match_is_rejected(auth_client, documents, document):
    # Same host as client_id, so this also proves a bad document never falls back.
    documents["https://evil.example/client"] = document
    _assert_refused(auth_client, "https://evil.example/client", EVIL_REDIRECT)


def test_unfetchable_document_allows_only_the_same_host(auth_client, documents):
    documents.clear()
    assert _check(auth_client, CLAUDE_ID, CLAUDE_REDIRECT).json()["client_name"] == "Claude"
    assert _consent(auth_client, CLAUDE_ID, CLAUDE_REDIRECT).status_code == 200
    for redirect_uri in (
        EVIL_REDIRECT,
        "http://claude.ai/api/mcp/auth_callback",
        "https://claude.ai:8443/api/mcp/auth_callback",
        "https://claude.ai.evil.example/cb",
        "http://localhost:3118/callback",
    ):
        _assert_refused(auth_client, CLAUDE_ID, redirect_uri)


@pytest.mark.parametrize(
    ("client_id", "redirect_uri", "name", "host"),
    [
        (CLAUDE_ID, CLAUDE_REDIRECT, "Claude", "claude.ai"),
        (
            CLAUDE_CODE_ID,
            "http://localhost:3118/callback",
            "an app on your computer",
            "localhost",
        ),
        (None, "http://127.0.0.1:8787/cb", "an app on your computer", "127.0.0.1"),
        (None, "https://chatgpt.com/connector/oauth/abc", "ChatGPT", "chatgpt.com"),
    ],
)
def test_real_clients_get_a_working_token(
    auth_client, client, documents, client_id, redirect_uri, name, host
):
    client_id = client_id or _register(client, [redirect_uri])
    check = _check(auth_client, client_id, redirect_uri)
    assert check.status_code == 200, check.text
    assert check.json() == {"client_name": name, "redirect_host": host}

    consent = _consent(auth_client, client_id, redirect_uri)
    assert consent.status_code == 200, consent.text
    location = consent.json()["redirect_url"]
    assert location.startswith(f"{redirect_uri}?")
    code = parse_qs(urlparse(location).query)["code"][0]
    token = _exchange(client, client_id, redirect_uri, code)
    assert token.status_code == 200, token.text

    ping = client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {token.json()['access_token']}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert ping.status_code == 200


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "javascript:alert(document.domain)//",
        "javascript://claude.ai/%0aalert(1)",
        "data:text/html,x",
        "https://claude.ai@evil.example/cb",
        # Browsers read "\" as "/", so this one really goes to evil.example.
        "https://evil.example\\@claude.ai/cb",
        "http://evil.example\\@localhost/callback",
        "https://claude.ai/cb#x",
        "https://claude.ai:99999/cb",
        "https://[::::]/cb",
        "https://claude.ai/cb\n",
        "//evil.example/cb",
        "",
    ],
)
def test_unsafe_redirects_are_rejected(auth_client, client, documents, redirect_uri):
    documents.clear()
    _assert_refused(auth_client, CLAUDE_ID, redirect_uri)
    _store_client("mcp_old", [redirect_uri])
    _assert_refused(auth_client, "mcp_old", redirect_uri)
    res = client.post("/oauth/register", json={"redirect_uris": [redirect_uri]})
    assert res.status_code == 400


def test_registered_client_cannot_call_itself_claude(auth_client, client, documents):
    client_id = _register(client, [EVIL_REDIRECT], name="Claude")
    assert _check(auth_client, client_id, EVIL_REDIRECT).json() == {
        "client_name": "evil.example",
        "redirect_host": "evil.example",
    }
    _assert_refused(auth_client, client_id, CLAUDE_REDIRECT)

    location = _consent(auth_client, client_id, EVIL_REDIRECT).json()["redirect_url"]
    code = parse_qs(urlparse(location).query)["code"][0]
    assert _exchange(client, client_id, EVIL_REDIRECT, code).status_code == 200
    rows = auth_client.get("/mcp/connections").json()
    assert [row["client_label"] for row in rows] == ["evil.example"]


def test_client_label_with_mixed_redirects_is_not_claude(client):
    from app.db import SessionLocal
    from app.mcp_oauth import client_label

    mixed = _register(client, [CLAUDE_REDIRECT, EVIL_REDIRECT])
    real = _register(client, [CLAUDE_REDIRECT], name="x")
    with SessionLocal() as db:
        assert client_label(db, mixed) == "claude.ai, evil.example"
        assert client_label(db, real) == "Claude"
        assert client_label(db, "https://evil.example/claude") == "https://evil.example/claude"


def test_token_endpoint_never_creates_or_fetches_a_client(client, monkeypatch):
    from app import mcp_oauth
    from app.db import SessionLocal

    def no_fetch(url):
        raise AssertionError("token endpoint must not fetch")

    monkeypatch.setattr(mcp_oauth, "fetch_client_metadata", no_fetch, raising=False)
    res = _exchange(client, CLAUDE_ID, CLAUDE_REDIRECT, "nope")
    assert res.status_code == 401
    assert res.json()["detail"] == "invalid_client"
    with SessionLocal() as db:
        assert mcp_oauth.get_client(db, CLAUDE_ID) is None


def test_check_needs_an_eligible_login_and_writes_nothing(client, documents):
    from app import mcp_oauth
    from app.db import SessionLocal

    documents.clear()
    assert _check(client, CLAUDE_ID, CLAUDE_REDIRECT).status_code == 401
    assert client.post("/auth/guest").status_code == 200
    assert _check(client, CLAUDE_ID, CLAUDE_REDIRECT).status_code == 403
    with SessionLocal() as db:
        assert mcp_oauth.get_client(db, CLAUDE_ID) is None


# --- Fetching the document (SSRF guards) -------------------------------------


@pytest.fixture
def fake_net(monkeypatch):
    """Fake DNS and the HTTP GET; records what would have been requested."""
    from app import mcp_client_metadata

    class Net:
        addresses = ["93.184.216.34"]
        response = (200, b'{"client_id": "x"}')
        requests: list = []

    net = Net()
    net.requests = []

    def getaddrinfo(host, port, *args):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in net.addresses]

    async def get(ip, host, target):
        net.requests.append((ip, host, target))
        return net.response

    monkeypatch.setattr(mcp_client_metadata.socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(mcp_client_metadata, "_get", get)
    return net


def test_fetch_connects_to_the_checked_address(fake_net):
    from app.mcp_client_metadata import fetch_client_metadata

    assert fetch_client_metadata("https://app.example/c?v=1") == {"client_id": "x"}
    assert fake_net.requests == [("93.184.216.34", "app.example", "/c?v=1")]


@pytest.mark.parametrize(
    "addresses",
    [
        ["127.0.0.1"],
        ["10.0.0.5"],
        ["172.16.0.1"],
        ["192.168.1.1"],
        ["169.254.169.254"],
        ["100.64.0.1"],
        ["0.0.0.0"],
        ["224.0.0.1"],
        ["93.184.216.34", "10.0.0.5"],
        [],
    ],
)
def test_fetch_refuses_non_public_addresses(fake_net, addresses):
    from app.mcp_client_metadata import ClientMetadataUnavailable, fetch_client_metadata

    fake_net.addresses = addresses
    with pytest.raises(ClientMetadataUnavailable):
        fetch_client_metadata("https://app.example/c")
    assert fake_net.requests == []


@pytest.mark.parametrize(
    "url",
    [
        "http://app.example/c",
        "https://app.example:8443/c",
        "https://app.example:99999/c",
        "https://user:pw@app.example/c",
        "https://app.example/c#x",
        "https:///c",
        "https://[::::]/c",
        "file:///etc/passwd",
    ],
)
def test_fetch_refuses_other_urls(fake_net, url):
    from app.mcp_client_metadata import ClientMetadataUnavailable, fetch_client_metadata

    with pytest.raises(ClientMetadataUnavailable):
        fetch_client_metadata(url)
    assert fake_net.requests == []


@pytest.mark.parametrize("status", [301, 302, 403, 404, 500])
def test_fetch_needs_a_200(fake_net, status):
    from app.mcp_client_metadata import ClientMetadataUnavailable, fetch_client_metadata

    fake_net.response = (status, b'{"client_id": "x"}')
    with pytest.raises(ClientMetadataUnavailable):
        fetch_client_metadata("https://app.example/c")


@pytest.mark.parametrize(
    "body", [b"<html>", b"[]", b"\xff", b"[" * 60_000, b'{"a": "' + b"x" * 65_536 + b'"}']
)
def test_unusable_document_matches_nothing(fake_net, body):
    from app.mcp_client_metadata import fetch_client_metadata

    fake_net.response = (200, body)
    assert fetch_client_metadata("https://app.example/c") == {}


def test_fetch_has_a_total_time_limit(fake_net, monkeypatch):
    import asyncio

    from app import mcp_client_metadata

    async def slow_get(ip, host, target):
        await asyncio.sleep(30)

    monkeypatch.setattr(mcp_client_metadata, "_get", slow_get)
    monkeypatch.setattr(mcp_client_metadata, "FETCH_TIMEOUT_SECONDS", 0.05)
    with pytest.raises(mcp_client_metadata.ClientMetadataUnavailable):
        mcp_client_metadata.fetch_client_metadata("https://app.example/c")
