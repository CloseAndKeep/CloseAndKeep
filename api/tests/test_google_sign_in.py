"""Sign in with Google: state, ID token checks, and account matching.

Google's HTTP endpoints are faked, but ID tokens are really signed and go
through the real ``google-auth`` verification.
"""

from __future__ import annotations

import base64
import json
import time
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from conftest import signup, signup_payload
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID
from sqlalchemy import select, update

from app import google_auth
from app.config import settings
from app.db import SessionLocal
from app.models import SessionRecordModel, UserModel
from app.web_urls import MAX_NEXT_PATH_LENGTH, safe_next_path, web_origin

CLIENT_ID = "test-client.apps.googleusercontent.com"
WEB = "http://localhost:3000"
KEY_ID = "test-key"


def _make_key():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    return key, cert.public_bytes(serialization.Encoding.PEM).decode()


SIGNING_KEY, SIGNING_CERT = _make_key()
OTHER_KEY, _ = _make_key()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _sign(claims: dict, key=SIGNING_KEY) -> str:
    header = {"alg": "RS256", "kid": KEY_ID, "typ": "JWT"}
    signed = f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(claims).encode())}"
    signature = key.sign(signed.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{signed}.{_b64(signature)}"


class FakeGoogle:
    """Stands in for Google's discovery, token and certificate endpoints."""

    def __init__(self) -> None:
        self.claims: dict = {}
        self.key = SIGNING_KEY
        self.nonce: str | None = None
        self.token_requests: list[dict] = []
        self.token_status = 200
        self.discovery_requests = 0
        self.issuer = "https://accounts.google.com"

    def user(self, sub="g-1", email="rep@gmail.com", **claims) -> None:
        self.claims = {"sub": sub, "email": email, "email_verified": True, "name": "Riley Rep"}
        self.claims.update(claims)

    def get(self, url, **_kwargs):
        assert url == google_auth.DISCOVERY_URL
        self.discovery_requests += 1
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            headers={"cache-control": "public, max-age=3600"},
            json={
                "issuer": self.issuer,
                "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
                "token_endpoint": "https://oauth2.googleapis.com/token",
            },
        )

    def post(self, url, *, data, **_kwargs):
        assert url == "https://oauth2.googleapis.com/token"
        self.token_requests.append(data)
        if self.token_status != 200:
            return httpx.Response(self.token_status, json={"error": "invalid_grant"})
        now = int(time.time())
        claims = {
            "iss": "https://accounts.google.com",
            "aud": CLIENT_ID,
            "iat": now,
            "exp": now + 3600,
            "nonce": self.nonce,
            **self.claims,
        }
        return httpx.Response(200, json={"id_token": _sign(claims, self.key)})

    def certs_request(self):
        def request(url, method="GET", **_kwargs):
            return SimpleNamespace(status=200, data=json.dumps({KEY_ID: SIGNING_CERT}).encode())

        return request


@pytest.fixture
def google(monkeypatch):
    fake = FakeGoogle()
    fake.user()
    monkeypatch.setattr(settings, "google_client_id", CLIENT_ID)
    monkeypatch.setattr(settings, "google_client_secret", "test-secret")
    monkeypatch.setattr(google_auth, "_discovery", None)
    monkeypatch.setattr(google_auth, "httpx", SimpleNamespace(
        get=fake.get, post=fake.post, HTTPError=httpx.HTTPError
    ))
    monkeypatch.setattr(google_auth.google_requests, "Request", fake.certs_request)
    return fake


def _start(client, **params):
    resp = client.get(
        "/auth/google/start", params={"origin": WEB, **params}, follow_redirects=False
    )
    assert resp.status_code == 303
    return resp


def _query(url: str) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


def _callback(client, google, authorize_url: str, **overrides):
    sent = _query(authorize_url)
    if google.nonce is None:
        google.nonce = sent["nonce"]
    params = {"code": "one-time-code", "state": sent["state"], **overrides}
    resp = client.get("/auth/google/callback", params=params, follow_redirects=False)
    google.nonce = None
    assert resp.status_code == 303
    return resp.headers["location"]


def _sign_in(client, google, **params) -> str:
    return _callback(client, google, _start(client, **params).headers["location"])


def _user(email: str) -> UserModel | None:
    with SessionLocal() as db:
        return db.scalar(select(UserModel).where(UserModel.email == email))


# --- Starting ----------------------------------------------------------------


def test_start_sends_the_documented_request(client, google):
    location = _start(client).headers["location"]
    assert location.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    query = _query(location)
    assert query["client_id"] == CLIENT_ID
    assert query["response_type"] == "code"
    assert query["scope"] == "openid email profile"
    assert query["redirect_uri"] == "http://localhost:8000/auth/google/callback"
    assert len(query["state"]) >= 30
    assert len(query["nonce"]) >= 30
    assert query["state"] != query["nonce"]


def test_discovery_from_another_issuer_is_rejected(client, google):
    google.issuer = "https://evil.example"
    assert "error=google_failed" in _start(client).headers["location"]


def test_code_exchange_proves_it_started_the_request(client, google):
    location = _start(client).headers["location"]
    sent = _query(location)
    assert sent["code_challenge_method"] == "S256"
    _callback(client, google, location)
    verifier = google.token_requests[-1]["code_verifier"]
    assert 43 <= len(verifier) <= 128
    assert _b64(sha256(verifier.encode()).digest()) == sent["code_challenge"]


def test_code_challenge_matches_the_rfc_7636_example():
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert google_auth.code_challenge(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_secure_state_cookie_is_locked_to_this_host(client, google, monkeypatch):
    monkeypatch.setattr(settings, "session_cookie_secure", True)
    cookie = _start(client).headers["set-cookie"]
    assert cookie.startswith("__Host-closeandkeep_google_signin=")
    assert "Secure" in cookie
    assert "Path=/" in cookie
    assert "Domain" not in cookie
    # A cookie without the prefix, which a subdomain could set, is ignored.
    value = cookie.split("=", 1)[1].split(";")[0]
    state = google_auth.decode_pending(value).state
    resp = client.get(
        "/auth/google/callback",
        params={"code": "x", "state": state},
        headers={"cookie": f"closeandkeep_google_signin={value}"},
        follow_redirects=False,
    )
    assert "error=google_expired" in resp.headers["location"]


def test_state_cookie_is_http_only_and_lax(client, google):
    cookie = _start(client).headers["set-cookie"]
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    assert "Max-Age=600" in cookie


def test_start_without_keys_returns_to_login(client):
    location = _start(client, next="/orders").headers["location"]
    assert location == f"{WEB}/login?error=google_unavailable&next=%2Forders"


def test_discovery_document_is_cached(client, google):
    _start(client)
    _start(client)
    assert google.discovery_requests == 1


def test_start_is_rate_limited(client, google, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_auth_ip", 1)
    _start(client)
    assert "error=google_rate_limited" in _start(client).headers["location"]


@pytest.mark.parametrize(
    ("origin", "expected"),
    [
        ("https://www.closeandkeep.com", "https://www.closeandkeep.com"),
        ("https://closeandkeep.com", "https://closeandkeep.com"),
        ("https://evil.example", "https://closeandkeep.com"),
        ("https://closeandkeep.com.evil.example", "https://closeandkeep.com"),
        ("http://closeandkeep.com", "https://closeandkeep.com"),
        (None, "https://closeandkeep.com"),
    ],
)
def test_production_returns_to_the_host_sign_in_started_on(monkeypatch, origin, expected):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "web_base_url", "https://closeandkeep.com")
    resolved = web_origin(origin)
    assert resolved == expected
    assert google_auth.redirect_uri(resolved) == f"{expected}/__cak_api/auth/google/callback"


@pytest.mark.parametrize(
    "raw",
    [None, "", "orders", "//evil.example", "https://evil.example", "/\\evil.example",
     "/a\r\nSet-Cookie: x=1", "/" + "a" * 3000],
)
def test_unsafe_next_path_falls_back_to_dashboard(raw):
    assert safe_next_path(raw) == "/dashboard"


def test_longest_next_path_still_fits_in_a_cookie():
    longest = "/" + "a" * (MAX_NEXT_PATH_LENGTH - 1)
    pending = google_auth.new_pending_sign_in(
        origin="https://www.closeandkeep.com", next_path=longest, link_user_id=10**9
    )
    assert pending.next_path == longest
    assert len(google_auth.encode_pending(pending)) < 3900


# --- Finishing ---------------------------------------------------------------


def test_new_user_is_created_and_signed_in(client, google):
    assert _sign_in(client, google) == f"{WEB}/dashboard"
    me = client.get("/auth/me").json()
    assert me["email"] == "rep@gmail.com"
    assert me["name"] == "Riley Rep"
    assert me["role"] == "user"
    assert me["google_connected"] is True
    assert me["has_password"] is False
    assert google.token_requests[0].pop("code_verifier")
    assert google.token_requests == [
        {
            "code": "one-time-code",
            "client_id": CLIENT_ID,
            "client_secret": "test-secret",
            "redirect_uri": "http://localhost:8000/auth/google/callback",
            "grant_type": "authorization_code",
        }
    ]


def test_returns_to_the_ai_connect_page_it_came_from(client, google):
    path = "/oauth/mcp/authorize?client_id=mcp_1&state=a%2Bb&redirect_uri=https%3A%2F%2Fclaude.ai"
    assert _sign_in(client, google, next="/orders?x=1") == f"{WEB}/orders?x=1"
    assert _sign_in(client, google, next=path) == f"{WEB}{path}"


def test_returning_user_is_matched_by_sub_not_email(client, google, make_client):
    _sign_in(client, google)
    first_id = client.get("/auth/me").json()["user_id"]
    google.user(email="renamed@gmail.com")
    other = make_client()
    _sign_in(other, google)
    me = other.get("/auth/me").json()
    assert me["user_id"] == first_id
    assert me["email"] == "rep@gmail.com"


def test_admin_allowlist_applies(client, google):
    google.user(email="admin@example.com", hd="example.com")
    _sign_in(client, google)
    assert client.get("/auth/me").json()["role"] == "admin"


def test_sign_in_replaces_a_guest_session(client, google):
    client.post("/auth/guest")
    guest_id = client.get("/auth/me").json()["user_id"]
    _sign_in(client, google)
    assert client.get("/auth/me").json()["is_guest"] is False
    with SessionLocal() as db:
        assert db.get(UserModel, guest_id) is None


def test_wrong_or_missing_state_is_rejected(client, google, make_client):
    url = _start(client).headers["location"]
    assert "error=google_expired" in _callback(client, google, url, state="forged")
    # A callback opened in a different browser has no state cookie.
    url = _start(client).headers["location"]
    assert "error=google_expired" in _callback(make_client(), google, url)
    assert google.token_requests == []
    assert client.get("/auth/me").status_code == 401


def test_state_works_only_once(client, google):
    url = _start(client).headers["location"]
    assert _callback(client, google, url) == f"{WEB}/dashboard"
    assert "error=google_expired" in _callback(client, google, url)


def test_malformed_state_cookie_is_rejected(client, google):
    client.cookies.set(google_auth.STATE_COOKIE_NAME, "not-valid")
    resp = client.get(
        "/auth/google/callback", params={"code": "c", "state": "s"}, follow_redirects=False
    )
    assert resp.headers["location"] == f"{WEB}/login?error=google_expired&next=%2Fdashboard"


def test_user_cancels_on_google(client, google):
    url = _start(client, next="/orders").headers["location"]
    location = _callback(client, google, url, code=None, error="access_denied")
    assert location == f"{WEB}/login?error=google_cancelled&next=%2Forders"
    assert google.token_requests == []


@pytest.mark.parametrize(
    "bad_claims",
    [
        {"aud": "someone-else.apps.googleusercontent.com"},
        {"iss": "https://evil.example"},
        {"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200},
        {"nonce": "replayed"},
        {"nonce": None},
        {"email": None},
    ],
    ids=["audience", "issuer", "expired", "nonce", "no-nonce", "no-email"],
)
def test_bad_id_token_is_rejected(client, google, bad_claims):
    google.claims.update(bad_claims)
    assert "error=google_failed" in _sign_in(client, google)
    assert client.get("/auth/me").status_code == 401
    assert _user("rep@gmail.com") is None


def test_id_token_signed_by_another_key_is_rejected(client, google):
    google.key = OTHER_KEY
    assert "error=google_failed" in _sign_in(client, google)
    assert _user("rep@gmail.com") is None


def test_failed_code_exchange_is_reported(client, google):
    google.token_status = 400
    assert "error=google_failed" in _sign_in(client, google)


# --- Matching existing accounts ----------------------------------------------


def test_verified_account_is_linked_when_google_controls_the_email(client, google, make_client):
    signup(client, "rep@gmail.com", "hunter2-correct-horse")
    user_id = client.get("/auth/me").json()["user_id"]
    browser = make_client()
    _sign_in(browser, google)
    me = browser.get("/auth/me").json()
    assert me["user_id"] == user_id
    # The owner's password keeps working.
    assert me["has_password"] is True


def test_workspace_email_is_linked(client, google, make_client):
    signup(client, "rep@acme.com")
    google.user(email="rep@acme.com", hd="acme.com")
    browser = make_client()
    _sign_in(browser, google)
    assert browser.get("/auth/me").json()["email"] == "rep@acme.com"


def test_email_google_does_not_control_is_not_linked(client, google, make_client):
    signup(client, "rep@acme.com")
    google.user(email="rep@acme.com")
    browser = make_client()
    assert "error=google_use_password" in _sign_in(browser, google)
    assert browser.get("/auth/me").status_code == 401
    assert _user("rep@acme.com").google_sub is None


def test_unverified_account_loses_its_old_password(client, google):
    """Someone who signed up with another person's email must not keep access."""
    payload = signup_payload("rep@gmail.com", "attacker-pass-123", name="Attacker")
    assert client.post("/auth/signup", json=payload).status_code == 200
    _sign_in(client, google)
    me = client.get("/auth/me").json()
    assert me["name"] == "Riley Rep"
    assert me["has_password"] is False
    login = client.post(
        "/auth/login", json={"email": "rep@gmail.com", "password": "attacker-pass-123"}
    )
    assert login.status_code == 401


def test_new_account_must_verify_an_email_google_does_not_control(client, google):
    google.user(email="rep@acme.com")
    location = _sign_in(client, google)
    assert location.startswith(f"{WEB}/check-email?email=rep%40acme.com")
    assert client.get("/auth/me").status_code == 401
    # Signing in again does not get around it.
    assert "/check-email" in _sign_in(client, google)
    assert client.get("/auth/me").status_code == 401


def test_real_owner_replaces_an_unproven_google_account(client, google, make_client):
    google.user(sub="g-old", email="rep@acme.com")
    _sign_in(client, google)
    google.user(sub="g-owner", email="rep@acme.com", hd="acme.com")
    owner = make_client()
    assert _sign_in(owner, google) == f"{WEB}/dashboard"
    assert _user("rep@acme.com").google_sub == "g-owner"


@pytest.fixture
def verify_token(monkeypatch):
    """Capture verification emails. Returns the newest token."""
    urls: list[str] = []
    monkeypatch.setattr(
        "app.main.send_email_verification", lambda **kw: urls.append(kw["verify_url"]) or True
    )
    return lambda: urls[-1].split("token=")[1]


def test_verifying_the_email_removes_an_unproven_google_login(
    client, google, make_client, verify_token
):
    """A stranger's Google account must not survive the owner's verification click."""
    google.user(sub="g-stranger", email="rep@acme.com")
    _sign_in(client, google)
    owner = make_client()
    resp = owner.post("/auth/verify-email", json={"token": verify_token()})
    assert resp.json()["next_path"] == "/profile?google=reconnect"
    assert owner.get("/auth/me").json()["google_connected"] is False
    assert "error=google_use_password" in _sign_in(client, google)
    assert client.get("/auth/me").status_code == 401
    # The owner can connect Google again.
    google.user(sub="g-owner", email="rep@acme.com")
    assert _link(owner, google) == f"{WEB}/profile?google=connected"


def test_reused_email_does_not_take_over_a_connected_account(client, google, make_client):
    google.user(sub="g-first", email="rep@acme.com", hd="acme.com")
    _sign_in(client, google)
    google.user(sub="g-second", email="rep@acme.com", hd="acme.com")
    browser = make_client()
    assert "error=google_other_account" in _sign_in(browser, google)
    assert browser.get("/auth/me").status_code == 401


# --- Password routes for Google-only accounts --------------------------------


def test_google_only_account_has_no_password_login(client, google):
    _sign_in(client, google)
    login = client.post("/auth/login", json={"email": "rep@gmail.com", "password": ""})
    assert login.status_code == 401
    change = client.post(
        "/auth/me/password",
        json={"current_password": "anything", "new_password": "brand-new-pass-1"},
    )
    assert change.status_code == 400
    assert "Google" in change.json()["detail"]


# --- Connecting from Profile -------------------------------------------------


@pytest.fixture
def notices(monkeypatch):
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "app.main.send_google_sign_in_notice",
        lambda **kw: sent.append((kw["to_email"], "added" if kw["added"] else "removed")) or True,
    )
    return sent


def _link(client, google) -> str:
    resp = client.post("/auth/google/link", json={"origin": WEB})
    assert resp.status_code == 200, resp.text
    return _callback(client, google, resp.json()["url"])


def test_signed_in_user_can_connect_a_different_email(auth_client, google, make_client):
    google.user(email="personal@gmail.com")
    assert _link(auth_client, google) == f"{WEB}/profile?google=connected"
    assert auth_client.get("/auth/me").json()["google_connected"] is True
    browser = make_client()
    _sign_in(browser, google)
    assert browser.get("/auth/me").json()["email"] == "seller@example.com"


def test_cannot_connect_a_google_account_used_by_someone_else(auth_client, google, make_client):
    _sign_in(make_client(), google)
    assert _link(auth_client, google) == f"{WEB}/profile?error=google_in_use"
    assert auth_client.get("/auth/me").json()["google_connected"] is False


def test_connect_finishes_only_in_the_same_users_session(auth_client, google, make_client):
    url = auth_client.post("/auth/google/link", json={"origin": WEB}).json()["url"]
    signup(auth_client, "second@example.com")
    assert _callback(auth_client, google, url) == f"{WEB}/profile?error=google_expired"
    assert _user("seller@example.com").google_sub is None
    assert _user("second@example.com").google_sub is None


def test_connect_requires_a_full_session(client, google, make_client):
    assert client.post("/auth/google/link", json={}).status_code == 401
    client.post("/auth/guest")
    assert client.post("/auth/google/link", json={}).status_code == 403

    owner = make_client()
    signup(owner, "keys@example.com")
    key = owner.post("/api-keys", json={"name": "Agent"}).json()["api_key"]
    resp = make_client().post(
        "/auth/google/link", json={}, headers={"Authorization": f"Bearer {key}"}
    )
    assert resp.status_code == 403


def _age_login(**delta) -> None:
    with SessionLocal() as db:
        db.execute(update(SessionRecordModel).values(**delta))
        db.commit()


@pytest.mark.parametrize("logged_in_at", [None, datetime.now(UTC) - timedelta(minutes=6)])
def test_connect_needs_a_recent_login(auth_client, google, logged_in_at):
    _age_login(authenticated_at=logged_in_at)
    resp = auth_client.post("/auth/google/link", json={"origin": WEB})
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "login_required"


def test_refreshing_a_session_does_not_count_as_logging_in(auth_client, google):
    now = datetime.now(UTC)
    _age_login(authenticated_at=now - timedelta(minutes=6), expires_at=now + timedelta(seconds=60))
    before = auth_client.cookies.get(settings.session_cookie_name)
    assert auth_client.get("/auth/me").status_code == 200
    assert auth_client.cookies.get(settings.session_cookie_name) != before
    assert auth_client.post("/auth/google/link", json={}).status_code == 403


def test_user_is_emailed_when_google_is_added(auth_client, google, make_client, notices):
    google.user(email="personal@gmail.com")
    _link(auth_client, google)
    assert notices == [("seller@example.com", "added")]
    # Also when Google is added by signing in, but not for later logins or new accounts.
    signup(make_client(), "rep@gmail.com")
    google.user(sub="g-2", email="rep@gmail.com")
    _sign_in(make_client(), google)
    _sign_in(make_client(), google)
    google.user(sub="g-3", email="new@gmail.com")
    _sign_in(make_client(), google)
    assert notices == [("seller@example.com", "added"), ("rep@gmail.com", "added")]


def test_disconnected_google_account_can_no_longer_log_in(
    auth_client, google, make_client, notices
):
    google.user(email="personal@gmail.com")
    _link(auth_client, google)
    assert auth_client.post("/auth/google/disconnect").status_code == 200
    assert auth_client.get("/auth/me").json()["google_connected"] is False
    assert notices[-1] == ("seller@example.com", "removed")
    browser = make_client()
    _sign_in(browser, google)
    assert browser.get("/auth/me").json()["email"] == "personal@gmail.com"
    assert auth_client.post("/auth/google/disconnect").status_code == 409


def test_disconnect_needs_a_recent_login(auth_client, google):
    _link(auth_client, google)
    _age_login(authenticated_at=datetime.now(UTC) - timedelta(minutes=6))
    resp = auth_client.post("/auth/google/disconnect")
    assert resp.json()["detail"]["code"] == "login_required"
    assert _user("seller@example.com").google_sub == "g-1"


def test_notice_email_says_what_changed(monkeypatch):
    from app import auth_email

    sent: dict = {}
    monkeypatch.setattr(auth_email, "_send", lambda **kw: sent.update(kw) or True)
    for added, words in ((True, "added to"), (False, "removed from")):
        auth_email.send_google_sign_in_notice(
            to_email="rep@acme.com", added=added, contact_url=f"{WEB}/contact"
        )
        assert words in sent["subject"]
        assert f"{WEB}/contact" in sent["text_body"]


def test_google_error_text_cannot_forge_log_lines(client, google, caplog):
    location = _start(client).headers["location"]
    _callback(client, google, location, error="x\nERROR forged line")
    assert "forged" in caplog.text
    assert "\nERROR forged" not in caplog.text


def test_connect_twice_is_refused(auth_client, google):
    _link(auth_client, google)
    assert auth_client.post("/auth/google/link", json={}).status_code == 409
