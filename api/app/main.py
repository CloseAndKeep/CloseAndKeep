from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import compare_digest, randbelow, token_urlsafe
from urllib.parse import urlencode
import logging
import re

logger = logging.getLogger(__name__)

import bcrypt
from fastapi import Depends, FastAPI, File, HTTPException, Query, Response, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, RedirectResponse
from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator
import stripe
from sqlalchemy import func, inspect, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .api_keys import (
    authenticate_api_key,
    create_api_key,
    list_api_keys,
    revoke_api_key,
)
from .accounts import claim_unverified_account
from .auth_email import (
    send_email_verification,
    send_google_sign_in_notice,
    send_magic_link,
)
from .config import is_known_gift, settings
from .analytics import record_address_open, record_address_outcome, summarize_analytics
from .dashboard import list_needs_attention, summarize_dashboard
from .csv_import import (
    example_csv,
    looks_like_excel_workbook,
    non_csv_upload_message,
    parse_gift_orders_csv,
    template_csv,
    workbook_upload_message,
)
from .gift_notes import GIFT_NOTE_MAX_LENGTH
from .db import SessionLocal
from . import google_auth, magic_link
from .integrations import hubspot as hs
from .integrations import salesforce as sf
from .integrations.reminders import (
    MAX_STAGE_RECIPES,
    PROVIDER_HUBSPOT,
    PROVIDER_SALESFORCE,
    effective_stage_recipes,
    event_is_retryable,
    list_crm_reminder_events,
    parse_stored_recipes,
    process_stage_completed_reminder,
    retry_failed_auto_order,
)
from .models import (
    ApiKeyModel,
    CrmReminderEventModel,
    GiftOrderModel,
    IntegrationConnectionModel,
    NoteTemplateModel,
    ProspectModel,
    UserModel,
)
from .fulfillment import notify_seller_status_change
from .hold_resend import list_expired_address_holds, resend_address_request
from .jobs.address_request_followups import send_due_address_request_followups
from .jobs.monthly_billing import run_monthly_billing_job
from .jobs.notify_dead_letters import retry_notify_dead_letters
from .notify_dead_letter import list_ops_notify_dead_letters
from .order_email import send_orderer_gift_declined
from .rate_limit import client_ip, limiter
from .session_store import (
    create_session,
    delete_session,
    get_session,
    purge_expired_sessions,
    purge_orphaned_guests,
    refresh_session_if_needed,
    rotate_session,
)
from .shipping_address import (
    INCOMPLETE_STRUCTURED_ADDRESS_MESSAGE,
    MISSING_ADDRESS_MESSAGE,
    apply_shipping_address,
    empty_shipping_address_values,
    parts_from_shipping_payload,
    shipping_address_values,
)
from .stripe_payments import (
    AUTO_ORDER_GIFT_IDS,
    BILLING_MODE_MONTHLY,
    BILLING_MODE_PER_ORDER,
    _gift_label,
    assert_spending_limit_allows,
    cancel_payment_authorization,
    capture_authorized_order,
    charge_owed_balance,
    close_checkout_before_cancel,
    create_checkout_session_for_order,
    create_checkout_session_for_orders,
    create_setup_checkout_session,
    ensure_stripe_webhook_configured,
    expire_address_request_hold,
    expire_authorization_for_payment_intent,
    fulfill_order_from_checkout_session,
    notify_seller_address_hold_expired,
    list_gift_prices,
    monthly_balance_for_user,
    prepare_monthly_owed_order,
    queue_owed_order_for_fulfillment,
    sync_order_payment_from_stripe,
    user_has_saved_payment_method,
    user_uses_monthly_billing,
)
from .web_urls import DEFAULT_NEXT_PATH, web_origin


# bcrypt only uses the first 72 bytes of a password and modern versions raise
# ValueError instead of silently truncating, so we truncate here before hashing
# and verifying. Existing `$2b$` hashes produced by passlib remain compatible.
_BCRYPT_MAX_PASSWORD_BYTES = 72


def _password_bytes(password: str) -> bytes:
    return password.encode("utf-8")[:_BCRYPT_MAX_PASSWORD_BYTES]


def hash_password(password: str) -> str:
    return bcrypt.hashpw(_password_bytes(password), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str | None) -> bool:
    if not password_hash:
        # Google-only accounts have no password.
        return False
    try:
        return bcrypt.checkpw(_password_bytes(password), password_hash.encode("utf-8"))
    except ValueError:
        return False


def validate_password_policy(value: str) -> str:
    if len(value) < settings.password_min_length:
        raise ValueError(
            f"Password must be at least {settings.password_min_length} characters."
        )
    if not re.search(r"[A-Za-z]", value) or not re.search(r"\d", value):
        raise ValueError("Password must include at least one letter and one number.")
    return value


@asynccontextmanager
async def lifespan(_: FastAPI):
    purge_expired_sessions()
    purge_orphaned_guests()
    yield


_disable_api_docs = settings.app_env.lower() == "production"
app = FastAPI(
    title=settings.app_name,
    lifespan=lifespan,
    docs_url=None if _disable_api_docs else "/docs",
    redoc_url=None if _disable_api_docs else "/redoc",
    openapi_url=None if _disable_api_docs else "/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from .mcp_oauth import revoke_grant as mcp_revoke_grant  # noqa: E402
from .mcp_routes import (  # noqa: E402
    ConsentCheckRequest,
    ConsentCheckResponse,
    ConsentRequest,
    ConsentResponse,
    McpConnectionRow,
    check_consent_client,
    connections_list,
    mint_consent_redirect,
    router as mcp_router,
)

app.include_router(mcp_router)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class MagicLinkRequest(BaseModel):
    email: EmailStr
    name: str | None = Field(default=None, max_length=255)
    company: str | None = Field(default=None, max_length=255)
    next: str | None = None
    origin: str | None = None


class MagicLinkConfirmRequest(BaseModel):
    token: str = Field(min_length=1, max_length=512)
    email: EmailStr
    name: str | None = Field(default=None, max_length=255)
    company: str | None = Field(default=None, max_length=255)


class GoogleLinkRequest(BaseModel):
    origin: str | None = None


class SignupRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=255)
    company: str = Field(min_length=1, max_length=255)

    @field_validator("password")
    @classmethod
    def _password_policy(cls, value: str) -> str:
        return validate_password_policy(value)

    @field_validator("name", "company")
    @classmethod
    def _required_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1)
    new_password: str = Field(min_length=1)

    @field_validator("new_password")
    @classmethod
    def _password_policy(cls, value: str) -> str:
        return validate_password_policy(value)


class VerifyEmailRequest(BaseModel):
    token: str = Field(min_length=1, max_length=512)
    # Accounts created with a password: enter it to keep it, or remove it.
    password: str | None = None
    remove_password: bool = False


class ResendVerificationRequest(BaseModel):
    email: EmailStr


class ProspectCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    email: EmailStr
    deal_status: str = Field(default="open", pattern="^(open|won|lost)$")


class ProspectResponse(BaseModel):
    id: int
    name: str
    email: str
    deal_status: str


class DashboardSummaryResponse(BaseModel):
    open_deals: int
    won: int
    lost: int
    total_prospects: int
    gifted_won: int
    gifted_lost: int
    ungifted_won: int
    ungifted_lost: int


class DashboardAttentionItem(BaseModel):
    id: int
    recipient_name: str
    status: str
    href: str


class DashboardNeedsAttentionResponse(BaseModel):
    unpaid: list[DashboardAttentionItem]
    no_address: list[DashboardAttentionItem]
    just_shipped: list[DashboardAttentionItem]


class AnalyticsDailyOpen(BaseModel):
    date: str
    opens: int
    gifts: int


class AnalyticsRecentEvent(BaseModel):
    order_id: int
    recipient_name: str | None = None
    event_type: str
    channel: str
    created_at: datetime


class AnalyticsSummaryResponse(BaseModel):
    scope: str
    can_view_all: bool
    days: int | None = None
    gifts_sent: int
    address_requests: int
    address_emails_sent: int
    followups_sent: int
    link_opens: int
    gifts_opened: int
    repeat_opens: int
    opens_via_link: int
    opens_via_redeem: int
    address_links_offered: int
    open_rate: int | None = None
    addresses_submitted: int
    submitted_via_link: int
    submitted_via_redeem: int
    submit_rate_of_opened: int | None = None
    declined: int
    opened_still_waiting: int
    never_opened_waiting: int
    expired_holds: int
    median_hours_to_first_open: float | None = None
    median_hours_open_to_submit: float | None = None
    packs: dict[str, int]
    statuses: dict[str, int]
    daily_opens: list[AnalyticsDailyOpen]
    recent: list[AnalyticsRecentEvent]


def _strip_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


class GiftOrderCreateRequest(BaseModel):
    prospect_id: int
    gift_id: str = Field(min_length=1, max_length=64)
    recipient_name: str = Field(min_length=1, max_length=255)
    shipping_company: str | None = Field(default=None, max_length=255)
    shipping_street: str | None = Field(default=None, max_length=255)
    shipping_street2: str | None = Field(default=None, max_length=255)
    shipping_city: str | None = Field(default=None, max_length=100)
    shipping_state: str | None = Field(default=None, max_length=64)
    shipping_postal_code: str | None = Field(default=None, max_length=20)
    shipping_country: str | None = Field(default=None, max_length=64)
    # Legacy blob. Prefer structured street/city/state/postal fields.
    shipping_address: str | None = Field(default=None, max_length=1000)
    note: str = Field(min_length=1, max_length=GIFT_NOTE_MAX_LENGTH)
    # When true, authorize payment at checkout, then collect shipping via email
    # link and/or redeem code. Guests cannot use this.
    request_recipient_address: bool = False
    recipient_email: EmailStr | None = None

    @field_validator("recipient_name", "note")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        # min_length only guards raw length; reject whitespace-only values so a
        # gift never ships without a recipient or note on the gift.
        if not value.strip():
            raise ValueError("must not be blank")
        return value

    @field_validator(
        "shipping_company",
        "shipping_street",
        "shipping_street2",
        "shipping_city",
        "shipping_state",
        "shipping_postal_code",
        "shipping_country",
        "shipping_address",
    )
    @classmethod
    def _strip_address_fields(cls, value: str | None) -> str | None:
        return _strip_optional_text(value)

    @model_validator(mode="after")
    def _address_or_request(self) -> "GiftOrderCreateRequest":
        if self.request_recipient_address:
            return self
        parts = parts_from_shipping_payload(self)
        if parts and parts.has_location_fields():
            if not parts.is_complete():
                raise ValueError(INCOMPLETE_STRUCTURED_ADDRESS_MESSAGE)
            return self
        if not self.shipping_address:
            raise ValueError(MISSING_ADDRESS_MESSAGE)
        return self


class GiftOrderResponse(BaseModel):
    id: int
    prospect_id: int
    gift_id: str
    recipient_name: str
    shipping_company: str | None = None
    shipping_street: str | None = None
    shipping_street2: str | None = None
    shipping_city: str | None = None
    shipping_state: str | None = None
    shipping_postal_code: str | None = None
    shipping_country: str | None = None
    shipping_address: str | None = None
    recipient_email: str | None = None
    redeem_code: str | None = None
    note: str
    status: str
    payment_status: str
    tracking_number: str | None = None
    requested_at: datetime
    address_requested: bool = False
    address_link_open_count: int = 0
    address_link_first_opened_at: datetime | None = None
    address_link_last_opened_at: datetime | None = None
    address_submitted_at: datetime | None = None
    address_declined_at: datetime | None = None


class GiftOrderCreateResponse(GiftOrderResponse):
    checkout_url: str | None = None


class GiftOrderImportRowError(BaseModel):
    row: int
    message: str


class GiftOrderImportResponse(BaseModel):
    created: list[GiftOrderCreateResponse]
    # Single Checkout URL covering every imported row that already has an address.
    batch_checkout_url: str | None = None
    errors: list[GiftOrderImportRowError] = []


class StripeCheckoutResponse(BaseModel):
    checkout_url: str


class BillingPrefsUpdateRequest(BaseModel):
    billing_mode: str | None = None
    auto_order_enabled: bool | None = None
    auto_order_gift_id: str | None = None
    # Null clears the limit when the field is present in the PATCH body.
    max_spending_cents: int | None = None

    @field_validator("billing_mode")
    @classmethod
    def _valid_billing_mode(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().lower()
        if normalized not in {BILLING_MODE_PER_ORDER, BILLING_MODE_MONTHLY}:
            raise ValueError("billing_mode must be 'per_order' or 'monthly'")
        return normalized

    @field_validator("auto_order_gift_id")
    @classmethod
    def _valid_auto_order_gift(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if normalized not in AUTO_ORDER_GIFT_IDS:
            raise ValueError("auto_order_gift_id must be 'cookies-4' or 'cookies-12'")
        return normalized

    @field_validator("max_spending_cents")
    @classmethod
    def _valid_max_spending(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if value < 100:
            raise ValueError("max_spending_cents must be at least 100 ($1.00)")
        if value > 10_000_000:
            raise ValueError("max_spending_cents must be at most 10000000 ($100,000.00)")
        return value


class AddressRequestPublicResponse(BaseModel):
    recipient_name: str
    gift_id: str
    note: str
    already_submitted: bool = False


class AddressSubmitRequest(BaseModel):
    shipping_company: str | None = Field(default=None, max_length=255)
    shipping_street: str | None = Field(default=None, max_length=255)
    shipping_street2: str | None = Field(default=None, max_length=255)
    shipping_city: str | None = Field(default=None, max_length=100)
    shipping_state: str | None = Field(default=None, max_length=64)
    shipping_postal_code: str | None = Field(default=None, max_length=20)
    shipping_country: str | None = Field(default=None, max_length=64)
    shipping_address: str | None = Field(default=None, max_length=1000)
    recipient_name: str | None = Field(default=None, max_length=255)

    @field_validator(
        "shipping_company",
        "shipping_street",
        "shipping_street2",
        "shipping_city",
        "shipping_state",
        "shipping_postal_code",
        "shipping_country",
        "shipping_address",
        "recipient_name",
    )
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        return _strip_optional_text(value)

    @model_validator(mode="after")
    def _require_address(self) -> "AddressSubmitRequest":
        parts = parts_from_shipping_payload(self)
        if parts and parts.has_location_fields():
            if not parts.is_complete():
                raise ValueError(INCOMPLETE_STRUCTURED_ADDRESS_MESSAGE)
            return self
        if not self.shipping_address:
            raise ValueError("shipping address is required")
        return self


class GiftCatalogItem(BaseModel):
    gift_id: str
    cookie_count: int
    # Live Stripe amount in the smallest currency unit (e.g. cents). None when
    # Stripe is not configured or the price could not be fetched.
    unit_amount: int | None = None
    currency: str | None = None


class ProspectUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    email: EmailStr | None = None
    deal_status: str | None = Field(default=None, pattern="^(open|won|lost)$")


NOTE_TEMPLATE_MAX_PER_USER = 20


class NoteTemplateCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=GIFT_NOTE_MAX_LENGTH)

    @field_validator("name", "body")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class NoteTemplateUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    body: str | None = Field(default=None, min_length=1, max_length=GIFT_NOTE_MAX_LENGTH)

    @field_validator("name", "body")
    @classmethod
    def _reject_blank_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class NoteTemplateResponse(BaseModel):
    id: int
    name: str
    body: str
    created_at: datetime


# Statuses an admin can set while fulfilling a paid order.
ADMIN_ORDER_STATUSES = ("queued", "ordered", "shipped", "delivered", "canceled")


_ADMIN_SHIPPING_FIELDS = frozenset(
    {
        "shipping_company",
        "shipping_street",
        "shipping_street2",
        "shipping_city",
        "shipping_state",
        "shipping_postal_code",
        "shipping_country",
        "shipping_address",
    }
)


class AdminOrderUpdateRequest(BaseModel):
    status: str | None = Field(
        default=None,
        pattern="^(no_address|pending_payment|queued|ordered|shipped|delivered|canceled)$",
    )
    tracking_number: str | None = Field(default=None, max_length=255)
    admin_notes: str | None = Field(default=None, max_length=2000)
    shipping_company: str | None = Field(default=None, max_length=255)
    shipping_street: str | None = Field(default=None, max_length=255)
    shipping_street2: str | None = Field(default=None, max_length=255)
    shipping_city: str | None = Field(default=None, max_length=100)
    shipping_state: str | None = Field(default=None, max_length=64)
    shipping_postal_code: str | None = Field(default=None, max_length=20)
    shipping_country: str | None = Field(default=None, max_length=64)
    shipping_address: str | None = Field(default=None, max_length=1000)

    @field_validator(
        "shipping_company",
        "shipping_street",
        "shipping_street2",
        "shipping_city",
        "shipping_state",
        "shipping_postal_code",
        "shipping_country",
        "shipping_address",
        "tracking_number",
        "admin_notes",
    )
    @classmethod
    def _strip_optional_admin_text(cls, value: str | None) -> str | None:
        return _strip_optional_text(value)

    @model_validator(mode="after")
    def _shipping_complete_when_provided(self) -> "AdminOrderUpdateRequest":
        if not (self.model_fields_set & _ADMIN_SHIPPING_FIELDS):
            return self
        parts = parts_from_shipping_payload(self)
        if parts and parts.has_location_fields():
            if not parts.is_complete():
                raise ValueError(INCOMPLETE_STRUCTURED_ADDRESS_MESSAGE)
            return self
        if self.shipping_address:
            return self
        raise ValueError(MISSING_ADDRESS_MESSAGE)


class AdminGiftOrderResponse(GiftOrderResponse):
    admin_notes: str | None = None
    owner_user_id: int
    owner_email: str
    owner_name: str | None = None
    owner_company: str | None = None
    prospect_name: str
    prospect_email: str


class ApiKeyCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def _reject_blank_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value.strip()


class ApiKeyResponse(BaseModel):
    id: int
    name: str
    key_prefix: str
    created_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None


class ApiKeyCreateResponse(ApiKeyResponse):
    """Includes the raw secret once — it cannot be retrieved again."""

    api_key: str


class StageRecipeItem(BaseModel):
    stage_name: str = Field(min_length=1, max_length=255)
    gift_id: str
    note: str | None = Field(default=None, max_length=GIFT_NOTE_MAX_LENGTH)

    @field_validator("stage_name")
    @classmethod
    def _strip_recipe_stage(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("stage_name must not be blank")
        return stripped

    @field_validator("gift_id")
    @classmethod
    def _valid_recipe_gift(cls, value: str) -> str:
        normalized = (value or "").strip()
        if normalized not in AUTO_ORDER_GIFT_IDS:
            raise ValueError("gift_id must be 'cookies-4' or 'cookies-12'")
        return normalized

    @field_validator("note")
    @classmethod
    def _strip_recipe_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class IntegrationConnectionResponse(BaseModel):
    id: int
    provider: str
    enabled: bool
    trigger_stage_name: str
    stage_recipes: list[StageRecipeItem] = Field(default_factory=list)
    external_org_id: str | None = None
    instance_url: str | None = None
    last_polled_at: datetime | None = None
    token_status: str = "ok"
    token_error_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class IntegrationEventResponse(BaseModel):
    id: int
    connection_id: int
    provider: str
    external_event_key: str
    stage_name: str
    status: str
    prospect_id: int | None = None
    prospect_name: str | None = None
    created_at: datetime
    retryable: bool


class IntegrationUpdateRequest(BaseModel):
    trigger_stage_name: str | None = Field(default=None, min_length=1, max_length=255)
    enabled: bool | None = None
    stage_recipes: list[StageRecipeItem] | None = None

    @field_validator("trigger_stage_name")
    @classmethod
    def _strip_stage(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("trigger_stage_name must not be blank")
        return stripped

    @field_validator("stage_recipes")
    @classmethod
    def _valid_recipes(cls, value: list[StageRecipeItem] | None) -> list[StageRecipeItem] | None:
        if value is None:
            return None
        if not value:
            raise ValueError("stage_recipes must include at least one recipe")
        if len(value) > MAX_STAGE_RECIPES:
            raise ValueError(f"stage_recipes cannot exceed {MAX_STAGE_RECIPES} entries")
        seen: set[str] = set()
        for recipe in value:
            key = recipe.stage_name.casefold()
            if key in seen:
                raise ValueError("stage_recipes stages must be unique")
            seen.add(key)
        return value


class SalesforceConnectResponse(BaseModel):
    authorize_url: str


class HubSpotConnectResponse(BaseModel):
    authorize_url: str


class IntegrationCheckSetupResponse(BaseModel):
    """Advisory CRM metadata report after OAuth connect (does not fail connect)."""

    provider: str
    ok: bool
    missing_fields: list[str]
    unknown_stage: bool
    trigger_stage_name: str
    messages: list[str]


class SalesforceEventRequest(BaseModel):
    """Inbound Demo Completed (or configured stage) event from Salesforce Flow / webhook."""

    opportunity_id: str = Field(min_length=1, max_length=64)
    stage_name: str = Field(default="Demo Completed", min_length=1, max_length=255)
    contact_name: str = Field(min_length=1, max_length=255)
    contact_email: EmailStr
    cookie_note: str | None = Field(default=None, max_length=1000)
    cookie_company: str | None = Field(default=None, max_length=255)
    cookie_street: str | None = Field(default=None, max_length=255)
    cookie_street2: str | None = Field(default=None, max_length=255)
    cookie_city: str | None = Field(default=None, max_length=100)
    cookie_state: str | None = Field(default=None, max_length=64)
    cookie_postal_code: str | None = Field(default=None, max_length=20)
    cookie_country: str | None = Field(default=None, max_length=64)
    cookie_address: str | None = Field(default=None, max_length=1000)
    connection_id: int | None = None
    org_id: str | None = Field(default=None, max_length=64)


class HubSpotEventRequest(BaseModel):
    """Inbound Demo Completed (or configured stage) event from HubSpot workflow / webhook."""

    deal_id: str = Field(min_length=1, max_length=64)
    stage_name: str = Field(default="Demo Completed", min_length=1, max_length=255)
    contact_name: str = Field(min_length=1, max_length=255)
    contact_email: EmailStr
    cookie_note: str | None = Field(default=None, max_length=1000)
    cookie_company: str | None = Field(default=None, max_length=255)
    cookie_street: str | None = Field(default=None, max_length=255)
    cookie_street2: str | None = Field(default=None, max_length=255)
    cookie_city: str | None = Field(default=None, max_length=100)
    cookie_state: str | None = Field(default=None, max_length=64)
    cookie_postal_code: str | None = Field(default=None, max_length=20)
    cookie_country: str | None = Field(default=None, max_length=64)
    cookie_address: str | None = Field(default=None, max_length=1000)
    connection_id: int | None = None
    portal_id: str | None = Field(default=None, max_length=64)


def get_db() -> Session:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _set_session_cookie(response: Response, session_id: str, *, persistent: bool = True) -> None:
    # Guest sessions use a browser session cookie (no max_age) so closing the
    # browser ends access; registered users get a durable TTL cookie.
    cookie_kwargs: dict = {
        "key": settings.session_cookie_name,
        "value": session_id,
        "httponly": True,
        "secure": settings.session_cookie_secure,
        "samesite": "lax",
    }
    if persistent:
        cookie_kwargs["max_age"] = 60 * 60 * settings.session_ttl_hours
    response.set_cookie(**cookie_kwargs)


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def _hash_email_verification_token(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


def _email_verification_expiry() -> datetime:
    hours = max(1, int(settings.email_verification_ttl_hours))
    return datetime.now(UTC) + timedelta(hours=hours)


def _mint_email_verification_token() -> tuple[str, str, datetime]:
    """Return (raw_token, token_hash, expires_at)."""
    raw = token_urlsafe(32)
    return raw, _hash_email_verification_token(raw), _email_verification_expiry()


def _verification_url(raw_token: str) -> str:
    base = settings.web_base_url.rstrip("/")
    return f"{base}/verify-email?token={raw_token}"


def _issue_email_verification(user: UserModel, db: Session) -> bool:
    """Mint a verification token and email it. Returns whether Resend accepted the send."""
    raw, token_hash, expires_at = _mint_email_verification_token()
    user.email_verification_token_hash = token_hash
    user.email_verification_expires_at = expires_at
    db.add(user)
    db.commit()
    sent = send_email_verification(
        to_email=user.email,
        verify_url=_verification_url(raw),
        name=user.name,
    )
    if not sent:
        logger.error(
            "Verification email was not sent for user_id=%s email=%s "
            "(check RESEND_API_KEY, RESEND_FROM, and Resend domain status).",
            user.id,
            user.email,
        )
    return sent


def _user_email_verified(user: UserModel) -> bool:
    return user.role == "guest" or user.email_verified_at is not None


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=settings.session_cookie_name)


def _address_request_expiry() -> datetime:
    return datetime.now(UTC) + timedelta(days=settings.address_request_ttl_days)


def _mint_address_request_token() -> tuple[str, datetime]:
    return token_urlsafe(32), _address_request_expiry()


def _mint_redeem_code(db: Session) -> str:
    """Allocate a short human redeem code like CK-48291."""
    for _ in range(40):
        code = f"CK-{randbelow(100_000):05d}"
        exists = db.scalar(
            select(GiftOrderModel.id).where(GiftOrderModel.redeem_code == code).limit(1)
        )
        if exists is None:
            return code
    raise HTTPException(status_code=500, detail="Unable to allocate a redeem code.")


def _normalize_redeem_code(raw: str) -> str:
    return re.sub(r"\s+", "", (raw or "").strip()).upper()


def _clear_address_request_token(order: GiftOrderModel) -> None:
    order.address_request_token = None
    order.address_request_expires_at = None
    order.redeem_code = None


def _address_request_is_expired(order: GiftOrderModel) -> bool:
    expires = order.address_request_expires_at
    if expires is None:
        # Legacy rows without an expiry still work until a hold expires via webhook.
        return False
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    return expires <= datetime.now(UTC)


def _expire_address_request_order(order: GiftOrderModel, db: Session) -> None:
    canceled = expire_address_request_hold(order, db)
    if canceled:
        notify_seller_address_hold_expired(order, db)


def _get_order_by_address_token(token: str, db: Session) -> GiftOrderModel:
    order = db.scalar(
        select(GiftOrderModel).where(GiftOrderModel.address_request_token == token)
    )
    if not order:
        raise HTTPException(status_code=404, detail="This address link is invalid or has expired.")
    if _address_request_is_expired(order):
        _expire_address_request_order(order, db)
        raise HTTPException(status_code=404, detail="This address link is invalid or has expired.")
    return order


def _get_order_by_redeem_code(code: str, db: Session) -> GiftOrderModel:
    normalized = _normalize_redeem_code(code)
    if not normalized:
        raise HTTPException(status_code=404, detail="This redeem code is invalid or has expired.")
    order = db.scalar(
        select(GiftOrderModel).where(GiftOrderModel.redeem_code == normalized)
    )
    if not order:
        raise HTTPException(status_code=404, detail="This redeem code is invalid or has expired.")
    if _address_request_is_expired(order):
        _expire_address_request_order(order, db)
        raise HTTPException(status_code=404, detail="This redeem code is invalid or has expired.")
    return order


def _public_address_response(order: GiftOrderModel) -> AddressRequestPublicResponse:
    return AddressRequestPublicResponse(
        recipient_name=order.recipient_name,
        gift_id=order.gift_id,
        note=order.note,
        already_submitted=order.status != "no_address" or bool(order.shipping_address),
    )


def _is_admin_email(email: str) -> bool:
    """True only for emails listed in ``ADMIN_EMAILS`` (no domain catch-all)."""
    normalized = email.strip().lower()
    return normalized in settings.admin_emails


def _sync_admin_role(user: UserModel, db: Session) -> UserModel:
    # Guest accounts stay guest — never promote/demote via ADMIN_EMAILS.
    if user.role == "guest":
        return user
    expected_role = "admin" if _is_admin_email(user.email) else "user"
    if user.role != expected_role:
        user.role = expected_role
        db.add(user)
        db.commit()
        db.refresh(user)
    return user


def _discard_empty_guest(user: UserModel | None, db: Session) -> None:
    """Drop a guest account only when it has no gift orders to fulfill.

    Guests who placed orders are kept (their session is already cleared) so
    admins can still ship. The next guest gets a new user id and cannot see
    those orders via owner-scoped list endpoints.
    """
    if user is None or user.role != "guest":
        return
    has_order = db.scalar(
        select(GiftOrderModel.id).where(GiftOrderModel.owner_user_id == user.id).limit(1)
    )
    if has_order:
        return
    db.delete(user)
    db.commit()


def _gift_order_response(
    order: GiftOrderModel, *, include_analytics: bool = False
) -> GiftOrderResponse:
    return GiftOrderResponse(
        id=order.id,
        prospect_id=order.prospect_id,
        gift_id=order.gift_id,
        recipient_name=order.recipient_name,
        shipping_company=order.shipping_company,
        shipping_street=order.shipping_street,
        shipping_street2=order.shipping_street2,
        shipping_city=order.shipping_city,
        shipping_state=order.shipping_state,
        shipping_postal_code=order.shipping_postal_code,
        shipping_country=order.shipping_country,
        shipping_address=order.shipping_address,
        recipient_email=order.recipient_email,
        redeem_code=order.redeem_code,
        note=order.note,
        status=order.status,
        payment_status=order.payment_status,
        tracking_number=order.tracking_number,
        requested_at=order.requested_at,
        address_requested=bool(order.address_requested) if include_analytics else False,
        address_link_open_count=(order.address_link_open_count or 0) if include_analytics else 0,
        address_link_first_opened_at=(
            order.address_link_first_opened_at if include_analytics else None
        ),
        address_link_last_opened_at=(
            order.address_link_last_opened_at if include_analytics else None
        ),
        address_submitted_at=order.address_submitted_at if include_analytics else None,
        address_declined_at=order.address_declined_at if include_analytics else None,
    )


def _admin_gift_order_response(
    order: GiftOrderModel,
    owner: UserModel,
    prospect: ProspectModel,
    *,
    include_analytics: bool = False,
) -> AdminGiftOrderResponse:
    return AdminGiftOrderResponse(
        id=order.id,
        prospect_id=order.prospect_id,
        gift_id=order.gift_id,
        recipient_name=order.recipient_name,
        shipping_company=order.shipping_company,
        shipping_street=order.shipping_street,
        shipping_street2=order.shipping_street2,
        shipping_city=order.shipping_city,
        shipping_state=order.shipping_state,
        shipping_postal_code=order.shipping_postal_code,
        shipping_country=order.shipping_country,
        shipping_address=order.shipping_address,
        recipient_email=order.recipient_email,
        redeem_code=order.redeem_code,
        note=order.note,
        status=order.status,
        payment_status=order.payment_status,
        tracking_number=order.tracking_number,
        admin_notes=order.admin_notes,
        requested_at=order.requested_at,
        address_requested=bool(order.address_requested) if include_analytics else False,
        address_link_open_count=(order.address_link_open_count or 0) if include_analytics else 0,
        address_link_first_opened_at=(
            order.address_link_first_opened_at if include_analytics else None
        ),
        address_link_last_opened_at=(
            order.address_link_last_opened_at if include_analytics else None
        ),
        address_submitted_at=order.address_submitted_at if include_analytics else None,
        address_declined_at=order.address_declined_at if include_analytics else None,
        owner_user_id=order.owner_user_id,
        owner_email=owner.email if owner else "",
        owner_name=owner.name if owner else None,
        owner_company=owner.company if owner else None,
        prospect_name=prospect.name if prospect else "",
        prospect_email=prospect.email if prospect else "",
    )


def _order_detail_url(order_id: int) -> str:
    return f"{settings.web_base_url.rstrip('/')}/orders/{order_id}"


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("Authorization")
    if not header:
        return None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


def get_current_user(request: Request, response: Response, db: Session = Depends(get_db)) -> UserModel:
    """Authenticate via ``Authorization: Bearer cak_…`` or the session cookie.

    API keys are for server-to-server clients (agents, scripts). The Next.js
    dashboard keeps using HttpOnly cookies. Both resolve to the same user and
    tenancy rules. Admin routes reject API-key auth (see ``get_current_admin``).
    """
    token = _bearer_token(request)
    if token:
        user = authenticate_api_key(token, db)
        if not user:
            raise HTTPException(status_code=401, detail="Invalid or revoked API key.")
        if not _user_email_verified(user):
            raise HTTPException(
                status_code=403,
                detail="Email verification required. Check your inbox for a confirmation link.",
            )
        request.state.auth_method = "api_key"
        return _sync_admin_role(user, db)

    session_id = request.cookies.get(settings.session_cookie_name)
    session = refresh_session_if_needed(session_id)
    if not session:
        raise HTTPException(status_code=401, detail="Not authenticated.")

    user = db.get(UserModel, session.user_id)
    if not user:
        delete_session(session.session_id)
        _clear_session_cookie(response)
        raise HTTPException(status_code=401, detail="Not authenticated.")

    if not _user_email_verified(user):
        delete_session(session.session_id)
        _clear_session_cookie(response)
        raise HTTPException(
            status_code=403,
            detail="Email verification required. Check your inbox for a confirmation link.",
        )

    request.state.auth_method = "session"
    request.state.authenticated_at = session.authenticated_at
    user = _sync_admin_role(user, db)
    _set_session_cookie(response, session.session_id, persistent=user.role != "guest")
    return user


# Same default as https://docs.allauth.org/en/latest/account/configuration.html
RECENT_LOGIN_SECONDS = 300


def _require_recent_login(request: Request) -> None:
    """Changing how someone logs in needs a fresh login, not just an open session."""
    authenticated_at = request.state.authenticated_at
    if authenticated_at is None or datetime.now(UTC) - authenticated_at > timedelta(
        seconds=RECENT_LOGIN_SECONDS
    ):
        raise HTTPException(
            status_code=403,
            detail={"code": "login_required", "message": "For your security, log in again first."},
        )


def get_current_admin(
    request: Request,
    current_user: UserModel = Depends(get_current_user),
) -> UserModel:
    if getattr(request.state, "auth_method", None) == "api_key":
        raise HTTPException(
            status_code=403,
            detail="Admin endpoints require a browser session, not an API key.",
        )
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin access required.")
    return current_user


def _enforce_api_key_create_rate_limit(request: Request, user: UserModel) -> None:
    limiter.check(
        f"api-key-create:user:{user.id}",
        limit=settings.rate_limit_api_key_create,
        window_seconds=settings.rate_limit_api_key_create_window_seconds,
    )
    limiter.check(
        f"api-key-create:ip:{client_ip(request)}",
        limit=settings.rate_limit_api_key_create,
        window_seconds=settings.rate_limit_api_key_create_window_seconds,
    )


def _enforce_order_create_rate_limit(request: Request, user: UserModel) -> None:
    limiter.check(
        f"order-create:user:{user.id}",
        limit=settings.rate_limit_order_create,
        window_seconds=settings.rate_limit_order_create_window_seconds,
    )
    limiter.check(
        f"order-create:ip:{client_ip(request)}",
        limit=settings.rate_limit_order_create_ip,
        window_seconds=settings.rate_limit_order_create_ip_window_seconds,
    )


def _enforce_auth_rate_limit(request: Request, *, email: str | None = None) -> None:
    limiter.check(
        f"auth:ip:{client_ip(request)}",
        limit=settings.rate_limit_auth_ip,
        window_seconds=settings.rate_limit_auth_ip_window_seconds,
    )
    if email:
        limiter.check(
            f"auth:email:{email}",
            limit=settings.rate_limit_auth_email,
            window_seconds=settings.rate_limit_auth_email_window_seconds,
        )


def _api_key_response(record: ApiKeyModel) -> ApiKeyResponse:
    return ApiKeyResponse(
        id=record.id,
        name=record.name,
        key_prefix=record.key_prefix,
        created_at=record.created_at,
        last_used_at=record.last_used_at,
        revoked_at=record.revoked_at,
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "env": settings.app_env}


def _require_cron_secret(request: Request) -> None:
    """Authorize internal job endpoints via CRON_SECRET (Bearer or X-Cron-Secret)."""
    expected = settings.cron_secret
    if not expected:
        if settings.app_env.lower() == "production":
            raise HTTPException(status_code=503, detail="Cron jobs are not configured.")
        return
    auth = request.headers.get("Authorization", "")
    bearer = auth.removeprefix("Bearer ").strip() if auth.lower().startswith("bearer ") else ""
    provided = (request.headers.get("X-Cron-Secret") or bearer or "").strip()
    if not provided or not compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="Invalid cron secret.")


@app.post("/internal/jobs/address-request-followups")
def run_address_request_followups(
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, int]:
    """Send 72h follow-ups for address-request orders still missing a ship-to."""
    _require_cron_secret(request)
    return send_due_address_request_followups(db)


@app.post("/internal/jobs/monthly-billing")
def run_monthly_billing(
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, int | str]:
    """Charge monthly balances on month-end; remind a few days before."""
    _require_cron_secret(request)
    return run_monthly_billing_job(db)


@app.post("/internal/jobs/notify-dead-letters")
def run_notify_dead_letters(
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, int]:
    """Retry failed ops new-order Resend emails for paid/authorized/owed orders."""
    _require_cron_secret(request)
    return retry_notify_dead_letters(db)


@app.get("/internal/jobs/notify-dead-letters")
def get_notify_dead_letters(
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    """Tiny ops list of pending/failed new-order notify dead letters."""
    _require_cron_secret(request)
    return list_ops_notify_dead_letters(db)


@app.get("/gifts", response_model=list[GiftCatalogItem])
def list_gifts() -> list[GiftCatalogItem]:
    return [GiftCatalogItem(**item) for item in list_gift_prices()]


def _start_user_session(
    user: UserModel, request: Request, response: Response, db: Session
) -> None:
    """Sign a verified user in, replacing any session the browser already has."""
    user = _sync_admin_role(user, db)
    previous_session_id = request.cookies.get(settings.session_cookie_name)
    # Switching from guest → registered account: drop empty guests only.
    previous = get_session(previous_session_id)
    if previous and previous.user_id != user.id:
        previous_user = db.get(UserModel, previous.user_id)
        _discard_empty_guest(previous_user, db)
    session = rotate_session(previous_session_id, user.id)
    _set_session_cookie(response, session.session_id, persistent=True)


@app.post("/auth/login")
def login(payload: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)) -> dict[str, str]:
    email = _normalize_email(payload.email)
    _enforce_auth_rate_limit(request, email=email)
    user = db.scalar(select(UserModel).where(UserModel.email == email))
    if not user or user.role == "guest" or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    if not _user_email_verified(user):
        raise HTTPException(
            status_code=403,
            detail="Email verification required. Check your inbox for a confirmation link.",
        )

    _start_user_session(user, request, response, db)
    return {"message": "Logged in."}


@app.post("/auth/signup")
def signup(
    payload: SignupRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, str | bool]:
    email = _normalize_email(payload.email)
    _enforce_auth_rate_limit(request, email=email)
    existing = db.scalar(select(UserModel).where(UserModel.email == email))
    if existing:
        # Same status/message shape as a generic failure — avoid email enumeration.
        raise HTTPException(
            status_code=400,
            detail="Unable to create account with these credentials.",
        )

    role = "admin" if _is_admin_email(email) else "user"
    user = UserModel(
        email=email,
        password_hash=hash_password(payload.password),
        name=payload.name,
        company=payload.company,
        role=role,
        email_verified_at=None,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    email_sent = _issue_email_verification(user, db)

    # Drop any prior guest session; do not authenticate until email is verified.
    previous_session_id = request.cookies.get(settings.session_cookie_name)
    previous = get_session(previous_session_id)
    if previous:
        previous_user = db.get(UserModel, previous.user_id)
        delete_session(previous_session_id)
        if previous_user and previous_user.id != user.id:
            _discard_empty_guest(previous_user, db)
        _clear_session_cookie(response)

    return {
        "message": (
            "Check your email to verify your account."
            if email_sent
            else "Account created, but we could not send the verification email. Use Resend on the next screen."
        ),
        "verification_required": True,
        "email_sent": email_sent,
    }


@app.post("/auth/magic-link")
def request_magic_link(
    payload: MagicLinkRequest, request: Request, db: Session = Depends(get_db)
) -> dict[str, str]:
    """Email a login link. Answers the same way whether or not an account exists."""
    email = _normalize_email(payload.email)
    _enforce_auth_rate_limit(request)
    # The first limit stops one person from using up someone else's links. The
    # second still protects the inbox from many senders.
    for key, limit in (
        (f"magic-link:email-ip:{email}:{client_ip(request)}", settings.rate_limit_magic_link_email),
        (f"magic-link:email:{email}", settings.rate_limit_magic_link_email_total),
    ):
        limiter.check(
            key, limit=limit, window_seconds=settings.rate_limit_magic_link_email_window_seconds
        )
    name = (payload.name or "").strip() or None
    company = (payload.company or "").strip() or None
    # Only the signup page sends these. Whether an account exists must not matter here.
    is_signup = bool(name and company)
    url = magic_link.create_link(
        db,
        email=email,
        name=name,
        company=company,
        next_path=payload.next,
        origin=payload.origin,
        is_signup=is_signup,
    )
    if not send_magic_link(
        to_email=email,
        link_url=url,
        ttl_minutes=magic_link.LINK_TTL_MINUTES,
        is_signup=is_signup,
    ):
        raise HTTPException(
            status_code=503, detail="We could not send the email right now. Try again."
        )
    return {"message": "Check your email for a login link."}


@app.post("/auth/magic-link/confirm")
def confirm_magic_link(
    payload: MagicLinkConfirmRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Use a login link. New accounts may first be asked for a name and company."""
    _enforce_auth_rate_limit(request)
    try:
        user, next_path = magic_link.use_link(
            db,
            token=payload.token.strip(),
            email=_normalize_email(payload.email),
            name=(payload.name or "").strip() or None,
            company=(payload.company or "").strip() or None,
        )
        db.commit()
    except magic_link.DetailsRequiredError:
        return {"status": "details_required"}
    except magic_link.WrongEmailError as exc:
        raise HTTPException(
            status_code=403, detail="This link was sent to a different email address."
        ) from exc
    except (magic_link.InvalidLinkError, IntegrityError) as exc:
        # An IntegrityError means another sign-in just created the same account.
        db.rollback()
        raise HTTPException(
            status_code=400, detail="This login link has expired or was already used."
        ) from exc
    db.refresh(user)
    _start_user_session(user, request, response, db)
    return {"status": "ok", "next_path": next_path}


def _google_redirect(origin: str, path: str, **params: str) -> RedirectResponse:
    query = f"?{urlencode(params)}" if params else ""
    return RedirectResponse(
        f"{origin}{path}{query}", status_code=303, headers={"Cache-Control": "no-store"}
    )


def _google_error_code(exc: Exception) -> str:
    """Log why sign-in stopped and return the code the web app explains to the user."""
    if isinstance(exc, google_auth.GoogleSignInError):
        # %r escapes line breaks: the detail can hold text from the request.
        logger.warning("Google sign-in stopped: %s (%r)", exc.code, str(exc)[:300])
        return exc.code
    # The only HTTPException here is the auth rate limit. An IntegrityError means
    # two callbacks raced for the same account; its text holds user data.
    logger.warning("Google sign-in stopped: %s", type(exc).__name__)
    return "google_rate_limited" if isinstance(exc, HTTPException) else "google_failed"


def _set_google_state_cookie(response: Response, pending: google_auth.PendingSignIn) -> None:
    response.set_cookie(
        key=google_auth.state_cookie_name(),
        value=google_auth.encode_pending(pending),
        max_age=google_auth.STATE_TTL_SECONDS,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
    )


@app.get("/auth/google/start")
def google_sign_in_start(
    request: Request,
    origin: str | None = None,
    next: str | None = None,
) -> RedirectResponse:
    """Send the browser to Google. ``origin`` is the web host the user is on."""
    pending = google_auth.new_pending_sign_in(origin=origin, next_path=next)
    try:
        if not google_auth.is_configured():
            raise google_auth.GoogleSignInError("google_unavailable")
        _enforce_auth_rate_limit(request)
        url = google_auth.authorization_url(pending)
    except (google_auth.GoogleSignInError, HTTPException) as exc:
        return _google_redirect(
            pending.origin, "/login", error=_google_error_code(exc), next=pending.next_path
        )
    response = RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})
    _set_google_state_cookie(response, pending)
    return response


@app.post("/auth/google/link")
def google_link_start(
    payload: GoogleLinkRequest,
    request: Request,
    response: Response,
    current_user: UserModel = Depends(get_current_user),
) -> dict[str, str]:
    """Start connecting Google to the signed-in account. Returns the Google URL."""
    if current_user.role == "guest" or request.state.auth_method != "session":
        raise HTTPException(status_code=403, detail="Log in to connect Google.")
    if current_user.google_sub is not None:
        raise HTTPException(status_code=409, detail="Google is already connected.")
    _require_recent_login(request)
    if not google_auth.is_configured():
        raise HTTPException(status_code=503, detail="Google sign-in is not available.")
    _enforce_auth_rate_limit(request)
    pending = google_auth.new_pending_sign_in(
        origin=payload.origin, next_path="/profile", link_user_id=current_user.id
    )
    try:
        url = google_auth.authorization_url(pending)
    except google_auth.GoogleSignInError as exc:
        logger.warning("Google connect could not start: %s", exc)
        raise HTTPException(
            status_code=502, detail="Could not reach Google. Try again."
        ) from exc
    _set_google_state_cookie(response, pending)
    return {"url": url}


@app.post("/auth/google/disconnect")
def google_disconnect(
    request: Request,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Remove Google from the signed-in account. Email links always still work."""
    if current_user.role == "guest" or request.state.auth_method != "session":
        raise HTTPException(status_code=403, detail="Log in to disconnect Google.")
    if current_user.google_sub is None:
        raise HTTPException(status_code=409, detail="Google is not connected.")
    _require_recent_login(request)
    current_user.google_sub = None
    db.commit()
    _notify_google_changed(current_user, added=False)
    return {"message": "Google disconnected."}


@app.get(google_auth.CALLBACK_PATH)
def google_sign_in_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Google sends the browser back here. Always answers with a redirect to the web app."""
    pending = google_auth.decode_pending(request.cookies.get(google_auth.state_cookie_name()))
    try:
        # State ties this response to the browser that started sign-in.
        if pending is None or not google_auth.matches(pending.state, state):
            raise google_auth.GoogleSignInError("google_expired")
        if error:
            raise google_auth.GoogleSignInError(
                "google_cancelled" if error == "access_denied" else "google_failed", error
            )
        if not code:
            raise google_auth.GoogleSignInError("google_failed", "callback has no code")
        _enforce_auth_rate_limit(request)
        identity = google_auth.fetch_identity(code=code, pending=pending)
        if pending.link_user_id is not None:
            response = _finish_google_link(identity, pending, request, db)
        else:
            response = _finish_google_sign_in(identity, pending, request, db)
    except (google_auth.GoogleSignInError, HTTPException, IntegrityError) as exc:
        db.rollback()
        error_code = _google_error_code(exc)
        if pending is not None and pending.link_user_id is not None:
            response = _google_redirect(pending.origin, "/profile", error=error_code)
        else:
            response = _google_redirect(
                pending.origin if pending else web_origin(None),
                "/login",
                error=error_code,
                next=pending.next_path if pending else DEFAULT_NEXT_PATH,
            )
    # State is single use.
    response.delete_cookie(
        google_auth.state_cookie_name(),
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
    )
    return response


def _notify_google_changed(user: UserModel, *, added: bool) -> None:
    contact_url = f"{settings.web_base_url.rstrip('/')}/contact"
    if not send_google_sign_in_notice(to_email=user.email, added=added, contact_url=contact_url):
        logger.error("Google sign-in notice was not sent for user_id=%s", user.id)


def _finish_google_sign_in(
    identity: google_auth.GoogleIdentity,
    pending: google_auth.PendingSignIn,
    request: Request,
    db: Session,
) -> RedirectResponse:
    user = google_auth.user_for_identity(db, identity)
    is_new = user.id is None
    google_added = not is_new and inspect(user).attrs.google_sub.history.has_changes()
    db.commit()
    db.refresh(user)
    if google_added:
        _notify_google_changed(user, added=True)
    if not _user_email_verified(user):
        params = {"email": user.email}
        if is_new and not _issue_email_verification(user, db):
            params["sendFailed"] = "1"
        return _google_redirect(pending.origin, "/check-email", **params)
    response = _google_redirect(pending.origin, pending.next_path)
    _start_user_session(user, request, response, db)
    return response


def _finish_google_link(
    identity: google_auth.GoogleIdentity,
    pending: google_auth.PendingSignIn,
    request: Request,
    db: Session,
) -> RedirectResponse:
    session = get_session(request.cookies.get(settings.session_cookie_name))
    if session is None or session.user_id != pending.link_user_id:
        raise google_auth.GoogleSignInError("google_expired")
    user = db.get(UserModel, session.user_id)
    if user is None:
        raise google_auth.GoogleSignInError("google_expired")
    google_auth.link_identity(db, user, identity)
    db.commit()
    _notify_google_changed(user, added=True)
    return _google_redirect(pending.origin, "/profile", google="connected")


@app.post("/auth/verify-email")
def verify_email(
    payload: VerifyEmailRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    token = (payload.token or "").strip()
    if not token:
        raise HTTPException(status_code=400, detail="Invalid or expired verification link.")

    token_hash = _hash_email_verification_token(token)
    user = db.scalar(
        select(UserModel).where(UserModel.email_verification_token_hash == token_hash)
    )
    now = datetime.now(UTC)
    expires = user.email_verification_expires_at if user else None
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    if (
        not user
        or user.role == "guest"
        or expires is None
        or expires < now
    ):
        raise HTTPException(status_code=400, detail="Invalid or expired verification link.")

    next_path = DEFAULT_NEXT_PATH
    if user.email_verified_at is None:
        # Owning the inbox does not prove this person created the account. Keep a
        # password only if they know it, and make them connect Google again.
        password_hash = user.password_hash
        if password_hash and not payload.remove_password:
            if payload.password is None:
                return {"status": "password_required"}
            _enforce_auth_rate_limit(request, email=user.email)
            if not verify_password(payload.password, password_hash):
                raise HTTPException(status_code=403, detail="Incorrect password.")
        else:
            password_hash = None
        if user.google_sub is not None:
            next_path = "/profile?google=reconnect"
        claim_unverified_account(user, name=user.name, company=user.company)
        user.password_hash = password_hash
    user.email_verification_token_hash = None
    user.email_verification_expires_at = None
    db.commit()
    db.refresh(user)

    _start_user_session(user, request, response, db)
    return {"status": "ok", "message": "Email verified.", "next_path": next_path}


@app.post("/auth/resend-verification")
def resend_verification(
    payload: ResendVerificationRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, str | bool]:
    email = _normalize_email(payload.email)
    _enforce_auth_rate_limit(request, email=email)
    user = db.scalar(select(UserModel).where(UserModel.email == email))
    email_sent = False
    if user and user.role != "guest" and user.email_verified_at is None:
        email_sent = _issue_email_verification(user, db)
        if not email_sent:
            # Account exists and needs verification, but mail failed — surface that
            # so the user is not stuck on a silent no-op.
            raise HTTPException(
                status_code=503,
                detail=(
                    "We could not send the verification email right now. "
                    "Confirm RESEND_API_KEY / RESEND_FROM on the API, then try again."
                ),
            )
    # Same success response whether or not an account needs verification (anti-enumeration).
    return {
        "message": "If an account needs verification, we sent an email.",
        "email_sent": email_sent,
    }


@app.post("/auth/guest")
def guest_login(request: Request, response: Response, db: Session = Depends(get_db)) -> dict[str, str]:
    """Start an ephemeral guest session.

    Each guest gets a fresh user id (so they cannot see prior guest data).
    Gift orders are retained after logout for fulfillment; empty guests are
    cleaned up. Follow-ups are not offered to guests.
    """
    _enforce_auth_rate_limit(request)
    previous_session_id = request.cookies.get(settings.session_cookie_name)
    previous = get_session(previous_session_id)
    if previous:
        previous_user = db.get(UserModel, previous.user_id)
        delete_session(previous_session_id)
        _discard_empty_guest(previous_user, db)

    now = datetime.now(UTC)
    user = UserModel(
        email=f"guest-{token_urlsafe(12).lower()}@guest.example.com",
        password_hash=hash_password(token_urlsafe(32)),
        role="guest",
        email_verified_at=now,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    session = create_session(user.id)
    _set_session_cookie(response, session.session_id, persistent=False)
    return {"message": "Continuing as guest."}


@app.post("/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)) -> dict[str, str]:
    session_id = request.cookies.get(settings.session_cookie_name)
    record = get_session(session_id)
    user = db.get(UserModel, record.user_id) if record else None
    delete_session(session_id)
    _discard_empty_guest(user, db)
    _clear_session_cookie(response)
    return {"message": "Logged out."}


_AVATAR_CONTENT_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})


def _user_has_oauth_crm_connection(user_id: int, db: Session) -> bool:
    row = db.scalar(
        select(IntegrationConnectionModel).where(
            IntegrationConnectionModel.owner_user_id == user_id,
            IntegrationConnectionModel.provider.in_(
                [PROVIDER_SALESFORCE, PROVIDER_HUBSPOT]
            ),
            IntegrationConnectionModel.enabled.is_(True),
        )
    )
    return row is not None


def _user_has_active_api_key(user_id: int, db: Session) -> bool:
    row = db.scalar(
        select(ApiKeyModel.id).where(
            ApiKeyModel.owner_user_id == user_id,
            ApiKeyModel.revoked_at.is_(None),
        )
    )
    return row is not None


def _user_eligible_for_monthly_billing(user_id: int, db: Session) -> bool:
    return _user_has_oauth_crm_connection(user_id, db) or _user_has_active_api_key(
        user_id, db
    )


def _me_response(
    user: UserModel,
    db: Session | None = None,
) -> dict[str, str | int | bool | None]:
    payload: dict[str, str | int | bool | None] = {
        "user_id": user.id,
        "email": user.email,
        "name": user.name,
        "company": user.company,
        "role": user.role,
        "is_guest": user.role == "guest",
        "email_verified": _user_email_verified(user),
        "has_password": user.password_hash is not None,
        "google_connected": user.google_sub is not None,
        "has_avatar": bool(user.avatar_data),
        "billing_mode": user.billing_mode or BILLING_MODE_PER_ORDER,
        "auto_order_enabled": bool(user.auto_order_enabled),
        "auto_order_gift_id": user.auto_order_gift_id,
        "has_payment_method": user_has_saved_payment_method(user),
        "crm_connected": False,
        "has_api_key": False,
        "monthly_balance_cents": 0,
        "monthly_order_count": 0,
        "max_spending_cents": user.max_spending_cents,
    }
    if db is not None:
        payload["crm_connected"] = _user_has_oauth_crm_connection(user.id, db)
        payload["has_api_key"] = _user_has_active_api_key(user.id, db)
        amount, _currency, count = monthly_balance_for_user(user.id, db)
        payload["monthly_balance_cents"] = amount
        payload["monthly_order_count"] = count
    return payload


@app.get("/auth/me")
def me(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str | int | bool | None]:
    return _me_response(current_user, db)


@app.patch("/auth/me/billing")
def update_billing_prefs(
    payload: BillingPrefsUpdateRequest,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str | int | bool | None]:
    if current_user.role == "guest":
        raise HTTPException(
            status_code=403,
            detail="Guest accounts cannot change billing preferences.",
        )

    oauth_crm = _user_has_oauth_crm_connection(current_user.id, db)
    monthly_ok = oauth_crm or _user_has_active_api_key(current_user.id, db)
    wants_monthly = (
        payload.billing_mode == BILLING_MODE_MONTHLY
        if payload.billing_mode is not None
        else user_uses_monthly_billing(current_user)
    )
    wants_auto = (
        payload.auto_order_enabled
        if payload.auto_order_enabled is not None
        else bool(current_user.auto_order_enabled)
    )

    updating_limit = "max_spending_cents" in payload.model_fields_set
    if wants_monthly and not monthly_ok:
        raise HTTPException(
            status_code=400,
            detail="Connect Salesforce or HubSpot, or create an API key, before enabling monthly billing.",
        )
    if wants_auto and not oauth_crm:
        raise HTTPException(
            status_code=400,
            detail="Connect Salesforce or HubSpot before enabling auto-order.",
        )
    if updating_limit and not monthly_ok:
        raise HTTPException(
            status_code=400,
            detail="Connect Salesforce or HubSpot, or create an API key, before setting a max spending limit.",
        )

    if payload.billing_mode is not None:
        if payload.billing_mode == BILLING_MODE_MONTHLY and not user_has_saved_payment_method(
            current_user
        ):
            raise HTTPException(
                status_code=400,
                detail="Add a payment method before enabling monthly billing.",
            )
        current_user.billing_mode = payload.billing_mode

    if payload.auto_order_gift_id is not None:
        current_user.auto_order_gift_id = payload.auto_order_gift_id

    if payload.auto_order_enabled is not None:
        if payload.auto_order_enabled:
            gift_id = current_user.auto_order_gift_id
            if gift_id not in AUTO_ORDER_GIFT_IDS:
                raise HTTPException(
                    status_code=400,
                    detail="Choose a 4-cookie or 12-cookie pack before enabling auto-order.",
                )
        current_user.auto_order_enabled = payload.auto_order_enabled

    if updating_limit:
        current_user.max_spending_cents = payload.max_spending_cents
        current_user.spending_limit_notified_at = None

    db.add(current_user)
    db.commit()
    db.refresh(current_user)
    return _me_response(current_user, db)


@app.post("/auth/me/billing/setup-payment-method")
def setup_billing_payment_method(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    if current_user.role == "guest":
        raise HTTPException(
            status_code=403,
            detail="Guest accounts cannot save a payment method.",
        )
    if not _user_eligible_for_monthly_billing(current_user.id, db):
        raise HTTPException(
            status_code=400,
            detail="Connect Salesforce or HubSpot, or create an API key, before saving a card for monthly billing.",
        )
    setup_url = create_setup_checkout_session(current_user, db)
    return {"setup_url": setup_url}


@app.post("/auth/me/billing/pay-balance")
def pay_monthly_balance(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    if current_user.role == "guest":
        raise HTTPException(
            status_code=403,
            detail="Guest accounts cannot pay a monthly balance.",
        )
    # Allow payoff even after switching back to per_order while owed orders remain.
    return charge_owed_balance(current_user, db, notify_on_failure=False)


@app.get("/auth/me/avatar")
def get_my_avatar(current_user: UserModel = Depends(get_current_user)) -> Response:
    if not current_user.avatar_data:
        raise HTTPException(status_code=404, detail="No profile photo.")
    return Response(
        content=current_user.avatar_data,
        media_type=current_user.avatar_content_type or "image/jpeg",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@app.post("/auth/me/avatar")
async def upload_my_avatar(
    file: UploadFile = File(...),
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str | int | bool | None]:
    content_type = (file.content_type or "").strip().lower()
    if content_type not in _AVATAR_CONTENT_TYPES:
        raise HTTPException(
            status_code=400,
            detail="Profile photo must be a JPEG, PNG, or WebP image.",
        )
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Profile photo file is empty.")
    if len(data) > settings.avatar_max_bytes:
        max_mb = settings.avatar_max_bytes / (1024 * 1024)
        raise HTTPException(
            status_code=400,
            detail=f"Profile photo must be {max_mb:g} MB or smaller.",
        )
    current_user.avatar_data = data
    current_user.avatar_content_type = content_type
    db.add(current_user)
    db.commit()
    db.refresh(current_user)
    return _me_response(current_user, db)


@app.delete("/auth/me/avatar")
def delete_my_avatar(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str | int | bool | None]:
    current_user.avatar_data = None
    current_user.avatar_content_type = None
    db.add(current_user)
    db.commit()
    db.refresh(current_user)
    return _me_response(current_user, db)


@app.post("/auth/me/password")
def change_my_password(
    payload: ChangePasswordRequest,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    if current_user.role == "guest":
        raise HTTPException(
            status_code=403,
            detail="Guest accounts cannot change a password.",
        )
    if current_user.password_hash is None:
        raise HTTPException(
            status_code=400,
            detail="You sign in with Google, so there is no password to change.",
        )
    if not verify_password(payload.current_password, current_user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")
    if payload.current_password == payload.new_password:
        raise HTTPException(
            status_code=400,
            detail="New password must be different from the current password.",
        )
    current_user.password_hash = hash_password(payload.new_password)
    db.add(current_user)
    db.commit()
    return {"message": "Password updated."}


@app.get("/api-keys", response_model=list[ApiKeyResponse])
def get_api_keys(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ApiKeyResponse]:
    if current_user.role == "guest":
        raise HTTPException(
            status_code=403,
            detail="Guest accounts cannot manage API keys.",
        )
    return [_api_key_response(record) for record in list_api_keys(current_user, db)]


@app.post("/api-keys", response_model=ApiKeyCreateResponse, status_code=201)
def post_api_key(
    payload: ApiKeyCreateRequest,
    request: Request,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApiKeyCreateResponse:
    _enforce_api_key_create_rate_limit(request, current_user)
    record, raw_key = create_api_key(owner=current_user, name=payload.name, db=db)
    base = _api_key_response(record)
    return ApiKeyCreateResponse(**base.model_dump(), api_key=raw_key)


@app.delete("/api-keys/{key_id}", response_model=ApiKeyResponse)
def delete_api_key(
    key_id: int,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApiKeyResponse:
    if current_user.role == "guest":
        raise HTTPException(
            status_code=403,
            detail="Guest accounts cannot manage API keys.",
        )
    record = revoke_api_key(owner=current_user, key_id=key_id, db=db)
    return _api_key_response(record)


@app.post("/billing/webhook")
async def stripe_webhook(request: Request, db: Session = Depends(get_db)) -> dict[str, bool]:
    ensure_stripe_webhook_configured()
    payload = await request.body()
    signature = request.headers.get("Stripe-Signature")
    if not signature:
        raise HTTPException(status_code=400, detail="Missing Stripe signature.")
    try:
        event = stripe.Webhook.construct_event(payload, signature, settings.stripe_webhook_secret)
    except stripe.error.SignatureVerificationError:
        raise HTTPException(status_code=400, detail="Invalid Stripe signature.")
    except ValueError:
        # Raised by construct_event when the request body is not valid JSON.
        raise HTTPException(status_code=400, detail="Invalid Stripe webhook payload.")

    if event["type"] == "checkout.session.completed":
        fulfill_order_from_checkout_session(event["data"]["object"], db)
    elif event["type"] == "payment_intent.canceled":
        # Stripe drops uncaptured authorizations (~7 days); keep local state in sync.
        expire_authorization_for_payment_intent(event["data"]["object"], db)

    return {"received": True}


@app.get("/prospects", response_model=list[ProspectResponse])
def list_prospects(
    q: str | None = None,
    deal_status: str | None = None,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ProspectResponse]:
    filters = [ProspectModel.owner_user_id == current_user.id]
    needle = (q or "").strip()
    if needle:
        pattern = f"%{needle.lower()}%"
        filters.append(
            or_(
                func.lower(ProspectModel.name).like(pattern),
                func.lower(ProspectModel.email).like(pattern),
            )
        )
    status = (deal_status or "").strip()
    if status:
        if status not in {"open", "won", "lost"}:
            raise HTTPException(status_code=422, detail="deal_status must be open, won, or lost.")
        filters.append(ProspectModel.deal_status == status)
    records = db.scalars(
        select(ProspectModel).where(*filters).order_by(ProspectModel.created_at.desc())
    ).all()
    return [
        ProspectResponse(
            id=record.id,
            name=record.name,
            email=record.email,
            deal_status=record.deal_status,
        )
        for record in records
    ]


@app.post("/prospects", response_model=ProspectResponse, status_code=201)
def create_prospect(
    payload: ProspectCreateRequest,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ProspectResponse:
    prospect = ProspectModel(
        owner_user_id=current_user.id,
        name=payload.name.strip(),
        email=_normalize_email(str(payload.email)),
        deal_status=payload.deal_status,
    )
    db.add(prospect)
    db.commit()
    db.refresh(prospect)
    return ProspectResponse(
        id=prospect.id,
        name=prospect.name,
        email=prospect.email,
        deal_status=prospect.deal_status,
    )


@app.get("/prospects/{prospect_id}", response_model=ProspectResponse)
def get_prospect(
    prospect_id: int,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ProspectResponse:
    prospect = db.get(ProspectModel, prospect_id)
    if not prospect or prospect.owner_user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Prospect not found.")
    return ProspectResponse(
        id=prospect.id,
        name=prospect.name,
        email=prospect.email,
        deal_status=prospect.deal_status,
    )


@app.patch("/prospects/{prospect_id}", response_model=ProspectResponse)
def update_prospect(
    prospect_id: int,
    payload: ProspectUpdateRequest,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ProspectResponse:
    prospect = db.get(ProspectModel, prospect_id)
    if not prospect or prospect.owner_user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Prospect not found.")

    if payload.name is not None:
        prospect.name = payload.name.strip()
    if payload.email is not None:
        prospect.email = _normalize_email(str(payload.email))
    if payload.deal_status is not None:
        prospect.deal_status = payload.deal_status

    db.add(prospect)
    db.commit()
    db.refresh(prospect)
    return ProspectResponse(
        id=prospect.id,
        name=prospect.name,
        email=prospect.email,
        deal_status=prospect.deal_status,
    )


@app.get("/dashboard/summary", response_model=DashboardSummaryResponse)
def get_dashboard_summary(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DashboardSummaryResponse:
    return DashboardSummaryResponse(**summarize_dashboard(db, current_user.id))


@app.get("/dashboard/needs-attention", response_model=DashboardNeedsAttentionResponse)
def get_dashboard_needs_attention(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DashboardNeedsAttentionResponse:
    return DashboardNeedsAttentionResponse(**list_needs_attention(db, current_user.id))


def _note_template_response(record: NoteTemplateModel) -> NoteTemplateResponse:
    return NoteTemplateResponse(
        id=record.id,
        name=record.name,
        body=record.body,
        created_at=record.created_at,
    )


def _owned_note_template(
    template_id: int, current_user: UserModel, db: Session
) -> NoteTemplateModel:
    record = db.get(NoteTemplateModel, template_id)
    if not record or record.owner_user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Note template not found.")
    return record


@app.get("/note-templates", response_model=list[NoteTemplateResponse])
def list_note_templates(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[NoteTemplateResponse]:
    records = db.scalars(
        select(NoteTemplateModel)
        .where(NoteTemplateModel.owner_user_id == current_user.id)
        .order_by(NoteTemplateModel.created_at.desc(), NoteTemplateModel.id.desc())
    ).all()
    return [_note_template_response(record) for record in records]


@app.post("/note-templates", response_model=NoteTemplateResponse, status_code=201)
def create_note_template(
    payload: NoteTemplateCreateRequest,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> NoteTemplateResponse:
    count = db.scalar(
        select(func.count(NoteTemplateModel.id)).where(
            NoteTemplateModel.owner_user_id == current_user.id
        )
    )
    if (count or 0) >= NOTE_TEMPLATE_MAX_PER_USER:
        raise HTTPException(
            status_code=400,
            detail=f"You can save at most {NOTE_TEMPLATE_MAX_PER_USER} note templates.",
        )
    record = NoteTemplateModel(
        owner_user_id=current_user.id,
        name=payload.name,
        body=payload.body,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return _note_template_response(record)


@app.get("/note-templates/{template_id}", response_model=NoteTemplateResponse)
def get_note_template(
    template_id: int,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> NoteTemplateResponse:
    return _note_template_response(_owned_note_template(template_id, current_user, db))


@app.patch("/note-templates/{template_id}", response_model=NoteTemplateResponse)
def update_note_template(
    template_id: int,
    payload: NoteTemplateUpdateRequest,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> NoteTemplateResponse:
    record = _owned_note_template(template_id, current_user, db)
    if payload.name is not None:
        record.name = payload.name
    if payload.body is not None:
        record.body = payload.body
    db.add(record)
    db.commit()
    db.refresh(record)
    return _note_template_response(record)


@app.delete("/note-templates/{template_id}", status_code=204)
def delete_note_template(
    template_id: int,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    record = _owned_note_template(template_id, current_user, db)
    db.delete(record)
    db.commit()


@app.post("/gift-orders", response_model=GiftOrderCreateResponse, status_code=201)
def create_gift_order(
    payload: GiftOrderCreateRequest,
    request: Request,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> GiftOrderCreateResponse:
    _enforce_order_create_rate_limit(request, current_user)
    if not is_known_gift(payload.gift_id.strip()):
        raise HTTPException(status_code=400, detail="Unknown gift selection.")

    prospect = db.get(ProspectModel, payload.prospect_id)
    if not prospect or prospect.owner_user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Prospect not found.")

    monthly = (
        user_uses_monthly_billing(current_user)
        and user_has_saved_payment_method(current_user)
    )

    if payload.request_recipient_address:
        if current_user.role == "guest":
            raise HTTPException(
                status_code=403,
                detail="Guest accounts cannot request a shipping address from the recipient.",
            )
        token, expires_at = _mint_address_request_token()
        redeem_code = _mint_redeem_code(db)
        order = GiftOrderModel(
            owner_user_id=current_user.id,
            prospect_id=payload.prospect_id,
            gift_id=payload.gift_id.strip(),
            recipient_name=payload.recipient_name.strip(),
            **empty_shipping_address_values(),
            recipient_email=(
                str(payload.recipient_email).strip().lower()
                if payload.recipient_email
                else None
            ),
            note=payload.note.strip(),
            status="no_address",
            payment_status="pending",
            address_request_token=token,
            redeem_code=redeem_code,
            address_request_expires_at=expires_at,
            # Email is sent after Stripe authorization succeeds — or immediately for monthly.
            address_request_sent_at=None,
            address_requested=True,
        )
        db.add(order)
        db.commit()
        db.refresh(order)

        if monthly:
            try:
                order = prepare_monthly_owed_order(order, db)
            except HTTPException:
                db.delete(order)
                db.commit()
                raise
            response = _gift_order_response(
                order, include_analytics=True
            )
            return GiftOrderCreateResponse(**response.model_dump(), checkout_url=None)

        try:
            checkout_url = create_checkout_session_for_order(
                order,
                current_user,
                db,
                origin=request.headers.get("origin"),
            )
        except HTTPException:
            db.delete(order)
            db.commit()
            raise

        db.refresh(order)
        response = _gift_order_response(
                order, include_analytics=True
            )
        return GiftOrderCreateResponse(**response.model_dump(), checkout_url=checkout_url)

    address_values = shipping_address_values(
        parts=parts_from_shipping_payload(payload),
        blob=payload.shipping_address,
    )
    order = GiftOrderModel(
        owner_user_id=current_user.id,
        prospect_id=payload.prospect_id,
        gift_id=payload.gift_id.strip(),
        recipient_name=payload.recipient_name.strip(),
        **address_values,
        note=payload.note.strip(),
        status="pending_payment",
        payment_status="pending",
    )
    db.add(order)
    db.commit()
    db.refresh(order)

    if monthly:
        try:
            order = prepare_monthly_owed_order(order, db)
        except HTTPException:
            db.delete(order)
            db.commit()
            raise
        response = _gift_order_response(
                order, include_analytics=True
            )
        return GiftOrderCreateResponse(**response.model_dump(), checkout_url=None)

    try:
        checkout_url = create_checkout_session_for_order(
            order,
            current_user,
            db,
            origin=request.headers.get("origin"),
        )
    except HTTPException:
        # Checkout could not be created (e.g. Stripe not configured). Don't leave
        # behind an unpayable pending order.
        db.delete(order)
        db.commit()
        raise

    db.refresh(order)
    response = _gift_order_response(
                order, include_analytics=True
            )
    return GiftOrderCreateResponse(**response.model_dump(), checkout_url=checkout_url)


def _find_or_create_prospect_for_import(
    *,
    owner: UserModel,
    name: str,
    email: str,
    db: Session,
) -> ProspectModel:
    """Reuse an existing prospect with the same email, otherwise create one."""
    existing = db.scalar(
        select(ProspectModel).where(
            ProspectModel.owner_user_id == owner.id,
            ProspectModel.email == email,
        )
    )
    if existing:
        return existing
    prospect = ProspectModel(
        owner_user_id=owner.id,
        name=name,
        email=email,
        deal_status="open",
    )
    db.add(prospect)
    db.flush()
    return prospect


@app.get("/gift-orders/import/template")
def download_gift_order_csv_template(
    current_user: UserModel = Depends(get_current_user),
) -> PlainTextResponse:
    """Blank CSV template (headers only) for bulk cookie orders."""
    _ = current_user
    return PlainTextResponse(
        content=template_csv(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="cookie-orders-template.csv"',
        },
    )


@app.get("/gift-orders/import/example")
def download_gift_order_csv_example(
    current_user: UserModel = Depends(get_current_user),
) -> PlainTextResponse:
    """Example CSV with headers and sample rows."""
    _ = current_user
    return PlainTextResponse(
        content=example_csv(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="cookie-orders-example.csv"',
        },
    )


@app.post("/gift-orders/import", response_model=GiftOrderImportResponse, status_code=201)
async def import_gift_orders_csv(
    request: Request,
    file: UploadFile = File(...),
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> GiftOrderImportResponse:
    """Create multiple cookie orders from a CSV upload.

    Columns: Name, Email, Cookies (4 or 12), Note: 150 char (optional), Address
    (optional). Blank comments use the default gift note. Rows without an
    address request shipping from the recipient via email after payment is
    authorized. Guests cannot import.
    """
    _enforce_order_create_rate_limit(request, current_user)
    if current_user.role == "guest":
        raise HTTPException(
            status_code=403,
            detail="Guest accounts cannot import orders. Please create an account.",
        )

    filename = (file.filename or "").strip().lower()
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="CSV file is empty.")
    if looks_like_excel_workbook(filename, raw):
        raise HTTPException(status_code=400, detail=workbook_upload_message(filename))
    if filename and not filename.endswith(".csv"):
        raise HTTPException(status_code=400, detail=non_csv_upload_message())
    if len(raw) > settings.csv_import_max_bytes:
        raise HTTPException(
            status_code=400,
            detail=(
                f"CSV file is too large "
                f"(max {settings.csv_import_max_bytes // 1024} KB)."
            ),
        )

    parsed_rows, parse_errors = parse_gift_orders_csv(raw)
    if parse_errors:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "CSV validation failed. No orders were created.",
                "errors": [{"row": e.row, "message": e.message} for e in parse_errors],
            },
        )

    created: list[GiftOrderCreateResponse] = []
    staged_orders: list[GiftOrderModel] = []
    batch_checkout_url: str | None = None
    monthly = (
        user_uses_monthly_billing(current_user)
        and user_has_saved_payment_method(current_user)
    )

    try:
        for row in parsed_rows:
            prospect = _find_or_create_prospect_for_import(
                owner=current_user,
                name=row.recipient_name,
                email=row.recipient_email
                or f"import-{token_urlsafe(8).lower()}@no-email.closeandkeep.local",
                db=db,
            )
            if row.request_recipient_address:
                token, expires_at = _mint_address_request_token()
                order = GiftOrderModel(
                    owner_user_id=current_user.id,
                    prospect_id=prospect.id,
                    gift_id=row.gift_id,
                    recipient_name=row.recipient_name,
                    **empty_shipping_address_values(),
                    recipient_email=row.recipient_email,
                    note=row.note,
                    status="no_address",
                    payment_status="pending",
                    address_request_token=token,
                    redeem_code=_mint_redeem_code(db),
                    address_request_expires_at=expires_at,
                    address_request_sent_at=None,
                    address_requested=True,
                )
            else:
                order = GiftOrderModel(
                    owner_user_id=current_user.id,
                    prospect_id=prospect.id,
                    gift_id=row.gift_id,
                    recipient_name=row.recipient_name,
                    **shipping_address_values(
                        parts=row.address_parts,
                        blob=row.shipping_address,
                    ),
                    recipient_email=row.recipient_email,
                    note=row.note,
                    status="pending_payment",
                    payment_status="pending",
                )
            db.add(order)
            staged_orders.append(order)

        db.commit()
        for order in staged_orders:
            db.refresh(order)

        checkout_by_id: dict[int, str | None] = {}

        if monthly:
            assert_spending_limit_allows(
                current_user,
                db,
                additional_gift_ids=[order.gift_id for order in staged_orders],
                blocked_recipient_names=[
                    order.recipient_name for order in staged_orders
                ],
            )
            # One ops digest for the whole CSV — including rows still waiting
            # on a recipient address — instead of one email per line.
            notify_each = len(staged_orders) == 1
            for order in staged_orders:
                order = prepare_monthly_owed_order(
                    order, db, notify_ops=notify_each
                )
                checkout_by_id[order.id] = None
            if not notify_each:
                from .fulfillment import dispatch_queued_fulfillment_batch

                batch_items = []
                for order in staged_orders:
                    db.refresh(order)
                    prospect = db.get(ProspectModel, order.prospect_id)
                    if prospect is not None:
                        batch_items.append((order, prospect))
                dispatch_queued_fulfillment_batch(
                    batch_items, owner=current_user, db=db
                )
        else:
            known_address = [
                o
                for o in staged_orders
                if o.status == "pending_payment" and o.shipping_address
            ]
            needs_address = [o for o in staged_orders if o.status == "no_address"]

            if known_address:
                batch_checkout_url = create_checkout_session_for_orders(
                    known_address,
                    current_user,
                    db,
                    origin=request.headers.get("origin"),
                )
                for order in known_address:
                    db.refresh(order)
                    checkout_by_id[order.id] = batch_checkout_url

            for order in needs_address:
                checkout_url = create_checkout_session_for_order(
                    order,
                    current_user,
                    db,
                    origin=request.headers.get("origin"),
                )
                db.refresh(order)
                checkout_by_id[order.id] = checkout_url

        for order in staged_orders:
            db.refresh(order)
            response = _gift_order_response(
                order, include_analytics=True
            )
            created.append(
                GiftOrderCreateResponse(
                    **response.model_dump(),
                    checkout_url=checkout_by_id.get(order.id),
                )
            )
    except Exception:
        # Roll back any orders created for this batch so a failed Stripe setup
        # does not leave unpaid orphans behind.
        for order in staged_orders:
            db_order = db.get(GiftOrderModel, order.id) if order.id else None
            if db_order:
                db.delete(db_order)
        db.commit()
        raise

    return GiftOrderImportResponse(created=created, batch_checkout_url=batch_checkout_url)


def _submit_shipping_for_order(
    order: GiftOrderModel,
    payload: AddressSubmitRequest,
    db: Session,
    *,
    channel: str = "link",
) -> AddressRequestPublicResponse:
    if order.status != "no_address" or order.shipping_address:
        return AddressRequestPublicResponse(
            recipient_name=order.recipient_name,
            gift_id=order.gift_id,
            note=order.note,
            already_submitted=True,
        )
    if order.payment_status not in {"authorized", "owed"}:
        raise HTTPException(
            status_code=400,
            detail="This gift is not ready for an address yet. Please try again later.",
        )

    address_values = shipping_address_values(
        parts=parts_from_shipping_payload(payload),
        blob=payload.shipping_address,
    )
    values: dict[str, str | None] = {**address_values}
    if payload.recipient_name:
        values["recipient_name"] = payload.recipient_name.strip()

    payment_status = order.payment_status

    # Atomic claim: only one concurrent submit can transition no_address → address set.
    result = db.execute(
        update(GiftOrderModel)
        .where(
            GiftOrderModel.id == order.id,
            GiftOrderModel.status == "no_address",
            GiftOrderModel.payment_status == payment_status,
            or_(
                GiftOrderModel.shipping_address.is_(None),
                GiftOrderModel.shipping_address == "",
            ),
        )
        .values(**values)
    )
    db.commit()
    if result.rowcount == 0:
        db.refresh(order)
        return AddressRequestPublicResponse(
            recipient_name=order.recipient_name,
            gift_id=order.gift_id,
            note=order.note,
            already_submitted=True,
        )

    db.refresh(order)

    if payment_status == "owed":
        order = queue_owed_order_for_fulfillment(order, db)
        record_address_outcome(order, "submit", channel, db)
        _clear_address_request_token(order)
        db.add(order)
        db.commit()
        db.refresh(order)
        return AddressRequestPublicResponse(
            recipient_name=order.recipient_name,
            gift_id=order.gift_id,
            note=order.note,
            already_submitted=True,
        )

    try:
        # Capture the held payment now that we have a ship-to address.
        order = capture_authorized_order(order, db)
    except HTTPException:
        # Keep the link usable if capture fails (e.g. expired auth hold).
        apply_shipping_address(order, empty_shipping_address_values())
        db.add(order)
        db.commit()
        raise

    # One-time link: clear token/code after successful capture so PII is not re-fetchable.
    # Buyer receipt is sent from mark_order_paid (via capture_authorized_order).
    record_address_outcome(order, "submit", channel, db)
    _clear_address_request_token(order)
    db.add(order)
    db.commit()
    db.refresh(order)

    return AddressRequestPublicResponse(
        recipient_name=order.recipient_name,
        gift_id=order.gift_id,
        note=order.note,
        already_submitted=True,
    )


def _decline_gift_order(
    order: GiftOrderModel, db: Session, *, channel: str = "link"
) -> AddressRequestPublicResponse:
    if order.status != "no_address" or order.shipping_address:
        return AddressRequestPublicResponse(
            recipient_name=order.recipient_name,
            gift_id=order.gift_id,
            note=order.note,
            already_submitted=True,
        )
    close_checkout_before_cancel(order, db)
    if order.payment_status == "authorized":
        cancel_payment_authorization(order)

    order.payment_status = "canceled"
    order.status = "canceled"
    record_address_outcome(order, "decline", channel, db)
    _clear_address_request_token(order)
    db.add(order)
    db.commit()
    db.refresh(order)

    owner = db.get(UserModel, order.owner_user_id)
    if owner:
        send_orderer_gift_declined(
            order_id=order.id,
            orderer_email=owner.email,
            recipient_name=order.recipient_name,
            order_url=_order_detail_url(order.id),
        )

    return AddressRequestPublicResponse(
        recipient_name=order.recipient_name,
        gift_id=order.gift_id,
        note=order.note,
        already_submitted=True,
    )


def _enforce_address_open_rate_limit(request: Request, order_id: int) -> None:
    limiter.check(
        f"address-open:order:{order_id}",
        limit=30,
        window_seconds=600,
    )
    limiter.check(
        f"address-open:ip:{client_ip(request)}",
        limit=120,
        window_seconds=600,
    )


@app.get("/dashboard/analytics", response_model=AnalyticsSummaryResponse)
def get_dashboard_analytics(
    days: int | None = Query(default=None),
    scope: str | None = Query(default=None),
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AnalyticsSummaryResponse:
    """Return analytics for the signed-in account's own gifts only."""
    if days is not None and days not in {7, 30}:
        raise HTTPException(status_code=400, detail="days must be 7, 30, or omitted.")
    if scope == "all":
        raise HTTPException(
            status_code=403,
            detail="Analytics are limited to your own gifts.",
        )
    if scope not in {None, "mine"}:
        raise HTTPException(status_code=400, detail="scope must be mine or omitted.")
    summary = summarize_analytics(
        db,
        owner_user_id=current_user.id,
        days=days,
        include_names=True,
    )
    return AnalyticsSummaryResponse(
        scope="mine",
        can_view_all=False,
        **summary,
    )


@app.get("/public/address-requests/{token}", response_model=AddressRequestPublicResponse)
def get_address_request(token: str, db: Session = Depends(get_db)) -> AddressRequestPublicResponse:
    order = _get_order_by_address_token(token, db)
    return _public_address_response(order)


@app.post("/public/address-requests/{token}/opened", status_code=204)
def record_address_request_open(
    token: str,
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    """Record that the recipient opened the address form. Stores no device data."""
    order = _get_order_by_address_token(token, db)
    _enforce_address_open_rate_limit(request, order.id)
    record_address_open(order, "link", db)
    return Response(status_code=204)


@app.post("/public/address-requests/{token}", response_model=AddressRequestPublicResponse)
def submit_address_request(
    token: str,
    payload: AddressSubmitRequest,
    db: Session = Depends(get_db),
) -> AddressRequestPublicResponse:
    order = _get_order_by_address_token(token, db)
    return _submit_shipping_for_order(order, payload, db, channel="link")


@app.post("/public/address-requests/{token}/decline", response_model=AddressRequestPublicResponse)
def decline_address_request(token: str, db: Session = Depends(get_db)) -> AddressRequestPublicResponse:
    order = _get_order_by_address_token(token, db)
    return _decline_gift_order(order, db, channel="link")


@app.get("/public/redeem/{code}", response_model=AddressRequestPublicResponse)
def get_redeem_request(code: str, db: Session = Depends(get_db)) -> AddressRequestPublicResponse:
    order = _get_order_by_redeem_code(code, db)
    return _public_address_response(order)


@app.post("/public/redeem/{code}/opened", status_code=204)
def record_redeem_open(
    code: str,
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    """Record that the recipient opened the gift via redeem code. Stores no device data."""
    order = _get_order_by_redeem_code(code, db)
    _enforce_address_open_rate_limit(request, order.id)
    record_address_open(order, "redeem", db)
    return Response(status_code=204)


@app.post("/public/redeem/{code}", response_model=AddressRequestPublicResponse)
def submit_redeem_request(
    code: str,
    payload: AddressSubmitRequest,
    db: Session = Depends(get_db),
) -> AddressRequestPublicResponse:
    order = _get_order_by_redeem_code(code, db)
    return _submit_shipping_for_order(order, payload, db, channel="redeem")


@app.post("/public/redeem/{code}/decline", response_model=AddressRequestPublicResponse)
def decline_redeem_request(code: str, db: Session = Depends(get_db)) -> AddressRequestPublicResponse:
    order = _get_order_by_redeem_code(code, db)
    return _decline_gift_order(order, db, channel="redeem")


@app.post("/gift-orders/{order_id}/checkout", response_model=StripeCheckoutResponse)
def checkout_gift_order(
    order_id: int,
    request: Request,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StripeCheckoutResponse:
    _enforce_order_create_rate_limit(request, current_user)
    order = db.get(GiftOrderModel, order_id)
    if not order or order.owner_user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Gift order not found.")

    checkout_url = create_checkout_session_for_order(
        order,
        current_user,
        db,
        origin=request.headers.get("origin"),
    )
    return StripeCheckoutResponse(checkout_url=checkout_url)


@app.get("/gift-orders", response_model=list[GiftOrderResponse])
def list_gift_orders(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[GiftOrderResponse]:
    records = db.scalars(
        select(GiftOrderModel)
        .where(GiftOrderModel.owner_user_id == current_user.id)
        .order_by(GiftOrderModel.requested_at.desc())
    ).all()
    return [
        _gift_order_response(record, include_analytics=True)
        for record in records
    ]


@app.get("/gift-orders/expired-holds", response_model=list[GiftOrderResponse])
def list_expired_hold_orders(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[GiftOrderResponse]:
    records = list_expired_address_holds(current_user.id, db)
    return [
        _gift_order_response(record, include_analytics=True)
        for record in records
    ]


@app.post("/gift-orders/{order_id}/resend-address", response_model=GiftOrderCreateResponse)
def resend_gift_order_address(
    order_id: int,
    request: Request,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> GiftOrderCreateResponse:
    _enforce_order_create_rate_limit(request, current_user)
    order, checkout_url = resend_address_request(
        order_id,
        current_user,
        db,
        origin=request.headers.get("origin"),
    )
    return GiftOrderCreateResponse(
        **_gift_order_response(
            order, include_analytics=True
        ).model_dump(),
        checkout_url=checkout_url,
    )


@app.get("/gift-orders/{order_id}", response_model=GiftOrderResponse)
def get_gift_order(
    order_id: int,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> GiftOrderResponse:
    order = db.get(GiftOrderModel, order_id)
    if not order or order.owner_user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Gift order not found.")
    order = sync_order_payment_from_stripe(order, db)
    return _gift_order_response(order, include_analytics=True)


@app.get("/admin/gift-orders", response_model=list[AdminGiftOrderResponse])
def admin_list_gift_orders(
    status: str | None = None,
    _admin: UserModel = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> list[AdminGiftOrderResponse]:
    query = select(GiftOrderModel).order_by(GiftOrderModel.requested_at.desc())
    if status and status != "all":
        query = query.where(GiftOrderModel.status == status)
    records = db.scalars(query).all()

    responses: list[AdminGiftOrderResponse] = []
    for order in records:
        owner = db.get(UserModel, order.owner_user_id)
        prospect = db.get(ProspectModel, order.prospect_id)
        responses.append(
            _admin_gift_order_response(
                order,
                owner,
                prospect,
                include_analytics=order.owner_user_id == _admin.id,
            )
        )
    return responses


@app.get("/admin/gift-orders/{order_id}", response_model=AdminGiftOrderResponse)
def admin_get_gift_order(
    order_id: int,
    _admin: UserModel = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> AdminGiftOrderResponse:
    order = db.get(GiftOrderModel, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Gift order not found.")
    owner = db.get(UserModel, order.owner_user_id)
    prospect = db.get(ProspectModel, order.prospect_id)
    return _admin_gift_order_response(
        order,
        owner,
        prospect,
        include_analytics=order.owner_user_id == _admin.id,
    )


def _admin_shipping_provided(payload: AdminOrderUpdateRequest) -> bool:
    return bool(payload.model_fields_set & _ADMIN_SHIPPING_FIELDS)


def _admin_apply_shipping_address(
    order: GiftOrderModel,
    payload: AdminOrderUpdateRequest,
    db: Session,
) -> GiftOrderModel:
    """Set or correct ship-to. Capture / queue when the order was waiting on address."""
    if order.status == "canceled":
        raise HTTPException(
            status_code=400,
            detail="Cannot set shipping address on a canceled order.",
        )

    values = shipping_address_values(
        parts=parts_from_shipping_payload(payload),
        blob=payload.shipping_address,
    )
    if not (values.get("shipping_address") or "").strip():
        raise HTTPException(status_code=400, detail=MISSING_ADDRESS_MESSAGE)

    was_waiting = order.status == "no_address" and not (order.shipping_address or "").strip()
    payment_status = order.payment_status
    apply_shipping_address(order, values)
    db.add(order)
    db.commit()
    db.refresh(order)

    if not was_waiting:
        return order

    if payment_status == "owed":
        order = queue_owed_order_for_fulfillment(order, db)
        _clear_address_request_token(order)
        db.add(order)
        db.commit()
        db.refresh(order)
        return order

    if payment_status == "authorized":
        try:
            order = capture_authorized_order(order, db)
        except HTTPException:
            apply_shipping_address(order, empty_shipping_address_values())
            order.status = "no_address"
            db.add(order)
            db.commit()
            raise
        _clear_address_request_token(order)
        db.add(order)
        db.commit()
        db.refresh(order)
        return order

    if payment_status == "pending":
        order.status = "pending_payment"
        _clear_address_request_token(order)
        db.add(order)
        db.commit()
        db.refresh(order)
    return order


@app.patch("/admin/gift-orders/{order_id}", response_model=AdminGiftOrderResponse)
def admin_update_gift_order(
    order_id: int,
    payload: AdminOrderUpdateRequest,
    _admin: UserModel = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> AdminGiftOrderResponse:
    order = db.get(GiftOrderModel, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Gift order not found.")

    previous_status = order.status

    # Address first so admin can add ship-to and advance status in one save.
    if _admin_shipping_provided(payload):
        order = _admin_apply_shipping_address(order, payload, db)

    if payload.status is not None:
        # Unpaid orders stay in pre-pay statuses (or can be canceled). Paid
        # orders — and monthly owed orders — move through fulfillment statuses.
        unpaid_allowed = {"no_address", "pending_payment", "canceled"}
        fulfillment_ok = order.payment_status in {"paid", "owed"}
        if not fulfillment_ok and payload.status not in unpaid_allowed:
            raise HTTPException(
                status_code=400,
                detail="Order must be paid before it can move through fulfillment.",
            )
        if fulfillment_ok and payload.status in {"no_address", "pending_payment"}:
            raise HTTPException(
                status_code=400,
                detail="Paid or monthly owed orders cannot return to a pre-payment status.",
            )
        if payload.status == "canceled":
            close_checkout_before_cancel(order, db)
        if payload.status == "canceled" and order.payment_status == "authorized":
            cancel_payment_authorization(order)
            order.payment_status = "canceled"
            _clear_address_request_token(order)
        order.status = payload.status
    # Use fields_set so blank strings (stripped to None) still clear the column.
    if "tracking_number" in payload.model_fields_set:
        order.tracking_number = payload.tracking_number
    if "admin_notes" in payload.model_fields_set:
        order.admin_notes = payload.admin_notes

    db.add(order)
    db.commit()
    db.refresh(order)

    owner = db.get(UserModel, order.owner_user_id)
    prospect = db.get(ProspectModel, order.prospect_id)
    if owner is not None:
        notify_seller_status_change(
            previous_status=previous_status,
            new_status=order.status,
            order_id=order.id,
            seller_email=owner.email,
            recipient_name=order.recipient_name,
            gift_label=_gift_label(order.gift_id),
            tracking_number=order.tracking_number,
            order_url=_order_detail_url(order.id),
        )
    return _admin_gift_order_response(
        order,
        owner,
        prospect,
        include_analytics=order.owner_user_id == _admin.id,
    )


def _integration_response(
    row: IntegrationConnectionModel,
    *,
    fallback_gift_id: str | None = None,
) -> IntegrationConnectionResponse:
    recipes = effective_stage_recipes(row, fallback_gift_id=fallback_gift_id)
    return IntegrationConnectionResponse(
        id=row.id,
        provider=row.provider,
        enabled=row.enabled,
        trigger_stage_name=row.trigger_stage_name,
        stage_recipes=[StageRecipeItem.model_validate(item) for item in recipes],
        external_org_id=row.external_org_id,
        instance_url=row.instance_url,
        last_polled_at=row.last_polled_at,
        token_status=row.token_status or "ok",
        token_error_at=row.token_error_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _require_registered_user(user: UserModel) -> None:
    if user.role == "guest":
        raise HTTPException(
            status_code=403,
            detail="Integrations are not available for guest accounts.",
        )


def _integration_event_response(
    event: CrmReminderEventModel, prospect_name: str | None = None
) -> IntegrationEventResponse:
    return IntegrationEventResponse(
        id=event.id,
        connection_id=event.connection_id,
        provider=event.provider,
        external_event_key=event.external_event_key,
        stage_name=event.stage_name,
        status=event.status,
        prospect_id=event.prospect_id,
        prospect_name=prospect_name,
        created_at=event.created_at,
        retryable=event_is_retryable(event.status),
    )


@app.get("/integrations", response_model=list[IntegrationConnectionResponse])
def list_integrations(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[IntegrationConnectionResponse]:
    _require_registered_user(current_user)
    rows = db.scalars(
        select(IntegrationConnectionModel).where(
            IntegrationConnectionModel.owner_user_id == current_user.id
        )
    ).all()
    return [
        _integration_response(row, fallback_gift_id=current_user.auto_order_gift_id)
        for row in rows
    ]


@app.get("/integrations/events", response_model=list[IntegrationEventResponse])
def list_integration_events(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
    retryable: bool = False,
    limit: int = Query(default=20, ge=1, le=50),
) -> list[IntegrationEventResponse]:
    """Last N CRM journal events (stage hits + token expiry). Supports retryable filter."""
    _require_registered_user(current_user)
    rows = list_crm_reminder_events(
        db,
        owner_user_id=current_user.id,
        retryable_only=retryable,
        limit=limit,
    )
    prospect_ids = {event.prospect_id for event in rows if event.prospect_id}
    names: dict[int, str] = {}
    if prospect_ids:
        names = {
            prospect.id: prospect.name
            for prospect in db.scalars(
                select(ProspectModel).where(ProspectModel.id.in_(prospect_ids))
            ).all()
        }
    return [
        _integration_event_response(event, names.get(event.prospect_id) if event.prospect_id else None)
        for event in rows
    ]


@app.post("/integrations/events/{event_id}/retry")
def retry_integration_event(
    event_id: int,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_registered_user(current_user)
    event = db.get(CrmReminderEventModel, event_id)
    if not event or event.owner_user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Integration event not found.")
    return retry_failed_auto_order(db, event=event)


@app.get("/integrations/salesforce/connect", response_model=SalesforceConnectResponse)
def salesforce_connect(
    current_user: UserModel = Depends(get_current_user),
) -> SalesforceConnectResponse:
    _require_registered_user(current_user)
    if not sf.salesforce_configured():
        raise HTTPException(
            status_code=503,
            detail=(
                "Salesforce is not configured. "
                "Set SALESFORCE_CLIENT_ID and SALESFORCE_CLIENT_SECRET."
            ),
        )
    return SalesforceConnectResponse(authorize_url=sf.build_authorize_url(current_user.id))


@app.get("/integrations/salesforce/callback")
def salesforce_oauth_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
    db: Session = Depends(get_db),
):
    from urllib.parse import quote

    web = settings.web_base_url.rstrip("/")
    if error:
        detail = quote(error_description or error, safe="")
        return RedirectResponse(f"{web}/integrations?error={detail}")
    if not code or not state:
        return RedirectResponse(f"{web}/integrations?error=missing_oauth_params")
    verified = sf.verify_oauth_state(state)
    if verified is None:
        return RedirectResponse(f"{web}/integrations?error=invalid_oauth_state")
    user_id, code_verifier = verified
    try:
        tokens = sf.exchange_code_for_tokens(code, code_verifier=code_verifier)
        sf.upsert_connection_from_oauth(db, user_id=user_id, token_payload=tokens)
    except Exception:
        return RedirectResponse(f"{web}/integrations?error=oauth_exchange_failed")
    return RedirectResponse(f"{web}/integrations?connected=salesforce")


@app.patch("/integrations/{connection_id}", response_model=IntegrationConnectionResponse)
def update_integration(
    connection_id: int,
    payload: IntegrationUpdateRequest,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> IntegrationConnectionResponse:
    _require_registered_user(current_user)
    row = db.get(IntegrationConnectionModel, connection_id)
    if not row or row.owner_user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Integration not found.")
    if payload.stage_recipes is not None:
        row.stage_recipes = [recipe.model_dump() for recipe in payload.stage_recipes]
        row.trigger_stage_name = payload.stage_recipes[0].stage_name
    elif payload.trigger_stage_name is not None:
        row.trigger_stage_name = payload.trigger_stage_name
        stored = parse_stored_recipes(row.stage_recipes)
        if stored:
            stored[0]["stage_name"] = payload.trigger_stage_name
            row.stage_recipes = stored
    if payload.enabled is not None:
        row.enabled = payload.enabled
    row.updated_at = datetime.now(UTC)
    db.commit()
    db.refresh(row)
    return _integration_response(row, fallback_gift_id=current_user.auto_order_gift_id)


@app.delete("/integrations/{connection_id}", response_model=IntegrationConnectionResponse)
def disconnect_integration(
    connection_id: int,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> IntegrationConnectionResponse:
    _require_registered_user(current_user)
    row = db.get(IntegrationConnectionModel, connection_id)
    if not row or row.owner_user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Integration not found.")
    response = _integration_response(row, fallback_gift_id=current_user.auto_order_gift_id)
    db.delete(row)
    db.commit()
    return response


@app.post("/integrations/salesforce/events")
def salesforce_stage_event(
    payload: SalesforceEventRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    """Immediate intake for Demo Completed (or configured stage) from Salesforce Flow."""
    auth = request.headers.get("Authorization", "")
    bearer = auth.removeprefix("Bearer ").strip() if auth.lower().startswith("bearer ") else ""
    secret = request.headers.get("X-Webhook-Secret") or bearer
    if not sf.verify_webhook_secret(secret or None):
        raise HTTPException(status_code=401, detail="Invalid webhook secret.")

    connection: IntegrationConnectionModel | None = None
    if payload.connection_id is not None:
        connection = db.get(IntegrationConnectionModel, payload.connection_id)
    elif payload.org_id:
        connection = db.scalar(
            select(IntegrationConnectionModel).where(
                IntegrationConnectionModel.provider == PROVIDER_SALESFORCE,
                IntegrationConnectionModel.external_org_id == payload.org_id,
                IntegrationConnectionModel.enabled.is_(True),
            )
        )
    else:
        connection = db.scalar(
            select(IntegrationConnectionModel).where(
                IntegrationConnectionModel.provider == PROVIDER_SALESFORCE,
                IntegrationConnectionModel.enabled.is_(True),
            )
        )

    if not connection or connection.provider != PROVIDER_SALESFORCE:
        raise HTTPException(status_code=404, detail="Salesforce connection not found.")

    return process_stage_completed_reminder(
        db,
        connection=connection,
        opportunity_id=payload.opportunity_id,
        stage_name=payload.stage_name,
        contact_name=payload.contact_name,
        contact_email=str(payload.contact_email),
        cookie_note=payload.cookie_note,
        cookie_company=payload.cookie_company,
        cookie_street=payload.cookie_street,
        cookie_street2=payload.cookie_street2,
        cookie_city=payload.cookie_city,
        cookie_state=payload.cookie_state,
        cookie_postal_code=payload.cookie_postal_code,
        cookie_country=payload.cookie_country,
        cookie_address=payload.cookie_address,
    )


@app.post("/integrations/salesforce/sync")
def salesforce_sync(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Poll Salesforce for recent Demo Completed opportunities (near-immediate fallback)."""
    _require_registered_user(current_user)
    connection = db.scalar(
        select(IntegrationConnectionModel).where(
            IntegrationConnectionModel.owner_user_id == current_user.id,
            IntegrationConnectionModel.provider == PROVIDER_SALESFORCE,
        )
    )
    if not connection:
        raise HTTPException(status_code=404, detail="Salesforce is not connected.")
    if not connection.enabled:
        raise HTTPException(status_code=400, detail="Salesforce connection is disabled.")
    try:
        results = sf.poll_demo_completed(connection, db)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Salesforce sync failed: {exc}") from exc
    return {"results": results, "count": len(results)}


@app.post("/integrations/salesforce/check-setup", response_model=IntegrationCheckSetupResponse)
def salesforce_check_setup(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> IntegrationCheckSetupResponse:
    """Inspect Salesforce Opportunity metadata for Cookie_* fields and the trigger stage."""
    _require_registered_user(current_user)
    if not sf.salesforce_configured():
        raise HTTPException(
            status_code=503,
            detail=(
                "Salesforce is not configured. "
                "Set SALESFORCE_CLIENT_ID and SALESFORCE_CLIENT_SECRET."
            ),
        )
    connection = db.scalar(
        select(IntegrationConnectionModel).where(
            IntegrationConnectionModel.owner_user_id == current_user.id,
            IntegrationConnectionModel.provider == PROVIDER_SALESFORCE,
        )
    )
    if not connection:
        raise HTTPException(status_code=404, detail="Salesforce is not connected.")
    if not connection.access_token_encrypted:
        raise HTTPException(status_code=401, detail="Salesforce connection has no access token.")
    try:
        report = sf.check_setup(connection, db)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Salesforce setup check failed: {exc}") from exc
    return IntegrationCheckSetupResponse(**report)


@app.get("/integrations/hubspot/connect", response_model=HubSpotConnectResponse)
def hubspot_connect(
    current_user: UserModel = Depends(get_current_user),
) -> HubSpotConnectResponse:
    _require_registered_user(current_user)
    if not hs.hubspot_configured():
        raise HTTPException(
            status_code=503,
            detail=(
                "HubSpot is not configured. "
                "Set HUBSPOT_CLIENT_ID and HUBSPOT_CLIENT_SECRET."
            ),
        )
    return HubSpotConnectResponse(authorize_url=hs.build_authorize_url(current_user.id))


@app.get("/integrations/hubspot/callback")
def hubspot_oauth_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
    db: Session = Depends(get_db),
):
    from urllib.parse import quote

    web = settings.web_base_url.rstrip("/")
    if error:
        detail = quote(error_description or error, safe="")
        return RedirectResponse(f"{web}/integrations?error={detail}")
    if not code or not state:
        return RedirectResponse(f"{web}/integrations?error=missing_oauth_params")
    user_id = hs.verify_oauth_state(state)
    if user_id is None:
        return RedirectResponse(f"{web}/integrations?error=invalid_oauth_state")
    try:
        tokens = hs.exchange_code_for_tokens(code)
        hs.upsert_connection_from_oauth(db, user_id=user_id, token_payload=tokens)
    except Exception:
        return RedirectResponse(f"{web}/integrations?error=oauth_exchange_failed")
    return RedirectResponse(f"{web}/integrations?connected=hubspot")


@app.post("/integrations/hubspot/events")
def hubspot_stage_event(
    payload: HubSpotEventRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    """Immediate intake for Demo Completed (or configured stage) from HubSpot workflow."""
    auth = request.headers.get("Authorization", "")
    bearer = auth.removeprefix("Bearer ").strip() if auth.lower().startswith("bearer ") else ""
    secret = request.headers.get("X-Webhook-Secret") or bearer
    if not hs.verify_webhook_secret(secret or None):
        raise HTTPException(status_code=401, detail="Invalid webhook secret.")

    connection: IntegrationConnectionModel | None = None
    if payload.connection_id is not None:
        connection = db.get(IntegrationConnectionModel, payload.connection_id)
    elif payload.portal_id:
        connection = db.scalar(
            select(IntegrationConnectionModel).where(
                IntegrationConnectionModel.provider == PROVIDER_HUBSPOT,
                IntegrationConnectionModel.external_org_id == payload.portal_id,
                IntegrationConnectionModel.enabled.is_(True),
            )
        )
    else:
        connection = db.scalar(
            select(IntegrationConnectionModel).where(
                IntegrationConnectionModel.provider == PROVIDER_HUBSPOT,
                IntegrationConnectionModel.enabled.is_(True),
            )
        )

    if not connection or connection.provider != PROVIDER_HUBSPOT:
        raise HTTPException(status_code=404, detail="HubSpot connection not found.")

    return process_stage_completed_reminder(
        db,
        connection=connection,
        opportunity_id=payload.deal_id,
        stage_name=payload.stage_name,
        contact_name=payload.contact_name,
        contact_email=str(payload.contact_email),
        cookie_note=payload.cookie_note,
        cookie_company=payload.cookie_company,
        cookie_street=payload.cookie_street,
        cookie_street2=payload.cookie_street2,
        cookie_city=payload.cookie_city,
        cookie_state=payload.cookie_state,
        cookie_postal_code=payload.cookie_postal_code,
        cookie_country=payload.cookie_country,
        cookie_address=payload.cookie_address,
    )


@app.post("/integrations/hubspot/sync")
def hubspot_sync(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Poll HubSpot for recent Demo Completed deals (near-immediate fallback)."""
    _require_registered_user(current_user)
    connection = db.scalar(
        select(IntegrationConnectionModel).where(
            IntegrationConnectionModel.owner_user_id == current_user.id,
            IntegrationConnectionModel.provider == PROVIDER_HUBSPOT,
        )
    )
    if not connection:
        raise HTTPException(status_code=404, detail="HubSpot is not connected.")
    if not connection.enabled:
        raise HTTPException(status_code=400, detail="HubSpot connection is disabled.")
    try:
        results = hs.poll_demo_completed(connection, db)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"HubSpot sync failed: {exc}") from exc
    return {"results": results, "count": len(results)}


@app.post("/integrations/hubspot/check-setup", response_model=IntegrationCheckSetupResponse)
def hubspot_check_setup(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> IntegrationCheckSetupResponse:
    """Inspect HubSpot deal metadata for cookie_* properties and the trigger stage."""
    _require_registered_user(current_user)
    if not hs.hubspot_configured():
        raise HTTPException(
            status_code=503,
            detail=(
                "HubSpot is not configured. "
                "Set HUBSPOT_CLIENT_ID and HUBSPOT_CLIENT_SECRET."
            ),
        )
    connection = db.scalar(
        select(IntegrationConnectionModel).where(
            IntegrationConnectionModel.owner_user_id == current_user.id,
            IntegrationConnectionModel.provider == PROVIDER_HUBSPOT,
        )
    )
    if not connection:
        raise HTTPException(status_code=404, detail="HubSpot is not connected.")
    if not connection.access_token_encrypted:
        raise HTTPException(status_code=401, detail="HubSpot connection has no access token.")
    try:
        report = hs.check_setup(connection, db)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"HubSpot setup check failed: {exc}") from exc
    return IntegrationCheckSetupResponse(**report)


@app.post("/oauth/mcp/consent/check", response_model=ConsentCheckResponse)
def oauth_mcp_consent_check(
    payload: ConsentCheckRequest,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ConsentCheckResponse:
    """Verify who is asking before the consent page offers Allow or Deny."""
    return check_consent_client(payload, current_user, db)


@app.post("/oauth/mcp/consent", response_model=ConsentResponse)
def oauth_mcp_consent(
    payload: ConsentRequest,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ConsentResponse:
    """Mint an auth code after the seller allows Connect on www (session cookie)."""
    return mint_consent_redirect(payload, current_user, db)


@app.get("/mcp/connections", response_model=list[McpConnectionRow])
def list_mcp_connections(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[McpConnectionRow]:
    return connections_list(current_user, db)


@app.delete("/mcp/connections/{token_id}", status_code=204)
def disconnect_mcp_connection(
    token_id: int,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    mcp_revoke_grant(db=db, user=current_user, token_id=token_id)
