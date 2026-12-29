"""POST /auth/dev-login: the Local login button's route, which only works locally."""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app import main as main_module
from app.db import SessionLocal
from app.dev_seed import DEV_EMAIL
from app.main import app
from app.models import UserModel

LOOPBACK = ("127.0.0.1", 50000)


def _seed_dev_user() -> None:
    with SessionLocal() as db:
        db.add(
            UserModel(
                email=DEV_EMAIL,
                name="Local Dev",
                role="user",
                email_verified_at=datetime.now(UTC),
            )
        )
        db.commit()


@pytest.fixture
def local_client():
    with TestClient(app, client=LOOPBACK) as test_client:
        yield test_client


def test_signs_in_the_dev_user_from_this_machine(local_client):
    _seed_dev_user()

    res = local_client.post("/auth/dev-login")

    assert res.status_code == 200
    me = local_client.get("/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == DEV_EMAIL


def test_asks_for_setup_when_the_dev_user_is_missing(local_client):
    res = local_client.post("/auth/dev-login")

    assert res.status_code == 404
    assert "scripts/setup.sh" in res.json()["detail"]


def test_not_found_for_requests_from_other_machines(client):
    _seed_dev_user()

    res = client.post("/auth/dev-login")

    assert res.status_code == 404
    assert client.get("/auth/me").status_code == 401


def test_not_found_outside_development(local_client, monkeypatch):
    _seed_dev_user()
    monkeypatch.setattr(main_module.settings, "app_env", "production")

    res = local_client.post("/auth/dev-login")

    assert res.status_code == 404
    assert local_client.get("/auth/me").status_code == 401


def test_not_found_without_a_local_sqlite_database(local_client, monkeypatch):
    _seed_dev_user()
    monkeypatch.setattr(main_module, "database_url", "postgresql+psycopg://db.example.com/app")

    res = local_client.post("/auth/dev-login")

    assert res.status_code == 404
    assert local_client.get("/auth/me").status_code == 401
