"""Finishing a sign-up: someone new confirmed their email but still owes a name and company."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from conftest import create_unverified_user, finish_signup, signup
from sqlalchemy import func, select, update

from app import pending_signup
from app.config import settings
from app.db import SessionLocal
from app.models import PendingSignupModel, UserModel

EMAIL = "rep@acme.com"
DETAILS = {"name": "Riley Rep", "company": "Acme"}


def _start(client, *, email=EMAIL, email_verified=True, **fields) -> str:
    """Put an unfinished sign-up in this browser and return its token."""
    with SessionLocal() as db:
        token = pending_signup.create(
            db,
            email=email,
            email_verified=email_verified,
            name=None,
            next_path="/orders",
            **fields,
        )
        db.commit()
    client.cookies.set(pending_signup.cookie_name(), token)
    return token


def _post(client, **changes):
    return client.post("/auth/signup/details", json={**DETAILS, **changes})


def _count(model) -> int:
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(model))


def test_no_account_and_no_login_until_it_is_finished(client):
    _start(client)
    assert client.get("/auth/signup/details").json() == {"name": None, "email_verified": True}
    assert client.get("/auth/me").status_code == 401
    assert _count(UserModel) == 0
    assert finish_signup(client) == "/orders"
    me = client.get("/auth/me").json()
    assert (me["email"], me["name"], me["company"]) == (EMAIL, "Riley Rep", "Acme")
    assert me["email_verified"] is True


@pytest.mark.parametrize("blank", [{"name": " "}, {"company": "  "}, {"name": "", "company": ""}])
def test_name_and_company_are_both_needed(client, blank):
    _start(client)
    assert _post(client, **blank).status_code == 400
    assert _count(UserModel) == 0
    # It can still be finished.
    assert _post(client).status_code == 200


def test_works_once(client, make_client):
    token = _start(client)
    done = _post(client)
    assert done.status_code == 200
    # The browser is told to drop the cookie.
    assert f'{pending_signup.cookie_name()}=""' in done.headers["set-cookie"]
    again = make_client()
    again.cookies.set(pending_signup.cookie_name(), token)
    assert _post(again).status_code == 404
    assert again.get("/auth/me").status_code == 401


@pytest.mark.parametrize("cookie", [None, "", "made-up"])
def test_needs_the_browser_that_confirmed_the_email(client, make_client, cookie):
    _start(client)
    other = make_client()
    if cookie is not None:
        other.cookies.set(pending_signup.cookie_name(), cookie)
    assert other.get("/auth/signup/details").status_code == 404
    assert _post(other).status_code == 404
    assert _count(UserModel) == 0


def test_expires_and_is_cleaned_up(client, make_client):
    _start(client)
    with SessionLocal() as db:
        db.execute(
            update(PendingSignupModel).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        db.commit()
    assert client.get("/auth/signup/details").status_code == 404
    assert _post(client).status_code == 404
    _start(make_client(), email="next@acme.com")
    assert _count(PendingSignupModel) == 1


def test_does_not_open_an_account_made_in_the_meantime(client, make_client):
    _start(client)
    signup(make_client(), EMAIL)
    assert _post(client).status_code == 409
    assert client.get("/auth/me").status_code == 401


def test_google_or_microsoft_account_taken_in_the_meantime(client, make_client):
    _start(client, google_sub="g-1")
    other = make_client()
    _start(other, email="other@acme.com", google_sub="g-1")
    assert _post(other).status_code == 200
    assert _post(client).status_code == 409
    assert _count(UserModel) == 1


def test_unproven_email_cannot_take_over_an_unverified_account(client):
    create_unverified_user(EMAIL, name="First")
    _start(client, email_verified=False, google_sub="g-1")
    assert _post(client).status_code == 409
    with SessionLocal() as db:
        user = db.scalar(select(UserModel))
        assert (user.name, user.google_sub) == ("First", None)


def test_token_is_not_stored_in_plain_text(client):
    token = _start(client)
    with SessionLocal() as db:
        assert token not in db.scalar(select(PendingSignupModel)).token_hash


def test_cookie_is_locked_down(client, monkeypatch):
    monkeypatch.setattr("app.main.send_magic_link", lambda **kw: codes.append(kw["code"]) or True)
    monkeypatch.setattr(settings, "session_cookie_secure", True)
    codes: list[str] = []
    request_id = client.post("/auth/magic-link", json={"email": EMAIL}).json()["request_id"]
    resp = client.post(
        "/auth/magic-link/code", json={"request_id": request_id, "code": codes[0]}
    )
    assert resp.json() == {"status": "details_required"}
    cookie = resp.headers["set-cookie"].lower()
    assert cookie.startswith("__host-closeandkeep_signup=")
    for flag in ("httponly", "secure", "samesite=lax", "path=/", "max-age=7200"):
        assert flag in cookie
