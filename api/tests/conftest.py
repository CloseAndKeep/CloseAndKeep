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

# Seed payment/email config so the payment code paths execute. The Stripe SDK
# is stubbed per-test, so these values are never sent anywhere.
os.environ.setdefault("STRIPE_SECRET_KEY", "sk_test_dummy")
os.environ.setdefault("STRIPE_PUBLISHABLE_KEY", "pk_test_dummy")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "whsec_test_dummy")
os.environ.setdefault("STRIPE_PRICE_ID", "price_default_test")
# Keep email a no-op (sending does nothing without a key).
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
        self.customer_create_calls: list[dict] = []
        self.customer_retrieve_calls: list[str] = []
        # Response returned by Customer.retrieve. Defaults to a live, existing
        # customer so a stored id is reused; set to None to simulate a customer
        # that does not exist in the current Stripe mode (raises InvalidRequest).
        self.retrieved_customer: dict | None = {"id": "cus_test_123"}
        # Catalog price lookups shown in the app and locked on an order.
        self.retrieved_price = {
            "id": "price_default_test",
            "unit_amount": 100,
            "currency": "usd",
        }

        # Card forms and the cards entered in them, by Stripe id.
        self.setup_intents: dict[str, dict] = {}
        self.payment_methods: dict[str, dict] = {}
        self.detach_error: Exception | None = None

        # Promo codes that are active in Stripe, by code.
        self.promo_codes: dict[str, dict] = {}

        # Every charge we asked for, by Stripe id.
        self.payments: dict[str, dict] = {}
        # What happens to the next charges: "succeeded", "declined", "approval", or an
        # exception. "lost" charges the card but loses the answer.
        self.next_charge: str | Exception = "succeeded"

    def finish_card_form(
        self, client_secret: str, *, brand="visa", last4="4242", wallet: str | None = None
    ) -> str:
        """What the seller's browser does: enter a card and submit it to Stripe."""
        setup_intent_id = client_secret.removesuffix("_secret")
        method_id = f"pm_{len(self.payment_methods) + 1}"
        self.payment_methods[method_id] = {
            "id": method_id,
            "customer": "cus_test_123",
            "card": {
                "brand": brand,
                "last4": last4,
                "wallet": {"type": wallet} if wallet else None,
            },
        }
        self.setup_intents[setup_intent_id].update(status="succeeded", payment_method=method_id)
        return setup_intent_id

    def add_promo_code(self, code: str, *, rules=None, **coupon) -> None:
        self.promo_codes[code] = {
            "code": code,
            "restrictions": {},
            "promotion": {"type": "coupon", "coupon": {"valid": True, "currency": "usd", **coupon}},
            **(rules or {}),
        }

    # --- fake Stripe SDK surface --------------------------------------------
    def _setup_create(self, **params):
        setup_intent_id = f"seti_{len(self.setup_intents) + 1}"
        self.setup_intents[setup_intent_id] = {
            **params,
            "id": setup_intent_id,
            "client_secret": f"{setup_intent_id}_secret",
            "status": "requires_payment_method",
            "payment_method": None,
        }
        return self.setup_intents[setup_intent_id]

    def _setup_retrieve(self, setup_intent_id, expand=(), **_kwargs):
        intent = dict(self.setup_intents[setup_intent_id])
        if "payment_method" in expand and intent["payment_method"]:
            intent["payment_method"] = self.payment_methods[intent["payment_method"]]
        return intent

    def _setup_cancel(self, setup_intent_id, **_kwargs):
        self.setup_intents[setup_intent_id]["status"] = "canceled"
        return self.setup_intents[setup_intent_id]

    @property
    def charged(self) -> list[int]:
        """The amounts that were actually charged."""
        return [p["amount"] for p in self.payments.values() if p["status"] == "succeeded"]

    def _payment_create(self, **params):
        import stripe

        for payment in self.payments.values():
            if payment["idempotency_key"] == params["idempotency_key"]:
                return payment
        if isinstance(self.next_charge, Exception):
            raise self.next_charge
        payment_id = f"pi_{len(self.payments) + 1}"
        payment = {
            **params,
            "id": payment_id,
            "client_secret": f"{payment_id}_secret",
            "status": "succeeded",
            "last_payment_error": None,
        }
        self.payments[payment_id] = payment
        if self.next_charge == "lost":
            raise stripe.error.APIConnectionError("Connection reset.")
        if self.next_charge in {"declined", "approval"}:
            code = "card_declined" if self.next_charge == "declined" else "authentication_required"
            payment.update(status="requires_payment_method", last_payment_error={"code": code})
            raise stripe.error.CardError(
                "Your card was declined.",
                param=None,
                code=code,
                json_body={"error": {"code": code, "payment_intent": payment}},
            )
        return payment

    def _payment_retrieve(self, payment_id, **_kwargs):
        return self.payments[payment_id]

    def _payment_cancel(self, payment_id, **_kwargs):
        import stripe

        if self.payments[payment_id]["status"] == "succeeded":
            raise stripe.error.InvalidRequestError("It already succeeded.", param=None)
        self.payments[payment_id]["status"] = "canceled"
        return self.payments[payment_id]

    def _payment_list(self, customer, **_kwargs):
        from types import SimpleNamespace

        found = [p for p in self.payments.values() if p["customer"] == customer]
        return SimpleNamespace(auto_paging_iter=lambda: iter(found))

    def _method_retrieve(self, method_id, **_kwargs):
        import stripe

        if method_id not in self.payment_methods:
            raise stripe.error.InvalidRequestError("No such PaymentMethod.", param=None)
        return self.payment_methods[method_id]

    def _method_detach(self, method_id, **_kwargs):
        import stripe

        if self.detach_error:
            raise self.detach_error
        if method_id not in self.payment_methods:
            raise stripe.error.InvalidRequestError("Not attached to a customer.", param=None)
        return self.payment_methods.pop(method_id)

    def _promo_list(self, code, **_kwargs):
        # Stripe ignores upper and lower case.
        return {"data": [p for name, p in self.promo_codes.items() if name.lower() == code.lower()]}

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


@pytest.fixture
def stripe_stub(monkeypatch):
    """Patch the Stripe SDK used by the app with an in-memory recorder."""
    import stripe

    from app.stripe_payments import _PRICE_CACHE

    _PRICE_CACHE.clear()
    stub = StripeStub()
    monkeypatch.setattr(stripe.Customer, "create", staticmethod(stub._customer_create))
    monkeypatch.setattr(stripe.Customer, "retrieve", staticmethod(stub._customer_retrieve))
    monkeypatch.setattr(stripe.Price, "retrieve", staticmethod(stub._price_retrieve))
    monkeypatch.setattr(stripe.PromotionCode, "list", staticmethod(stub._promo_list))
    monkeypatch.setattr(stripe.SetupIntent, "create", staticmethod(stub._setup_create))
    monkeypatch.setattr(stripe.SetupIntent, "retrieve", staticmethod(stub._setup_retrieve))
    monkeypatch.setattr(stripe.SetupIntent, "cancel", staticmethod(stub._setup_cancel))
    monkeypatch.setattr(stripe.PaymentMethod, "detach", staticmethod(stub._method_detach))
    monkeypatch.setattr(stripe.PaymentMethod, "retrieve", staticmethod(stub._method_retrieve))
    monkeypatch.setattr(stripe.PaymentIntent, "create", staticmethod(stub._payment_create))
    monkeypatch.setattr(stripe.PaymentIntent, "retrieve", staticmethod(stub._payment_retrieve))
    monkeypatch.setattr(stripe.PaymentIntent, "cancel", staticmethod(stub._payment_cancel))
    monkeypatch.setattr(stripe.PaymentIntent, "list", staticmethod(stub._payment_list))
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


def save_card(client, stripe_stub, **card) -> str:
    """Save a card in Profile. Returns its label."""
    form = client.post("/auth/me/card/setup")
    assert form.status_code == 200, form.text
    setup_intent_id = stripe_stub.finish_card_form(form.json()["client_secret"], **card)
    saved = client.put("/auth/me/card", json={"setup_intent_id": setup_intent_id})
    assert saved.status_code == 200, saved.text
    return saved.json()["label"]


def what_was_shown(client, review_path: str, **choices) -> dict:
    """The total and wording the review page shows for the saved card, or for a new one."""
    review = client.get(review_path).json()
    which = "new" if choices.get("setup_intent_id") else "saved"
    return {
        "total_cents": review["total_cents"],
        "agreement": review[f"{which}_card_agreement"] or "",
    }


def place_order(client, stripe_stub, review_url: str, *, expect: int = 200, **choices) -> dict:
    """Press Place order on the review page, with the saved card unless told otherwise."""
    review_path = f"/reviews/{review_url.rsplit('/', 1)[1]}"
    if "setup_intent_id" not in choices and not client.get("/auth/me/card").json()["label"]:
        save_card(client, stripe_stub)
    placed = client.post(
        f"{review_path}/place", json={**what_was_shown(client, review_path, **choices), **choices}
    )
    assert placed.status_code == expect, placed.text
    return placed.json()


def order_with_unknown_address(client, stripe_stub, prospect_id: int, **details) -> dict:
    """A placed gift whose recipient we asked for the address."""
    payload = {
        "prospect_id": prospect_id,
        "gift_id": "cookies-4",
        "recipient_name": "Dana Buyer",
        "note": "Thanks for the great meeting!",
        "request_recipient_address": True,
        "recipient_email": "dana@example.com",
        **details,
    }
    created = client.post("/gift-orders", json=payload)
    assert created.status_code == 201, created.text
    place_order(client, stripe_stub, created.json()["review_url"])
    return client.get(f"/gift-orders/{created.json()['id']}").json()


def send_stripe_event(
    client, monkeypatch, event_type: str, payload: dict, expect: int = 200
) -> None:
    import stripe

    event = {"type": event_type, "data": {"object": payload}}
    monkeypatch.setattr(
        stripe.Webhook, "construct_event", staticmethod(lambda *_args: event)
    )
    resp = client.post(
        "/billing/webhook", content=b"{}", headers={"Stripe-Signature": "t=1,v1=sig"}
    )
    assert resp.status_code == expect, resp.text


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
def outbox(monkeypatch) -> list[dict]:
    """Emails the app sends, newest last. Clear it to look at one step only."""
    import resend
    from app.config import settings

    sent: list[dict] = []
    monkeypatch.setattr(settings, "resend_api_key", "re_test_dummy")
    monkeypatch.setattr(settings, "resend_from", "ops@example.com")
    monkeypatch.setattr(settings, "order_notification_to", ["team@example.com"])
    monkeypatch.setattr(
        resend.Emails, "send", staticmethod(lambda payload: sent.append(payload) or {"id": "e"})
    )
    return sent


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
