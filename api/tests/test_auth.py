"""Authentication tests — Test.MD §1 (sessions, profile photo).

Logging in is covered by test_magic_link.py and test_google_sign_in.py.
"""

from __future__ import annotations

import pytest

from conftest import create_unverified_user, signup


# --- Sessions ----------------------------------------------------------------


def test_logout_invalidates_session(client):
    signup(client, "bye@example.com")
    assert client.get("/auth/me").status_code == 200

    assert client.post("/auth/logout").status_code == 200
    assert client.get("/auth/me").status_code == 401


def test_login_rotates_session_cookie(client, make_client):
    from app.config import settings

    signup(client, "rotate@example.com")
    first = client.cookies.get(settings.session_cookie_name)
    signup(client, "rotate@example.com")
    second = client.cookies.get(settings.session_cookie_name)
    assert first and second and first != second
    # The replaced session no longer works.
    old = make_client()
    old.cookies.set(settings.session_cookie_name, first)
    assert old.get("/auth/me").status_code == 401


def test_signup_promotes_admin_email(client):
    signup(client, "admin@example.com")
    me = client.get("/auth/me").json()
    assert me["role"] == "admin"


def test_signup_does_not_promote_closeandkeep_domain_without_allowlist(client):
    signup(client, "ops@closeandkeep.com")
    me = client.get("/auth/me").json()
    assert me["role"] == "user"
    assert me["email"] == "ops@closeandkeep.com"


@pytest.mark.parametrize("path", ["/auth/signup", "/auth/login", "/auth/me/password"])
def test_password_routes_are_gone(auth_client, path):
    resp = auth_client.post(path, json={"email": "rep@example.com", "password": "strong-pass-123"})
    assert resp.status_code == 404


def test_me_requires_authentication(client):
    assert client.get("/auth/me").status_code == 401


def test_me_includes_has_avatar_false_by_default(auth_client):
    me = auth_client.get("/auth/me").json()
    assert me["has_avatar"] is False
    assert me["name"] == "Test Seller"
    assert me["email"]


# Minimal 1x1 PNG
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00"
    b"\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)


def test_avatar_upload_get_and_delete(auth_client):
    upload = auth_client.post(
        "/auth/me/avatar",
        files={"file": ("photo.png", _TINY_PNG, "image/png")},
    )
    assert upload.status_code == 200, upload.text
    assert upload.json()["has_avatar"] is True

    me = auth_client.get("/auth/me").json()
    assert me["has_avatar"] is True

    avatar = auth_client.get("/auth/me/avatar")
    assert avatar.status_code == 200
    assert avatar.headers["content-type"].startswith("image/png")
    assert avatar.content == _TINY_PNG

    removed = auth_client.delete("/auth/me/avatar")
    assert removed.status_code == 200
    assert removed.json()["has_avatar"] is False
    assert auth_client.get("/auth/me/avatar").status_code == 404


def test_avatar_rejects_non_image(auth_client):
    resp = auth_client.post(
        "/auth/me/avatar",
        files={"file": ("notes.txt", b"not-an-image", "text/plain")},
    )
    assert resp.status_code == 400
    assert "jpeg" in resp.json()["detail"].lower() or "png" in resp.json()["detail"].lower()


def test_avatar_rejects_oversized(auth_client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "avatar_max_bytes", 16)
    resp = auth_client.post(
        "/auth/me/avatar",
        files={"file": ("photo.png", _TINY_PNG, "image/png")},
    )
    assert resp.status_code == 400
    assert "mb" in resp.json()["detail"].lower() or "smaller" in resp.json()["detail"].lower()


# --- Unverified accounts and limits ------------------------------------------


def test_unverified_account_cannot_use_a_session(client):
    """Accounts from the password days whose email was never confirmed."""
    from app.session_store import create_session
    from app.config import settings

    session = create_session(create_unverified_user("old@example.com"))
    client.cookies.set(settings.session_cookie_name, session.session_id)
    assert client.get("/auth/me").status_code == 401


@pytest.mark.parametrize("path", ["/auth/verify-email", "/auth/resend-verification"])
def test_verification_routes_are_gone(client, path):
    assert client.post(path, json={"email": "a@b.com", "token": "x"}).status_code == 404


def test_auth_endpoints_are_rate_limited(client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "rate_limit_auth_ip", 3)
    body = {"token": "made-up", "email": "rep@example.com"}
    for _ in range(3):
        assert client.post("/auth/magic-link/confirm", json=body).status_code == 400
    assert client.post("/auth/magic-link/confirm", json=body).status_code == 429
