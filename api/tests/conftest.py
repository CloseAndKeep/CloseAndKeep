"""Shared pytest fixtures for the CloseAndKeep backend suite.

This module wires up an isolated environment *before* the application package is
imported so tests never touch the real dev database or reach out to Stripe/Resend:

- ``DATABASE_URL`` points at a throwaway SQLite file created per test session.
- Stripe/Resend keys are seeded so the payment code paths run, while the Stripe
  SDK itself is stubbed via the ``stripe_stub`` fixture.
"""

from __future__ import annotations

import base64
import hashlib
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

# --- Environment setup (must run before `app.*` is imported) -----------------

# Ensure `import app.*` resolves regardless of the directory pytest is invoked
# from (the package lives in the `api/` folder, one level above `tests/`).
_API_ROOT = Path(__file__).resolve().parent.parent
if str(_API_ROOT) not in sys.path:
    sys.path.insert(0, str(_API_ROOT))

# Point the app at a disposable SQLite database instead of the dev DB.
_TEST_DB_FD, _TEST_DB_PATH = tempfile.mkstemp(prefix="closeandkeep_test_", suffix=".db")
os.close(_TEST_DB_FD)
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB_PATH}"

# Seed payment/email config so the checkout code paths execute. The Stripe SDK
# is stubbed per-test, so these values are never sent anywhere.
os.environ.setdefault("STRIPE_SECRET_KEY", "sk_test_dummy")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "whsec_test_dummy")
os.environ.setdefault("STRIPE_PRICE_ID", "price_default_test")
# Keep email a no-op (send_new_order_notification short-circuits without a key).
os.environ.setdefault("RESEND_API_KEY", "")
os.environ.setdefault("ADMIN_EMAILS", "admin@example.com")


@pytest.fixture(scope="session", autouse=True)
def _create_schema():
    """Create all tables once for the test session."""
    import app.models  # noqa: F401  (registers models on Base.metadata)
    from app.db import Base, engine

    Base.metadata.create_all(engine)
    yield
    Base.metadata.drop_all(engine)
    engine.dispose()
    try:
        os.unlink(_TEST_DB_PATH)
    except OSError:
        pass


@pytest.fixture(autouse=True)
def _clean_tables():
    """Empty every table before each test for isolation."""
    from app.db import Base, engine
    from app.rate_limit import limiter

    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())
    limiter.reset()
    yield


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


class StripeStub:
    """Records Stripe SDK calls and returns test-controlled responses.

    The application reads Stripe objects via ``obj[key]`` subscripting, so plain
    dicts are sufficient stand-ins for ``StripeObject`` instances here.
    """

    def __init__(self) -> None:
        self.session_create_calls: list[dict] = []
        self.session_expire_calls: list[str] = []
        self.customer_create_calls: list[dict] = []
        self.customer_retrieve_calls: list[str] = []
        self.payment_intent_capture_calls: list[dict] = []
        self.payment_intent_cancel_calls: list[dict] = []
        self.payment_intent_create_calls: list[dict] = []
        self.customer_modify_calls: list[dict] = []
        self.setup_intent_retrieve_calls: list[str] = []
        # Response returned by Customer.retrieve. Defaults to a live, existing
        # customer so a stored id is reused; set to None to simulate a customer
        # that does not exist in the current Stripe mode (raises InvalidRequest).
        self.retrieved_customer: dict | None = {"id": "cus_test_123"}
        # Response returned by checkout.Session.create.
        self.created_session = {
            "id": "cs_test_created",
            "url": "https://checkout.stripe.test/pay/cs_test_created",
        }
        # Mixed CSV imports create a batch session plus one deferred session per
        # no-address row. Unique ids keep sibling lookups from colliding.
        self._payment_session_seq = 0
        self.created_setup_session = {
            "id": "cs_test_setup",
            "url": "https://checkout.stripe.test/setup/cs_test_setup",
            "mode": "setup",
        }
        self.retrieved_setup_intent = {
            "id": "seti_test_123",
            "payment_method": "pm_test_card",
            "status": "succeeded",
        }
        self.created_payment_intent = {
            "id": "pi_test_offsession",
            "status": "succeeded",
            "amount": 100,
            "currency": "usd",
        }
        # Response returned by checkout.Session.retrieve (used by session reuse
        # and payment sync). Defaults to an open, unpaid session.
        self.retrieved_session = {
            "id": "cs_test_created",
            "status": "open",
            "payment_status": "unpaid",
            "url": "https://checkout.stripe.test/pay/cs_test_created",
        }
        self.retrieved_payment_intent = {
            "id": "pi_test_123",
            "status": "requires_capture",
            "amount": 100,
            "currency": "usd",
        }
        # Catalog price lookups used by amount verification on fulfill/capture.
        self.retrieved_price = {
            "id": "price_default_test",
            "unit_amount": 100,
            "currency": "usd",
        }

    # --- fake Stripe SDK surface --------------------------------------------
    def _session_create(self, **params):
        self.session_create_calls.append(params)
        if params.get("mode") == "setup":
            return dict(self.created_setup_session)
        self._payment_session_seq += 1
        session = dict(self.created_session)
        # Uniquify only while the stub still uses the default id. Tests that
        # override created_session keep full control of the returned id/url.
        if self._payment_session_seq > 1 and session.get("id") == "cs_test_created":
            session_id = f"cs_test_created_{self._payment_session_seq}"
            session["id"] = session_id
            session["url"] = f"https://checkout.stripe.test/pay/{session_id}"
        return session

    def _session_retrieve(self, session_id, **_kwargs):
        result = dict(self.retrieved_session)
        result.setdefault("id", session_id)
        return result

    def _session_expire(self, session_id, **_kwargs):
        """Like Stripe, only an open session can be expired."""
        import stripe

        self.session_expire_calls.append(session_id)
        if self.retrieved_session.get("status") != "open":
            raise stripe.error.InvalidRequestError(
                "Only Checkout Sessions with a status in [\"open\"] can be expired.",
                param=None,
            )
        self.retrieved_session = {**self.retrieved_session, "status": "expired", "url": None}
        return dict(self.retrieved_session)

    def _payment_intent_retrieve(self, payment_intent_id, **_kwargs):
        result = dict(self.retrieved_payment_intent)
        result.setdefault("id", payment_intent_id)
        return result

    def _payment_intent_create(self, **params):
        self.payment_intent_create_calls.append(params)
        result = dict(self.created_payment_intent)
        result["amount"] = params.get("amount", result.get("amount"))
        result["currency"] = params.get("currency", result.get("currency"))
        return result

    def _payment_intent_capture(self, payment_intent_id, **params):
        self.payment_intent_capture_calls.append({"id": payment_intent_id, **params})
        result = dict(self.retrieved_payment_intent)
        result["id"] = payment_intent_id
        result["status"] = "succeeded"
        self.retrieved_payment_intent = result
        return result

    def _payment_intent_cancel(self, payment_intent_id, **params):
        self.payment_intent_cancel_calls.append({"id": payment_intent_id, **params})
        result = dict(self.retrieved_payment_intent)
        result["id"] = payment_intent_id
        result["status"] = "canceled"
        self.retrieved_payment_intent = result
        return result

    def _price_retrieve(self, price_id, **_kwargs):
        result = dict(self.retrieved_price)
        result["id"] = price_id
        return result

    def _customer_create(self, **params):
        self.customer_create_calls.append(params)
        return {"id": "cus_test_123"}

    def _customer_retrieve(self, customer_id, **_kwargs):
        self.customer_retrieve_calls.append(customer_id)
        if self.retrieved_customer is None:
            import stripe

            raise stripe.error.InvalidRequestError(
                f"No such customer: '{customer_id}'", param="customer"
            )
        result = dict(self.retrieved_customer)
        result.setdefault("id", customer_id)
        return result

    def _customer_modify(self, customer_id, **params):
        self.customer_modify_calls.append({"id": customer_id, **params})
        result = dict(self.retrieved_customer or {"id": customer_id})
        result["id"] = customer_id
        return result

    def _setup_intent_retrieve(self, setup_intent_id, **_kwargs):
        self.setup_intent_retrieve_calls.append(setup_intent_id)
        result = dict(self.retrieved_setup_intent)
        result.setdefault("id", setup_intent_id)
        return result


@pytest.fixture
def stripe_stub(monkeypatch):
    """Patch the Stripe SDK used by the app with an in-memory recorder."""
    import stripe

    stub = StripeStub()
    monkeypatch.setattr(stripe.checkout.Session, "create", staticmethod(stub._session_create))
    monkeypatch.setattr(stripe.checkout.Session, "retrieve", staticmethod(stub._session_retrieve))
    monkeypatch.setattr(stripe.checkout.Session, "expire", staticmethod(stub._session_expire))
    monkeypatch.setattr(stripe.Customer, "create", staticmethod(stub._customer_create))
    monkeypatch.setattr(stripe.Customer, "retrieve", staticmethod(stub._customer_retrieve))
    monkeypatch.setattr(stripe.Customer, "modify", staticmethod(stub._customer_modify))
    monkeypatch.setattr(stripe.Price, "retrieve", staticmethod(stub._price_retrieve))
    monkeypatch.setattr(
        stripe.PaymentIntent, "retrieve", staticmethod(stub._payment_intent_retrieve)
    )
    monkeypatch.setattr(
        stripe.PaymentIntent, "create", staticmethod(stub._payment_intent_create)
    )
    monkeypatch.setattr(
        stripe.PaymentIntent, "capture", staticmethod(stub._payment_intent_capture)
    )
    monkeypatch.setattr(
        stripe.PaymentIntent, "cancel", staticmethod(stub._payment_intent_cancel)
    )
    monkeypatch.setattr(
        stripe.SetupIntent, "retrieve", staticmethod(stub._setup_intent_retrieve)
    )
    return stub


@pytest.fixture
def make_client():
    """Factory for independent, cookie-isolated TestClients on the same app.

    Useful for multi-user scenarios (tenancy, admin vs. regular user) where each
    client needs its own session cookie.
    """
    from fastapi.testclient import TestClient

    from app.main import app

    created = []

    def _make():
        c = TestClient(app)
        c.__enter__()
        created.append(c)
        return c

    yield _make
    for c in created:
        c.__exit__(None, None, None)


def mark_email_verified(email: str) -> None:
    """Mark a user verified in the DB (signup itself does not authenticate)."""
    from datetime import UTC, datetime

    from app.db import SessionLocal
    from app.models import UserModel
    from sqlalchemy import select

    normalized = email.strip().lower()
    with SessionLocal() as db:
        user = db.scalar(select(UserModel).where(UserModel.email == normalized))
        assert user is not None, f"no user for {normalized}"
        user.email_verified_at = datetime.now(UTC)
        user.email_verification_token_hash = None
        user.email_verification_expires_at = None
        db.add(user)
        db.commit()


def signup(
    client,
    email: str,
    password: str = "strong-pass-123",
    *,
    name: str = "Test User",
    company: str = "Acme Corp",
):
    resp = client.post(
        "/auth/signup",
        json={"email": email, "password": password, "name": name, "company": company},
    )
    assert resp.status_code == 200, resp.text
    # Hard gate: signup does not issue a session until the email is verified.
    mark_email_verified(email)
    login = client.post(
        "/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    return client


def signup_payload(
    email: str,
    password: str = "strong-pass-123",
    *,
    name: str = "Test User",
    company: str = "Acme Corp",
) -> dict:
    return {"email": email, "password": password, "name": name, "company": company}


def create_prospect(client, *, name="Dana Buyer", email="dana@example.com", deal_status="open"):
    resp = client.post(
        "/prospects",
        json={
            "name": name,
            "email": email,
            "deal_status": deal_status,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def create_order(client, prospect_id: int, gift_id: str = "cookies-4"):
    resp = client.post("/gift-orders", json=make_order_payload(prospect_id, gift_id))
    assert resp.status_code == 201, resp.text
    return resp.json()


def mcp_auth_headers(client) -> dict[str, str]:
    """Connect an app as the logged-in user of ``client``; return its /mcp headers.

    Goes through the real OAuth endpoints: register, consent, token.
    """
    redirect_uri = "http://localhost:8787/callback"
    verifier = "a" * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())

    registered = client.post("/oauth/register", json={"redirect_uris": [redirect_uri]})
    assert registered.status_code == 200, registered.text
    client_id = registered.json()["client_id"]

    consent = client.post(
        "/oauth/mcp/consent",
        json={
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": "orders:read orders:write",
            "code_challenge": challenge.rstrip(b"=").decode(),
            "code_challenge_method": "S256",
        },
    )
    assert consent.status_code == 200, consent.text
    query = parse_qs(urlparse(consent.json()["redirect_url"]).query)

    token = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": query["code"][0],
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "code_verifier": verifier,
        },
    )
    assert token.status_code == 200, token.text
    return {"Authorization": f"Bearer {token.json()['access_token']}"}


def mark_order_paid_db(order_id: int) -> None:
    """Flip an order to paid/queued directly in the DB (fulfillment setup)."""
    from app.db import SessionLocal
    from app.models import GiftOrderModel

    with SessionLocal() as db:
        order = db.get(GiftOrderModel, order_id)
        order.payment_status = "paid"
        order.status = "queued"
        db.add(order)
        db.commit()


@pytest.fixture
def admin_client(make_client):
    """A TestClient authenticated as an admin (email is in ADMIN_EMAILS)."""
    c = make_client()
    signup(c, "admin@example.com", "admin-strong-pass-1")
    return c


@pytest.fixture
def auth_client(client):
    """A TestClient authenticated as a freshly signed-up regular user."""
    signup(
        client,
        "seller@example.com",
        "hunter2-correct-horse",
        name="Test Seller",
        company="CloseAndKeep Test",
    )
    return client


@pytest.fixture
def mcp_headers(auth_client) -> dict[str, str]:
    """/mcp headers for an app connected by the auth_client user."""
    return mcp_auth_headers(auth_client)


@pytest.fixture
def prospect_id(auth_client):
    """Create a prospect owned by the authenticated user and return its id."""
    resp = auth_client.post(
        "/prospects",
        json={
            "name": "Dana Buyer",
            "email": "dana@example.com",
            "deal_status": "open",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def make_order_payload(prospect_id: int, gift_id: str = "cookies-4") -> dict:
    return {
        "prospect_id": prospect_id,
        "gift_id": gift_id,
        "recipient_name": "Dana Buyer",
        "shipping_address": "123 Main St\nSpringfield, IL 62704",
        "note": "Thanks for the great meeting!",
    }
