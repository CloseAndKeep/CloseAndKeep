"""Log in and sign up with an emailed one-time link or 6-digit code."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import create_unverified_user, signup
from sqlalchemy import func, select, update

from app import magic_link
from app.config import settings
from app.db import SessionLocal
from app.models import MagicLinkModel, UserModel

WEB = "http://localhost:3000"
DETAILS = {"name": "Riley Rep", "company": "Acme"}


@pytest.fixture
def outbox(monkeypatch):
    """Capture login emails instead of sending them."""
    sent: list[dict] = []
    monkeypatch.setattr("app.main.send_magic_link", lambda **kw: sent.append(kw) or True)
    return sent


def _request(client, outbox, email="rep@acme.com", **extra) -> str:
    """Ask for a link and return its token."""
    resp = client.post("/auth/magic-link", json={"email": email, "origin": WEB, **extra})
    assert resp.status_code == 200, resp.text
    url = urlsplit(outbox[-1]["link_url"])
    assert f"{url.scheme}://{url.netloc}{url.path}" == f"{WEB}/login/link"
    assert not url.query
    return parse_qs(url.fragment)["token"][0]


def _confirm(client, token: str, email="rep@acme.com", **details):
    return client.post(
        "/auth/magic-link/confirm", json={"token": token, "email": email, **details}
    )


def _user_count() -> int:
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(UserModel))


# --- Signing up --------------------------------------------------------------


def test_signup_creates_the_account_only_when_the_link_is_used(client, outbox):
    token = _request(client, outbox, email=" Rep@Acme.com ", **DETAILS)
    assert _user_count() == 0
    assert _confirm(client, token).json() == {"status": "ok", "next_path": "/dashboard"}
    me = client.get("/auth/me").json()
    assert me["email"] == "rep@acme.com"
    assert (me["name"], me["company"]) == ("Riley Rep", "Acme")
    assert me["email_verified"] is True


def test_new_email_on_login_is_asked_for_details_first(client, outbox):
    token = _request(client, outbox)
    assert _confirm(client, token).json() == {"status": "details_required"}
    assert _confirm(client, token, name="Riley", company="  ").json()["status"] == "details_required"
    assert client.get("/auth/me").status_code == 401
    assert _user_count() == 0
    # Asking for details does not use up the link.
    assert _confirm(client, token, **DETAILS).json()["status"] == "ok"
    assert client.get("/auth/me").json()["company"] == "Acme"


def test_admin_allowlist_applies(client, outbox):
    token = _request(client, outbox, email="admin@example.com", **DETAILS)
    _confirm(client, token, email="admin@example.com")
    assert client.get("/auth/me").json()["role"] == "admin"


# --- Logging in --------------------------------------------------------------


def test_existing_user_logs_in_and_keeps_their_account(client, outbox, make_client):
    signup(client, "rep@acme.com", name="Original")
    user_id = client.get("/auth/me").json()["user_id"]
    browser = make_client()
    # Details typed on the signup page do not overwrite an existing account.
    token = _request(browser, outbox, name="Someone Else", company="Other")
    assert _confirm(browser, token).json()["status"] == "ok"
    me = browser.get("/auth/me").json()
    assert me["user_id"] == user_id
    assert me["name"] == "Original"


def test_returns_to_the_page_login_started_from(client, outbox):
    path = "/oauth/mcp/authorize?client_id=mcp_1&state=a%2Bb"
    token = _request(client, outbox, next=path, **DETAILS)
    assert _confirm(client, token).json()["next_path"] == path


def test_unsafe_origin_and_next_are_ignored(client, outbox):
    resp = client.post(
        "/auth/magic-link",
        json={
            "email": "rep@acme.com",
            "origin": "https://evil.example",
            "next": "//evil.example",
            **DETAILS,
        },
    )
    assert resp.status_code == 200
    url = outbox[-1]["link_url"]
    assert url.startswith(f"{WEB}/login/link#token=")
    token = url.split("token=")[1].split("&")[0]
    assert _confirm(client, token).json()["next_path"] == "/dashboard"


def test_login_replaces_another_users_session(client, outbox):
    signup(client, "previous@example.com")
    previous_id = client.get("/auth/me").json()["user_id"]
    _confirm(client, _request(client, outbox, **DETAILS))
    assert client.get("/auth/me").json()["user_id"] != previous_id


# --- Link safety -------------------------------------------------------------


def test_link_works_once(client, outbox, make_client):
    token = _request(client, outbox, **DETAILS)
    assert _confirm(client, token).status_code == 200
    again = make_client()
    assert _confirm(again, token).status_code == 400
    assert again.get("/auth/me").status_code == 401


def test_using_one_link_cancels_the_others(client, outbox, make_client):
    first = _request(client, outbox, **DETAILS)
    second = _request(client, outbox, **DETAILS)
    other = _request(client, outbox, email="else@acme.com", **DETAILS)
    assert _confirm(client, second).status_code == 200
    assert _confirm(make_client(), first).status_code == 400
    assert _confirm(make_client(), other, email="else@acme.com").status_code == 200


def test_expired_link_is_rejected_and_cleaned_up(client, outbox):
    token = _request(client, outbox, **DETAILS)
    with SessionLocal() as db:
        db.execute(
            update(MagicLinkModel).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        db.commit()
    assert _confirm(client, token).status_code == 400
    _request(client, outbox, email="else@acme.com")
    with SessionLocal() as db:
        assert db.scalars(select(MagicLinkModel.email)).all() == ["else@acme.com"]


def test_link_needs_the_email_it_was_sent_to(client, outbox):
    token = _request(client, outbox, **DETAILS)
    assert _confirm(client, token, email="victim@acme.com").status_code == 403
    assert client.get("/auth/me").status_code == 401
    # A typo does not use up the link.
    assert _confirm(client, token, email=" Rep@Acme.com ").status_code == 200


def test_link_lasts_at_most_ten_minutes(client, outbox):
    _request(client, outbox)
    assert outbox[-1]["ttl_minutes"] == 10
    with SessionLocal() as db:
        expires_at = db.scalar(select(MagicLinkModel.expires_at)).replace(tzinfo=UTC)
    assert expires_at <= datetime.now(UTC) + timedelta(minutes=10)


def test_unknown_link_is_rejected(client):
    assert _confirm(client, "made-up").status_code == 400


def test_token_is_not_stored_in_plain_text(client, outbox):
    token = _request(client, outbox)
    with SessionLocal() as db:
        link = db.scalar(select(MagicLinkModel))
    assert token not in (link.token_hash, link.next_path)


def test_unverified_account_goes_to_the_real_owner(client, outbox):
    """Details from someone who used another person's email must not survive."""
    user_id = create_unverified_user("rep@acme.com", name="Attacker")
    token = _request(client, outbox)
    assert _confirm(client, token).json()["status"] == "details_required"
    assert _confirm(client, token, **DETAILS).json()["status"] == "ok"
    me = client.get("/auth/me").json()
    assert me["user_id"] == user_id
    assert (me["name"], me["company"]) == ("Riley Rep", "Acme")


# --- 6-digit code ------------------------------------------------------------


def _request_code(client, outbox, email="rep@acme.com", **extra) -> tuple[str, str]:
    """Ask for a login email. Returns what the browser keeps and the emailed code."""
    resp = client.post("/auth/magic-link", json={"email": email, "origin": WEB, **extra})
    assert resp.status_code == 200, resp.text
    return resp.json()["request_id"], outbox[-1]["code"]


def _enter(client, request_id: str, code: str, **details):
    return client.post(
        "/auth/magic-link/code", json={"request_id": request_id, "code": code, **details}
    )


def _wrong(code: str) -> str:
    return f"{(int(code) + 1) % 10**6:06d}"


def test_code_signs_up_and_opens_the_page_login_started_from(client, outbox):
    path = "/oauth/mcp/authorize?client_id=mcp_1"
    request_id, code = _request_code(client, outbox, next=path, **DETAILS)
    assert len(code) == 6 and code.isdigit()
    assert _user_count() == 0
    assert _enter(client, request_id, code).json() == {"status": "ok", "next_path": path}
    me = client.get("/auth/me").json()
    assert (me["email"], me["name"], me["company"]) == ("rep@acme.com", "Riley Rep", "Acme")


def test_code_logs_in_an_existing_user(client, outbox, make_client):
    signup(client, "rep@acme.com", name="Original")
    browser = make_client()
    request_id, code = _request_code(browser, outbox)
    # People paste codes with spaces.
    assert _enter(browser, request_id, f" {code[:3]} {code[3:]} ").json()["status"] == "ok"
    assert browser.get("/auth/me").json()["name"] == "Original"


def test_code_for_a_new_email_asks_for_details_first(client, outbox):
    request_id, code = _request_code(client, outbox)
    for _ in range(4):
        assert _enter(client, request_id, _wrong(code)).status_code == 400
    # A right code does not run out of tries while the details are filled in.
    assert _enter(client, request_id, code).json() == {"status": "details_required"}
    assert _enter(client, request_id, code, name="Riley").json()["status"] == "details_required"
    assert _user_count() == 0
    assert _enter(client, request_id, code, **DETAILS).json()["status"] == "ok"


def test_code_works_only_in_the_browser_that_asked(client, outbox, make_client):
    _, first = _request_code(client, outbox, **DETAILS)
    other_id, _ = _request_code(make_client(), outbox, email="attacker@acme.com", **DETAILS)
    assert _enter(client, "made-up", first).status_code == 400
    assert _enter(client, other_id, first).status_code == 400
    assert client.get("/auth/me").status_code == 401


def test_code_and_link_can_only_be_used_once(client, outbox, make_client):
    request_id, code = _request_code(client, outbox, **DETAILS)
    token = outbox[-1]["link_url"].split("token=")[1].split("&")[0]
    assert _enter(client, request_id, code).status_code == 200
    assert _enter(make_client(), request_id, code).status_code == 400
    assert _confirm(make_client(), token).status_code == 400

    request_id, code = _request_code(client, outbox)
    token = outbox[-1]["link_url"].split("token=")[1]
    assert _confirm(client, token).status_code == 200
    assert _enter(make_client(), request_id, code).status_code == 400


def test_expired_code_is_rejected(client, outbox):
    request_id, code = _request_code(client, outbox, **DETAILS)
    with SessionLocal() as db:
        db.execute(
            update(MagicLinkModel).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        db.commit()
    assert _enter(client, request_id, code).status_code == 400
    assert client.get("/auth/me").status_code == 401


def test_code_stops_working_after_five_wrong_tries_but_the_link_does_not(client, outbox):
    request_id, code = _request_code(client, outbox, **DETAILS)
    for _ in range(5):
        assert _enter(client, request_id, _wrong(code)).status_code == 400
    assert _enter(client, request_id, code).status_code == 429
    assert client.get("/auth/me").status_code == 401
    token = outbox[-1]["link_url"].split("token=")[1].split("&")[0]
    assert _confirm(client, token).status_code == 200


def test_new_emails_do_not_give_unlimited_tries(client, outbox, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_login_code_email", 3)
    for _ in range(3):
        request_id, code = _request_code(client, outbox, **DETAILS)
        assert _enter(client, request_id, _wrong(code)).status_code == 400
    request_id, code = _request_code(client, outbox, **DETAILS)
    assert _enter(client, request_id, code).status_code == 429
    # Other people are not affected.
    request_id, code = _request_code(client, outbox, email="else@acme.com", **DETAILS)
    assert _enter(client, request_id, code).status_code == 200


def test_code_is_stored_like_a_password(client, outbox, _fast_code_hashing):
    first_id, code = _request_code(client, outbox)
    with SessionLocal() as db:
        link = db.scalar(select(MagicLinkModel))
    assert code not in link.code_hash
    assert first_id != link.request_hash
    # Salted, so the same code never has the same hash.
    assert magic_link._hash_code(code, b"a" * 16) != magic_link._hash_code(code, b"b" * 16)
    # OWASP's minimum for scrypt.
    assert _fast_code_hashing == {"n": 2**14, "r": 8, "p": 5}


def test_row_added_by_the_previous_version_has_no_code(client, outbox):
    """While this deploys, the old version adds rows without a code."""
    request_id, code = _request_code(client, outbox, **DETAILS)
    with SessionLocal() as db:
        db.execute(update(MagicLinkModel).values(code_hash=None))
        db.commit()
    assert _enter(client, request_id, code).status_code == 400


# --- Requesting --------------------------------------------------------------


def test_response_does_not_reveal_whether_an_account_exists(client, outbox, make_client):
    signup(client, "known@acme.com")
    browser = make_client()
    known = browser.post("/auth/magic-link", json={"email": "known@acme.com"})
    unknown = browser.post("/auth/magic-link", json={"email": "unknown@acme.com"})
    assert known.status_code == unknown.status_code == 200
    assert known.json()["message"] == unknown.json()["message"]
    assert known.json().keys() == unknown.json().keys()
    assert len(outbox) == 2


def test_failed_send_is_reported(client, monkeypatch):
    monkeypatch.setattr("app.main.send_magic_link", lambda **_kw: False)
    assert client.post("/auth/magic-link", json={"email": "rep@acme.com"}).status_code == 503


def test_one_sender_cannot_use_up_another_persons_links(client, outbox, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_magic_link_email", 2)
    monkeypatch.setattr(settings, "rate_limit_magic_link_email_total", 3)
    ip = "203.0.113.1"
    monkeypatch.setattr("app.main.client_ip", lambda _request: ip)
    _request(client, outbox)
    _request(client, outbox)
    body = {"email": "REP@acme.com"}
    assert client.post("/auth/magic-link", json=body).status_code == 429
    # Someone else can still ask, until the address reaches its total.
    ip = "203.0.113.2"
    _request(client, outbox)
    assert client.post("/auth/magic-link", json=body).status_code == 429
    assert len(outbox) == 3
    _request(client, outbox, email="else@acme.com")


def test_signup_and_login_links_are_worded_differently(client, outbox):
    _request(client, outbox, **DETAILS)
    assert outbox[-1]["is_signup"] is True
    assert outbox[-1]["link_url"].endswith("&signup=1")
    _request(client, outbox)
    assert outbox[-1]["is_signup"] is False
    assert "signup" not in outbox[-1]["link_url"]


@pytest.mark.parametrize(
    ("is_signup", "subject", "button"),
    [
        (True, "Verify your Close & Keep email", "Verify email</a>"),
        (False, "Your Close & Keep login code", "Log in</a>"),
    ],
)
def test_email_contains_the_link_and_expiry(monkeypatch, is_signup, subject, button):
    from app import auth_email

    sent: dict = {}
    monkeypatch.setattr(auth_email, "_send", lambda **kw: sent.update(kw) or True)
    url = f"{WEB}/login/link#token=abc"
    assert auth_email.send_magic_link(
        to_email="rep@acme.com", link_url=url, code="048213", ttl_minutes=10, is_signup=is_signup
    )
    assert sent["to"] == "rep@acme.com"
    assert sent["subject"] == subject
    assert button in sent["html_body"]
    for body in (sent["text_body"], sent["html_body"]):
        assert url in body
        assert "048213" in body
        assert "Never share this code" in body
        assert "10 minutes" in body
