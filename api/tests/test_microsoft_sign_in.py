"""Sign in with Microsoft: ID token checks, the one-time code, and account matching.

Microsoft's HTTP endpoints are faked, but ID tokens are really signed and checked.
State, cookies, and rate limits are shared with Google (test_google_sign_in.py).
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from conftest import create_unverified_user, signup
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import func, select, update

from app import microsoft_auth
from app.config import settings
from app.db import SessionLocal
from app.models import MagicLinkModel, SessionRecordModel, UserModel

CLIENT_ID = "11111111-2222-3333-4444-555555555555"
WEB = "http://localhost:3000"
WORK_TENANT = "aaaaaaaa-1111-4222-8333-bbbbbbbbbbbb"
OTHER_TENANT = "cccccccc-1111-4222-8333-dddddddddddd"
SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _issuer(tenant: str) -> str:
    return f"https://login.microsoftonline.com/{tenant}/v2.0"


def _jwk(kid: str, issuer: str = _issuer("{tenantid}"), key=SIGNING_KEY) -> dict:
    # Like Microsoft's real keys, this has an "issuer" and no "alg".
    public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    return {"kty": "RSA", "use": "sig", "kid": kid, "issuer": issuer, "n": public["n"], "e": public["e"]}


class FakeMicrosoft:
    def __init__(self) -> None:
        self.keys = [_jwk("k1")]
        self.kid = "k1"
        self.key = SIGNING_KEY
        self.algorithm = "RS256"
        self.nonce: str | None = None
        self.key_requests = 0
        self.token_requests: list[dict] = []
        self.token_status = 200
        self.user()

    def user(self, sub="ms-1", email="rep@acme.com", tid=WORK_TENANT, **claims) -> None:
        self.claims = {"sub": sub, "email": email, "tid": tid, "iss": _issuer(tid), "name": "Riley Rep"}
        self.claims.update(claims)

    def get(self, url, **_kwargs):
        request = httpx.Request("GET", url)
        if url == microsoft_auth.METADATA_URL:
            return httpx.Response(200, request=request, json={"jwks_uri": "https://ms.test/keys"})
        assert url == "https://ms.test/keys"
        self.key_requests += 1
        return httpx.Response(200, request=request, json={"keys": self.keys})

    def post(self, url, *, data, **_kwargs):
        assert url == "https://login.microsoftonline.com/common/oauth2/v2.0/token"
        self.token_requests.append(data)
        if self.token_status != 200:
            return httpx.Response(self.token_status, json={"error": "invalid_client"})
        now = int(time.time())
        claims = {"aud": CLIENT_ID, "iat": now, "exp": now + 3600, "nonce": self.nonce, **self.claims}
        claims = {key: value for key, value in claims.items() if value is not None}
        token = jwt.encode(claims, self.key, algorithm=self.algorithm, headers={"kid": self.kid})
        return httpx.Response(200, json={"id_token": token})


@pytest.fixture
def microsoft(monkeypatch):
    fake = FakeMicrosoft()
    monkeypatch.setattr(settings, "microsoft_client_id", CLIENT_ID)
    monkeypatch.setattr(settings, "microsoft_client_secret", "test-secret")
    monkeypatch.setattr(microsoft_auth, "_keys", {})
    monkeypatch.setattr(microsoft_auth, "httpx", SimpleNamespace(
        get=fake.get, post=fake.post, HTTPError=httpx.HTTPError
    ))
    return fake


@pytest.fixture
def codes(monkeypatch):
    """Capture the emails with codes as (address, code)."""
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "app.main.send_microsoft_code",
        lambda **kw: sent.append((kw["to_email"], kw["code"])) or True,
    )
    return sent


@pytest.fixture
def notices(monkeypatch):
    sent: list[tuple[str, str, bool]] = []
    monkeypatch.setattr(
        "app.main.send_sign_in_notice",
        lambda **kw: sent.append((kw["to_email"], kw["provider"], kw["added"])) or True,
    )
    return sent


def _start(client, **params):
    resp = client.get(
        "/auth/microsoft/start", params={"origin": WEB, **params}, follow_redirects=False
    )
    assert resp.status_code == 303
    return resp.headers["location"]


def _query(url: str) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


def _callback(client, microsoft, authorize_url: str, **overrides) -> str:
    sent = _query(authorize_url)
    microsoft.nonce = sent["nonce"]
    params = {"code": "one-time-code", "state": sent["state"], **overrides}
    resp = client.get("/auth/microsoft/callback", params=params, follow_redirects=False)
    assert resp.status_code == 303
    return resp.headers["location"]


def _sign_in(client, microsoft, **params) -> str:
    return _callback(client, microsoft, _start(client, **params))


def _waiting(location: str) -> dict[str, str]:
    """What the login page gets after "#"."""
    return {key: values[0] for key, values in parse_qs(urlsplit(location).fragment).items()}


def _enter_code(client, location: str, code: str, **details):
    return client.post(
        "/auth/magic-link/code",
        json={"request_id": _waiting(location)["microsoft"], "code": code, **details},
    )


def _user(email: str) -> UserModel | None:
    with SessionLocal() as db:
        return db.scalar(select(UserModel).where(UserModel.email == email))


# --- Request and ID token ------------------------------------------------------


def test_start_sends_the_documented_request(client, microsoft):
    location = _start(client)
    assert location.startswith("https://login.microsoftonline.com/common/oauth2/v2.0/authorize?")
    query = _query(location)
    assert query["client_id"] == CLIENT_ID
    assert query["response_type"] == "code"
    assert query["response_mode"] == "query"
    assert query["scope"] == "openid email profile"
    assert query["redirect_uri"] == "http://localhost:8000/auth/microsoft/callback"
    assert query["code_challenge_method"] == "S256"
    assert len(query["state"]) >= 30
    assert len(query["nonce"]) >= 30


def test_code_exchange_sends_the_documented_request(client, microsoft, codes):
    _sign_in(client, microsoft)
    sent = microsoft.token_requests[0]
    assert 43 <= len(sent.pop("code_verifier")) <= 128
    assert sent == {
        "code": "one-time-code",
        "client_id": CLIENT_ID,
        "client_secret": "test-secret",
        "redirect_uri": "http://localhost:8000/auth/microsoft/callback",
        "grant_type": "authorization_code",
        "scope": "openid email profile",
    }


def test_without_keys_returns_to_login(client):
    assert _start(client) == f"{WEB}/login?error=microsoft_unavailable&next=%2Fdashboard"


def test_unknown_provider_is_refused(client):
    assert client.get("/auth/other/start").status_code == 422


def test_a_google_response_cannot_finish_a_microsoft_sign_in(client, microsoft, monkeypatch):
    state = _query(_start(client))["state"]
    resp = client.get(
        "/auth/google/callback", params={"code": "c", "state": state}, follow_redirects=False
    )
    assert "error=google_expired" in resp.headers["location"]


def test_cancel_on_microsoft(client, microsoft):
    location = _callback(client, microsoft, _start(client), code=None, error="access_denied")
    assert "error=microsoft_cancelled" in location
    assert microsoft.token_requests == []


@pytest.mark.parametrize(
    "bad_claims",
    [
        {"aud": "99999999-2222-3333-4444-555555555555"},
        {"iss": _issuer(OTHER_TENANT)},
        {"iss": "https://evil.example"},
        {"tid": OTHER_TENANT},
        {"tid": "common", "iss": _issuer("common")},
        {"tid": None},
        {"sub": None},
        {"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200},
        {"nonce": "replayed"},
        {"nonce": ""},
    ],
    ids=["audience", "issuer", "evil-issuer", "tenant", "not-a-guid", "no-tenant", "no-sub",
         "expired", "nonce", "no-nonce"],
)
def test_bad_id_token_is_rejected(client, microsoft, codes, bad_claims):
    microsoft.claims.update(bad_claims)
    assert "error=microsoft_failed" in _sign_in(client, microsoft)
    assert codes == []


def test_id_token_signed_by_another_key_is_rejected(client, microsoft, codes):
    microsoft.key = OTHER_KEY
    assert "error=microsoft_failed" in _sign_in(client, microsoft)
    microsoft.kid = "unknown"
    assert "error=microsoft_failed" in _sign_in(client, microsoft)
    assert codes == []


def test_only_rs256_is_accepted(client, microsoft, codes):
    """A token "signed" with public information must never pass."""
    microsoft.key, microsoft.algorithm = "x" * 64, "HS256"
    assert "error=microsoft_failed" in _sign_in(client, microsoft)
    microsoft.key, microsoft.algorithm = None, "none"
    assert "error=microsoft_failed" in _sign_in(client, microsoft)
    assert codes == []


def test_key_for_one_organization_cannot_sign_for_another(client, microsoft, codes):
    microsoft.keys = [_jwk("k1", issuer=_issuer(OTHER_TENANT))]
    assert "error=microsoft_failed" in _sign_in(client, microsoft)
    microsoft.user(tid=OTHER_TENANT)
    assert "#microsoft=" in _sign_in(client, microsoft)
    assert len(codes) == 1


def test_keys_are_cached_and_a_new_key_is_fetched(client, microsoft, codes):
    _sign_in(client, microsoft)
    _sign_in(client, microsoft)
    assert microsoft.key_requests == 1
    microsoft.keys, microsoft.kid = [_jwk("k2")], "k2"
    assert "#microsoft=" in _sign_in(client, microsoft)
    assert microsoft.key_requests == 2


def test_failed_code_exchange_is_reported(client, microsoft):
    microsoft.token_status = 401
    assert "error=microsoft_failed" in _sign_in(client, microsoft)


# --- First sign-in: the code ---------------------------------------------------


def test_new_user_enters_the_code_and_company(client, microsoft, codes, notices, make_client):
    location = _sign_in(client, microsoft, next="/orders")
    assert location.startswith(f"{WEB}/login?next=%2Forders#")
    waiting = _waiting(location)
    assert (waiting["email"], waiting["name"]) == ("rep@acme.com", "Riley Rep")
    assert client.get("/auth/me").status_code == 401
    assert _user("rep@acme.com") is None

    [(address, code)] = codes
    assert address == "rep@acme.com"
    assert _enter_code(client, location, code).json() == {"status": "details_required"}
    resp = _enter_code(client, location, code, name="Riley", company="Acme")
    assert resp.json() == {"status": "ok", "next_path": "/orders"}
    me = client.get("/auth/me").json()
    assert (me["email"], me["name"], me["company"]) == ("rep@acme.com", "Riley", "Acme")
    assert me["microsoft_connected"] is True
    assert notices == []

    # Next time there is no code, even after the Microsoft email changes or goes away.
    microsoft.user(email=None)
    browser = make_client()
    assert _sign_in(browser, microsoft, next="/orders") == f"{WEB}/orders"
    assert browser.get("/auth/me").json()["user_id"] == me["user_id"]
    assert len(codes) == 1


def test_existing_account_is_connected_after_the_code(
    client, microsoft, codes, notices, make_client
):
    signup(client, "rep@acme.com")
    user_id = client.get("/auth/me").json()["user_id"]
    browser = make_client()
    location = _sign_in(browser, microsoft)
    assert browser.get("/auth/me").status_code == 401
    assert _user("rep@acme.com").microsoft_sub is None
    assert _enter_code(browser, location, codes[-1][1]).json()["status"] == "ok"
    assert browser.get("/auth/me").json()["user_id"] == user_id
    assert notices == [("rep@acme.com", "Microsoft", True)]


def test_faked_email_does_not_open_someone_elses_account(client, microsoft, codes, make_client):
    """The nOAuth attack: any Microsoft admin can give their user your address."""
    signup(client, "victim@acme.com")
    microsoft.user(sub="ms-attacker", email="victim@acme.com", tid=OTHER_TENANT, xms_edov=True)
    attacker = make_client()
    location = _sign_in(attacker, microsoft)
    for _ in range(5):
        wrong = f"{(int(codes[-1][1]) + 1) % 10**6:06d}"
        assert _enter_code(attacker, location, wrong).status_code == 400
    resp = _enter_code(attacker, location, codes[-1][1])
    assert resp.status_code == 429
    assert "link" not in resp.json()["detail"]
    assert attacker.get("/auth/me").status_code == 401
    assert _user("victim@acme.com").microsoft_sub is None


def test_result_does_not_reveal_whether_an_account_exists(client, microsoft, codes, make_client):
    signup(client, "known@acme.com")
    shapes = []
    for email in ("known@acme.com", "unknown@acme.com"):
        microsoft.user(sub=f"ms-{email}", email=email)
        location = _sign_in(make_client(), microsoft)
        waiting = _waiting(location)
        shapes.append((urlsplit(location).path, urlsplit(location).query, sorted(waiting)))
    assert shapes[0] == shapes[1]
    assert len(codes) == 2


def test_waiting_microsoft_login_cannot_be_used_as_a_link(client, microsoft, codes, monkeypatch):
    tokens = iter(["link-token", "request-id"])
    location = None
    monkeypatch.setattr("app.magic_link.token_urlsafe", lambda _n: next(tokens))
    location = _sign_in(client, microsoft)
    assert _waiting(location)["microsoft"] == "request-id"
    resp = client.post(
        "/auth/magic-link/confirm", json={"token": "link-token", "email": "rep@acme.com"}
    )
    assert resp.status_code == 400


def test_code_email_has_no_link(monkeypatch):
    from app import auth_email

    sent: dict = {}
    monkeypatch.setattr(auth_email, "_send", lambda **kw: sent.update(kw) or True)
    assert auth_email.send_microsoft_code(to_email="rep@acme.com", code="012345", ttl_minutes=10)
    for body in (sent["text_body"], sent["html_body"]):
        assert "012345" in body
        assert "Microsoft" in body
        assert "10 minutes" in body
        assert "http" not in body
        assert "href" not in body


def test_plain_login_code_does_not_connect_microsoft(client, microsoft, codes, make_client):
    signup(client, "rep@acme.com")
    _sign_in(make_client(), microsoft)
    signup(make_client(), "rep@acme.com")
    assert _user("rep@acme.com").microsoft_sub is None
    # Logging in also ended the waiting Microsoft login.
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(MagicLinkModel)) == 0


def test_unverified_account_goes_to_the_person_with_the_code(client, microsoft, codes):
    user_id = create_unverified_user("rep@acme.com", name="Attacker")
    location = _sign_in(client, microsoft)
    _enter_code(client, location, codes[-1][1], name="Riley", company="Acme")
    me = client.get("/auth/me").json()
    assert (me["user_id"], me["name"], me["microsoft_connected"]) == (user_id, "Riley", True)


def test_new_microsoft_account_with_the_same_email_replaces_the_old_one(
    client, microsoft, codes, notices, make_client
):
    signup(client, "rep@acme.com")
    _enter_code(client, _sign_in(client, microsoft), codes[-1][1])
    microsoft.user(sub="ms-2", tid=OTHER_TENANT)
    browser = make_client()
    location = _sign_in(browser, microsoft)
    assert _user("rep@acme.com").microsoft_sub == "ms-1"
    _enter_code(browser, location, codes[-1][1])
    assert _user("rep@acme.com").microsoft_sub == "ms-2"
    assert len(notices) == 2


@pytest.mark.parametrize("email", [None, "", "not an email", "a@b.com\r\nBcc: x@evil.example"])
def test_account_without_a_usable_email(client, microsoft, codes, email):
    microsoft.user(email=email)
    assert "error=microsoft_no_email" in _sign_in(client, microsoft)
    assert codes == []


def test_code_emails_to_one_address_are_limited(client, microsoft, codes, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_magic_link_email", 1)
    _sign_in(client, microsoft)
    # The same limit as normal login emails, so it cannot be used to get around it.
    assert client.post("/auth/magic-link", json={"email": "rep@acme.com"}).status_code == 429
    assert "error=microsoft_rate_limited" in _sign_in(client, microsoft)
    assert len(codes) == 1


def test_email_that_cannot_be_sent_is_reported(client, microsoft, monkeypatch):
    monkeypatch.setattr("app.main.send_microsoft_code", lambda **_kw: False)
    assert "error=microsoft_email_failed" in _sign_in(client, microsoft)


# --- Profile -------------------------------------------------------------------


def _link(client, microsoft) -> str:
    resp = client.post("/auth/microsoft/link", json={"origin": WEB})
    assert resp.status_code == 200, resp.text
    return _callback(client, microsoft, resp.json()["url"])


def test_connect_and_disconnect_from_profile(auth_client, microsoft, codes, notices, make_client):
    microsoft.user(email="personal@outlook.com")
    assert _link(auth_client, microsoft) == f"{WEB}/profile?microsoft=connected"
    assert auth_client.get("/auth/me").json()["microsoft_connected"] is True
    browser = make_client()
    _sign_in(browser, microsoft)
    assert browser.get("/auth/me").json()["email"] == "seller@example.com"
    assert codes == []
    assert auth_client.post("/auth/microsoft/link", json={}).status_code == 409

    assert auth_client.post("/auth/microsoft/disconnect").status_code == 200
    assert auth_client.get("/auth/me").json()["microsoft_connected"] is False
    assert [added for _to, _provider, added in notices] == [True, False]
    assert auth_client.post("/auth/microsoft/disconnect").status_code == 409


def test_cannot_connect_a_microsoft_account_used_by_someone_else(
    auth_client, microsoft, codes, make_client
):
    other = make_client()
    _enter_code(other, _sign_in(other, microsoft), codes[-1][1], name="R", company="A")
    assert _link(auth_client, microsoft) == f"{WEB}/profile?error=microsoft_in_use"


def test_connecting_needs_a_recent_login(auth_client, microsoft):
    with SessionLocal() as db:
        old = datetime.now(UTC) - timedelta(minutes=6)
        db.execute(update(SessionRecordModel).values(authenticated_at=old))
        db.commit()
    resp = auth_client.post("/auth/microsoft/link", json={"origin": WEB})
    assert resp.json()["detail"]["code"] == "login_required"
