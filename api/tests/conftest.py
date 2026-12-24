"""Shared pytest fixtures for the CloseAndKeep backend suite.

This module wires up an isolated environment *before* the application package is
imported so tests never touch the real dev database or reach out to Stripe/Resend:

- ``DATABASE_URL`` points at a throwaway SQLite file created per test session.
- Stripe/Resend keys are seeded so the payment code paths run, while the Stripe
  SDK itself is stubbed via the ``stripe_stub`` fixture.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from types import SimpleNamespace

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
        # Response returned by Customer.retrieve. Defaults to a live, existing
        # customer so a stored id is reused; set to None to simulate a customer
        # that does not exist in the current Stripe mode (raises InvalidRequest).
        self.retrieved_customer: dict | None = {"id": "cus_test_123"}
        # Response returned by checkout.Session.create.
        self.created_session = {
            "id": "cs_test_created",
            "url": "https://checkout.stripe.test/pay/cs_test_created",
        }
        # A replacement checkout (e.g. after one batch order is canceled) gets
        # its own id so sibling lookups don't collide with the old session.
        self._payment_session_seq = 0
        # Response returned by checkout.Session.retrieve (used by session reuse
        # and payment sync). Defaults to an open, unpaid session.
        self.retrieved_session = {
            "id": "cs_test_created",
            "status": "open",
            "payment_status": "unpaid",
            "url": "https://checkout.stripe.test/pay/cs_test_created",
        }
        # Catalog price lookups used by amount verification on fulfill.
        self.retrieved_price = {
            "id": "price_default_test",
            "unit_amount": 100,
            "currency": "usd",
        }
        self.session_retrieve_calls: list[tuple[str, dict]] = []
        # Off-session charges of the card on file.
        self.payment_intent_create_calls: list[dict] = []
        # Raised by the next PaymentIntent.create calls (see decline_saved_card).
        self.payment_intent_error: Exception | None = None
        # PaymentIntent.list (reconciling a lost charge) returns these.
        self.payment_intent_list_calls: list[dict] = []
        self.listed_payment_intents: list[dict] = []
        self.payment_method_retrieve_calls: list[tuple[str, str]] = []
        self.payment_method_detach_calls: list[str] = []
        self.retrieved_payment_method = {
            "id": "pm_test_saved",
            "type": "card",
            "card": {"brand": "visa", "last4": "4242"},
        }

    # --- test helpers -------------------------------------------------------
    def complete_session(
        self,
        mode: str | None = None,
        *,
        amount_subtotal: int | None = None,
        amount_total: int | None = None,
        payment_method: str = "pm_test_new",
        customer: str = "cus_test_123",
    ) -> None:
        """Complete the last created session: Session.retrieve returns it finished.

        Metadata and line items come from that Session.create call, expanded like
        fulfillment asks. The subtotal defaults to the catalog price of each line
        item; the total defaults to the subtotal (no discount).
        """
        created = self.session_create_calls[-1] if self.session_create_calls else {}
        mode = mode or created.get("mode", "payment")
        line_items = [
            {"price": {"id": item["price"]}, "quantity": item["quantity"]}
            for item in created.get("line_items", [])
        ]
        if amount_subtotal is None:
            amount_subtotal = self.retrieved_price["unit_amount"] * len(line_items)
        intent = {"payment_method": {"id": payment_method, "customer": customer}}
        is_payment = mode == "payment"
        self.retrieved_session = {
            "status": "complete",
            "mode": mode,
            "customer": customer,
            "metadata": dict(created.get("metadata", {})),
            "payment_status": "paid" if is_payment else "no_payment_required",
            "line_items": {"data": line_items, "has_more": False},
            "amount_subtotal": amount_subtotal if is_payment else None,
            "amount_total": (amount_subtotal if amount_total is None else amount_total)
            if is_payment
            else None,
            "currency": "usd",
            "payment_intent": {"id": "pi_test_checkout", **intent} if is_payment else None,
            "setup_intent": {"id": "seti_test_checkout", **intent} if not is_payment else None,
        }

    def decline_saved_card(self, code: str = "card_declined") -> None:
        """Make PaymentIntent.create fail like a 402 card decline, PaymentIntent included."""
        import stripe

        self.payment_intent_error = stripe.error.CardError(
            "Your card was declined.",
            None,
            code,
            http_status=402,
            json_body={
                "error": {
                    "code": code,
                    "payment_intent": {
                        "id": "pi_test_declined",
                        "status": "requires_payment_method",
                    },
                }
            },
        )

    def lose_charge_response(self) -> None:
        """Make PaymentIntent.create fail with a connection error: the outcome is unknown."""
        import stripe

        self.payment_intent_error = stripe.error.APIConnectionError("Network error")

    # --- fake Stripe SDK surface --------------------------------------------
    def _session_create(self, **params):
        self.session_create_calls.append(params)
        self._payment_session_seq += 1
        session = dict(self.created_session)
        # Uniquify only while the stub still uses the default id. Tests that
        # override created_session keep full control of the returned id/url.
        if self._payment_session_seq > 1 and session.get("id") == "cs_test_created":
            session_id = f"cs_test_created_{self._payment_session_seq}"
            session["id"] = session_id
            session["url"] = f"https://checkout.stripe.test/pay/{session_id}"
        return session

    def _session_retrieve(self, session_id, **kwargs):
        self.session_retrieve_calls.append((session_id, kwargs))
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

    def _price_retrieve(self, price_id, **_kwargs):
        result = dict(self.retrieved_price)
        result["id"] = price_id
        return result

    def _payment_intent_create(self, **params):
        self.payment_intent_create_calls.append(params)
        if self.payment_intent_error is not None:
            raise self.payment_intent_error
        return {"id": f"pi_test_{len(self.payment_intent_create_calls)}", "status": "succeeded"}

    def _payment_intent_list(self, **params):
        self.payment_intent_list_calls.append(params)
        intents = list(self.listed_payment_intents)
        return SimpleNamespace(auto_paging_iter=lambda: iter(intents))

    def _customer_payment_method_retrieve(self, customer_id, payment_method_id, **_kwargs):
        self.payment_method_retrieve_calls.append((customer_id, payment_method_id))
        return {**self.retrieved_payment_method, "id": payment_method_id}

    def _payment_method_detach(self, payment_method_id, **_kwargs):
        self.payment_method_detach_calls.append(payment_method_id)
        return {"id": payment_method_id, "customer": None}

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
    monkeypatch.setattr(stripe.Price, "retrieve", staticmethod(stub._price_retrieve))
    monkeypatch.setattr(stripe.PaymentIntent, "create", staticmethod(stub._payment_intent_create))
    monkeypatch.setattr(stripe.PaymentIntent, "list", staticmethod(stub._payment_intent_list))
    monkeypatch.setattr(
        stripe.Customer,
        "retrieve_payment_method",
        staticmethod(stub._customer_payment_method_retrieve),
    )
    monkeypatch.setattr(stripe.PaymentMethod, "detach", staticmethod(stub._payment_method_detach))
    return stub


@pytest.fixture
def mail(monkeypatch) -> dict[str, list[dict]]:
    """Emails sent from payment code, by kind."""
    import app.stripe_payments as sp

    sent: dict[str, list[dict]] = {
        "address": [],
        "receipt": [],
        "payment_needed": [],
        "add_card_again": [],
    }
    monkeypatch.setattr(sp, "send_recipient_address_request", lambda **kw: sent["address"].append(kw))
    monkeypatch.setattr(sp, "send_orderer_receipt", lambda **kw: sent["receipt"].append(kw))
    monkeypatch.setattr(sp, "send_seller_payment_needed", lambda **kw: sent["payment_needed"].append(kw))
    monkeypatch.setattr(sp, "send_seller_add_card_again", lambda **kw: sent["add_card_again"].append(kw))
    return sent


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


def save_card_db(email: str, payment_method: str = "pm_test_saved") -> None:
    """Give a user a card on file directly in the DB, as a completed Checkout would."""
    from app.db import SessionLocal
    from app.models import UserModel
    from sqlalchemy import select

    with SessionLocal() as db:
        user = db.scalar(select(UserModel).where(UserModel.email == email.strip().lower()))
        user.stripe_customer_id = "cus_test_123"
        user.stripe_default_payment_method_id = payment_method
        db.commit()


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
