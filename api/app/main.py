from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import compare_digest, token_urlsafe
import logging
import re

logger = logging.getLogger(__name__)

import bcrypt
from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, RedirectResponse
from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator
import stripe
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from .address_requests import (
    expire_address_request,
    list_expired_address_requests,
)
from .api_keys import (
    authenticate_api_key,
    create_api_key,
    list_api_keys,
    revoke_api_key,
)
from .auth_email import send_email_verification
from .charges import (
    announce_ready,
    announce_ready_gifts,
    approval_details,
    cancel_unpaid_gift,
    change_card,
    charge_gift,
    check_approval,
    payment_succeeded_at_stripe,
    unfinished_gifts,
    waits_for_approval,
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
from .cards import (
    SAVE_CARD_AGREEMENT,
    card_form_failed,
    card_label,
    card_removed_at_stripe,
    card_updated_at_stripe,
    confirm_card,
    count_gifts_needing,
    remove_card,
    save_card,
    saved_card,
    start_card_setup,
)
from .models import (
    ApiKeyModel,
    CrmReminderEventModel,
    GiftOrderModel,
    IntegrationConnectionModel,
    NoteTemplateModel,
    OrderPlacementModel,
    PaymentCardModel,
    ProspectModel,
    UserModel,
)
from .fulfillment import notify_seller_status_change
from .jobs.address_request_followups import send_due_address_request_followups
from .jobs.notify_dead_letters import retry_notify_dead_letters
from .jobs.payments import run_payment_housekeeping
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
from .placements import (
    agreement_card_name,
    change_card_agreement,
    can_use_promo_code,
    get_owned_order,
    order_gifts,
    order_review_url,
    place_order,
    place_order_agreement,
    quote_order,
    receive_address,
    review_url,
    send_address_requests,
    set_promo_code,
    start_order,
)
from .stripe_payments import (
    AUTO_ORDER_GIFT_IDS,
    _gift_label,
    alert_late_checkout_payment,
    ensure_stripe_webhook_configured,
    list_gift_prices,
)


# bcrypt only uses the first 72 bytes of a password and modern versions raise
# ValueError instead of silently truncating, so we truncate here before hashing
# and verifying. Existing `$2b$` hashes produced by passlib remain compatible.
_BCRYPT_MAX_PASSWORD_BYTES = 72


def _password_bytes(password: str) -> bytes:
    return password.encode("utf-8")[:_BCRYPT_MAX_PASSWORD_BYTES]


def hash_password(password: str) -> str:
    return bcrypt.hashpw(_password_bytes(password), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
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
    needs_you: list[DashboardAttentionItem]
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
    expired_address_requests: int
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
    # When true, collect shipping from the recipient via email link and/or
    # redeem code. Guests cannot use this.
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
    # Locked when the order is placed; empty until then.
    price_cents: int | None = None
    currency: str | None = None
    # When and how it was charged; empty until our team sends it.
    paid_at: datetime | None = None
    charged_card: str | None = None
    # declined | approval | removed, while the seller has to fix their card.
    card_problem: str | None = None
    # Where the seller finishes this order, when it needs them.
    review_url: str | None = None


class GiftOrderImportRowError(BaseModel):
    row: int
    message: str


class GiftOrderImportResponse(BaseModel):
    created: list[GiftOrderResponse]
    # One page to place every order in the file.
    review_url: str
    errors: list[GiftOrderImportRowError] = []


class BillingPrefsUpdateRequest(BaseModel):
    auto_order_enabled: bool | None = None
    auto_order_gift_id: str | None = None

    @field_validator("auto_order_gift_id")
    @classmethod
    def _valid_auto_order_gift(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if normalized not in AUTO_ORDER_GIFT_IDS:
            raise ValueError("auto_order_gift_id must be 'cookies-4' or 'cookies-12'")
        return normalized


class SavedCardResponse(BaseModel):
    label: str | None = None
    # Gifts already ordered with this card and not charged yet.
    gifts_waiting: int = 0


class ReviewGift(BaseModel):
    id: int
    gift_id: str
    recipient_name: str
    recipient_email: str | None = None
    # Empty when we ask the recipient for it.
    shipping_address: str | None = None
    note: str
    status: str
    # Before any promo code while it's a draft; after, what we charge.
    price_cents: int
    needs_approval: bool = False


class ReviewResponse(BaseModel):
    # draft | needs_card (placed, but a charge didn't go through) | placed | canceled
    state: str
    gifts: list[ReviewGift]
    total_cents: int
    currency: str
    can_use_promo_code: bool = False
    # A code taken off the total, or why the one they entered isn't.
    promo_code: str | None = None
    discount_cents: int = 0
    promo_problem: str | None = None
    # The seller's saved card or, once placed, the one that will be charged.
    card_label: str | None = None
    can_save_card: bool
    # What the seller agrees to, for the saved card and for one they type in.
    saved_card_agreement: str | None = None
    new_card_agreement: str | None = None


class PlaceOrderRequest(BaseModel):
    # The total the seller saw; the order isn't placed if it changed.
    total_cents: int = Field(ge=0)
    # The wording they saw, which names the card. Refused if it's no longer true.
    agreement: str = Field(max_length=2000)
    # A finished card form. Leave out to use the saved card.
    setup_intent_id: str | None = Field(default=None, min_length=1, max_length=255)
    save_card: bool = False


class PromoCodeRequest(BaseModel):
    # Empty takes the code off.
    code: str = Field(max_length=64)


class ChangeCardRequest(BaseModel):
    agreement: str = Field(max_length=2000)
    # A finished card form. Leave out to use the saved card.
    setup_intent_id: str | None = Field(default=None, min_length=1, max_length=255)
    save_card: bool = False


class ApprovalResponse(BaseModel):
    client_secret: str
    payment_method_id: str
    publishable_key: str


class CardSetupResponse(BaseModel):
    client_secret: str
    publishable_key: str
    save_card_agreement: str = SAVE_CARD_AGREEMENT


class SaveCardRequest(BaseModel):
    setup_intent_id: str = Field(min_length=1, max_length=255)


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
        pattern="^(draft|no_address|ready|queued|ordered|shipped|delivered|canceled)$",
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
    # Guests can't be emailed.
    owner_is_guest: bool = False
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


def _normalize_redeem_code(raw: str) -> str:
    return re.sub(r"\s+", "", (raw or "").strip()).upper()


def _clear_address_request_token(order: GiftOrderModel) -> None:
    order.address_request_token = None
    order.address_request_expires_at = None
    order.redeem_code = None


def _address_request_is_expired(order: GiftOrderModel) -> bool:
    expires = order.address_request_expires_at
    if expires is None:
        # Legacy rows without an expiry never expire.
        return False
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    return expires <= datetime.now(UTC)


def _get_order_by_address_token(token: str, db: Session) -> GiftOrderModel:
    order = db.scalar(
        select(GiftOrderModel).where(GiftOrderModel.address_request_token == token)
    )
    if not order:
        raise HTTPException(status_code=404, detail="This address link is invalid or has expired.")
    if _address_request_is_expired(order):
        expire_address_request(order, db)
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
        expire_address_request(order, db)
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
        price_cents=order.price_cents,
        currency=order.currency,
        paid_at=order.paid_at,
        charged_card=order.charged_card if order.paid_at else None,
        card_problem=order.card_problem if order.status == "needs_card" else None,
        review_url=review_url(order),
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
        price_cents=order.price_cents,
        currency=order.currency,
        paid_at=order.paid_at,
        charged_card=order.charged_card if order.paid_at else None,
        card_problem=order.card_problem if order.status == "needs_card" else None,
        review_url=review_url(order),
        owner_user_id=order.owner_user_id,
        owner_email=owner.email if owner else "",
        owner_name=owner.name if owner else None,
        owner_company=owner.company if owner else None,
        owner_is_guest=bool(owner and owner.role == "guest"),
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
    user = _sync_admin_role(user, db)
    _set_session_cookie(response, session.session_id, persistent=user.role != "guest")
    return user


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


def _order_source(request: Request) -> str:
    """Where an order was started, from how the request signed in."""
    method = getattr(request.state, "auth_method", None)
    return {"api_key": "api", "mcp": "claude"}.get(method, "web")


def get_browser_user(
    request: Request,
    current_user: UserModel = Depends(get_current_user),
) -> UserModel:
    """Cards and placing an order need the person themselves, not an API key."""
    if getattr(request.state, "auth_method", None) == "api_key":
        raise HTTPException(
            status_code=403,
            detail="This needs a signed-in browser session, not an API key.",
        )
    return current_user


def _enforce_card_setup_rate_limit(request: Request, user: UserModel) -> None:
    window = settings.rate_limit_card_setup_window_seconds
    limiter.check(
        f"card-setup:user:{user.id}", limit=settings.rate_limit_card_setup, window_seconds=window
    )
    limiter.check(
        f"card-setup:ip:{client_ip(request)}",
        limit=settings.rate_limit_card_setup_ip,
        window_seconds=window,
    )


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


@app.post("/internal/jobs/notify-dead-letters")
def run_notify_dead_letters(
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, int]:
    """Retry "Ready to fulfill" emails to the team that failed."""
    _require_cron_secret(request)
    return retry_notify_dead_letters(db)


@app.post("/internal/jobs/payments")
def run_payments_job(
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    """Payment housekeeping. Never starts a charge."""
    _require_cron_secret(request)
    return run_payment_housekeeping(db)


@app.get("/internal/jobs/notify-dead-letters")
def get_notify_dead_letters(
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    """"Ready to fulfill" emails that are waiting to be retried, or gave up."""
    _require_cron_secret(request)
    return list_ops_notify_dead_letters(db)


@app.get("/gifts", response_model=list[GiftCatalogItem])
def list_gifts() -> list[GiftCatalogItem]:
    return [GiftCatalogItem(**item) for item in list_gift_prices()]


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

    user = _sync_admin_role(user, db)
    previous_session_id = request.cookies.get(settings.session_cookie_name)
    # Switching from guest → registered account: drop empty guests only.
    previous = get_session(previous_session_id)
    if previous and previous.user_id != user.id:
        previous_user = db.get(UserModel, previous.user_id)
        _discard_empty_guest(previous_user, db)
    session = rotate_session(previous_session_id, user.id)
    _set_session_cookie(response, session.session_id, persistent=True)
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


INVALID_VERIFICATION_LINK = "This link is invalid. Please resend and try again."


@app.post("/auth/verify-email")
def verify_email(
    payload: VerifyEmailRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    token = (payload.token or "").strip()
    if not token:
        raise HTTPException(status_code=400, detail=INVALID_VERIFICATION_LINK)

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
        raise HTTPException(status_code=400, detail=INVALID_VERIFICATION_LINK)

    user.email_verified_at = now
    user.email_verification_token_hash = None
    user.email_verification_expires_at = None
    db.add(user)
    db.commit()
    db.refresh(user)

    user = _sync_admin_role(user, db)
    previous_session_id = request.cookies.get(settings.session_cookie_name)
    previous = get_session(previous_session_id)
    if previous and previous.user_id != user.id:
        previous_user = db.get(UserModel, previous.user_id)
        _discard_empty_guest(previous_user, db)
    session = rotate_session(previous_session_id, user.id)
    _set_session_cookie(response, session.session_id, persistent=True)
    return {"message": "Email verified."}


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
        "has_avatar": bool(user.avatar_data),
        "auto_order_enabled": bool(user.auto_order_enabled),
        "auto_order_gift_id": user.auto_order_gift_id,
        "crm_connected": False,
    }
    if db is not None:
        payload["crm_connected"] = _user_has_oauth_crm_connection(user.id, db)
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
    wants_auto = (
        payload.auto_order_enabled
        if payload.auto_order_enabled is not None
        else bool(current_user.auto_order_enabled)
    )

    if wants_auto and not oauth_crm:
        raise HTTPException(
            status_code=400,
            detail="Connect Salesforce or HubSpot before enabling auto-order.",
        )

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

    db.add(current_user)
    db.commit()
    db.refresh(current_user)
    return _me_response(current_user, db)


def _require_account_for_card(user: UserModel) -> None:
    if user.role == "guest":
        raise HTTPException(
            status_code=403, detail="Guest accounts can't save a card. Please create an account."
        )


@app.get("/auth/me/card", response_model=SavedCardResponse)
def get_my_card(
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> SavedCardResponse:
    card = saved_card(current_user, db)
    if card is None:
        return SavedCardResponse()
    return SavedCardResponse(label=card_label(card), gifts_waiting=count_gifts_needing(card, db))


@app.post("/auth/me/card/setup", response_model=CardSetupResponse)
def set_up_my_card(
    request: Request,
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> CardSetupResponse:
    """Open the card form. Makes no charge."""
    _require_account_for_card(current_user)
    _enforce_card_setup_rate_limit(request, current_user)
    return CardSetupResponse(**start_card_setup(current_user, db))


@app.put("/auth/me/card", response_model=SavedCardResponse)
def save_my_card(
    payload: SaveCardRequest,
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> SavedCardResponse:
    """Save the card from a finished form, replacing any saved one. Makes no charge."""
    _require_account_for_card(current_user)
    card = confirm_card(current_user, payload.setup_intent_id, db)
    save_card(card, source="profile", db=db)
    db.commit()
    return SavedCardResponse(label=card_label(card))


@app.delete("/auth/me/card", response_model=SavedCardResponse)
def delete_my_card(
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> SavedCardResponse:
    card = saved_card(current_user, db)
    if card:
        remove_card(card, db)
    return SavedCardResponse()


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

    event_type, payload_object = event["type"], event["data"]["object"]
    if event_type in {"checkout.session.completed", "checkout.session.async_payment_succeeded"}:
        alert_late_checkout_payment(payload_object)
    elif event_type == "setup_intent.setup_failed":
        card_form_failed(payload_object, db)
    elif event_type == "payment_method.detached":
        card_removed_at_stripe(payload_object, db)
    elif event_type in {"payment_method.automatically_updated", "payment_method.updated"}:
        card_updated_at_stripe(payload_object, db)
    elif event_type == "payment_intent.succeeded":
        payment_succeeded_at_stripe(payload_object, db)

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


@app.post("/gift-orders", response_model=GiftOrderResponse, status_code=201)
def create_gift_order(
    payload: GiftOrderCreateRequest,
    request: Request,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> GiftOrderResponse:
    """Create a draft gift. The seller places it at its ``review_url``."""
    _enforce_order_create_rate_limit(request, current_user)
    if not is_known_gift(payload.gift_id.strip()):
        raise HTTPException(status_code=400, detail="Unknown gift selection.")

    prospect = db.get(ProspectModel, payload.prospect_id)
    if not prospect or prospect.owner_user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Prospect not found.")

    if payload.request_recipient_address:
        if current_user.role == "guest":
            raise HTTPException(
                status_code=403,
                detail="Guest accounts cannot request a shipping address from the recipient.",
            )
        address_values = empty_shipping_address_values()
    else:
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
        recipient_email=(
            str(payload.recipient_email).strip().lower()
            if payload.request_recipient_address and payload.recipient_email
            else None
        ),
        note=payload.note.strip(),
        address_requested=payload.request_recipient_address,
    )
    start_order(current_user, [order], source=_order_source(request), db=db)
    db.commit()
    db.refresh(order)
    return _gift_order_response(order, include_analytics=True)


def _review_response(
    placement: OrderPlacementModel, user: UserModel, db: Session
) -> ReviewResponse:
    gifts = order_gifts(placement, db)
    drafts = [gift for gift in gifts if gift.status == "draft"]
    if placement.placed_at is None:
        state = "draft" if drafts else "canceled"
    else:
        state = "needs_card" if any(g.status == "needs_card" for g in gifts) else "placed"

    quote = quote_order(placement, drafts) if state == "draft" else None
    if quote:
        gifts, prices = quote.gifts, quote.list_prices
        total_cents, currency = quote.total_cents, quote.currency
    else:
        prices = [gift.price_cents or 0 for gift in gifts]
        total_cents = sum(prices)
        currency = next((gift.currency for gift in gifts if gift.currency), "usd")

    asks_for_card = state in {"draft", "needs_card"}
    if asks_for_card:
        card = saved_card(user, db)
    else:
        card = placement.card if placement.card and placement.card.removed_at is None else None

    def agreement(used_card: PaymentCardModel | None) -> str:
        name = agreement_card_name(used_card)
        if quote:
            return place_order_agreement(quote, name)
        return change_card_agreement(unfinished_gifts(placement, db), name)

    return ReviewResponse(
        state=state,
        gifts=[
            ReviewGift(
                id=gift.id,
                gift_id=gift.gift_id,
                recipient_name=gift.recipient_name,
                recipient_email=gift.recipient_email,
                shipping_address=gift.shipping_address,
                note=gift.note,
                status=gift.status,
                price_cents=price,
                needs_approval=waits_for_approval(gift),
            )
            for gift, price in zip(gifts, prices, strict=True)
        ],
        total_cents=total_cents,
        currency=currency,
        can_use_promo_code=bool(quote) and can_use_promo_code(placement, gifts),
        promo_code=quote.promo_code if quote else placement.promo_code,
        discount_cents=quote.discount_cents if quote else 0,
        promo_problem=quote.promo_problem if quote else None,
        card_label=card_label(card) if card else None,
        can_save_card=user.role != "guest",
        saved_card_agreement=agreement(card) if asks_for_card and card else None,
        new_card_agreement=agreement(None) if asks_for_card else None,
    )


def _chosen_card(
    payload: PlaceOrderRequest | ChangeCardRequest, user: UserModel, db: Session
) -> tuple[PaymentCardModel, str, bool]:
    """The card the seller picked, what the page called it, and whether to save it."""
    if payload.setup_intent_id:
        card = confirm_card(user, payload.setup_intent_id, db)
        return card, agreement_card_name(None), payload.save_card and user.role != "guest"
    card = saved_card(user, db)
    if card is None:
        raise HTTPException(status_code=400, detail="Please add a card first.")
    return card, agreement_card_name(card), False


@app.get("/reviews/{token}", response_model=ReviewResponse)
def get_review(
    token: str,
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> ReviewResponse:
    return _review_response(get_owned_order(token, current_user, db), current_user, db)


@app.put("/reviews/{token}/promo-code", response_model=ReviewResponse)
def set_order_promo_code(
    token: str,
    payload: PromoCodeRequest,
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> ReviewResponse:
    placement = get_owned_order(token, current_user, db)
    limiter.check(f"promo-code:user:{current_user.id}", limit=20, window_seconds=3600)
    set_promo_code(placement, payload.code.strip() or None, db)
    return _review_response(placement, current_user, db)


@app.post("/reviews/{token}/card-setup", response_model=CardSetupResponse)
def set_up_review_card(
    token: str,
    request: Request,
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> CardSetupResponse:
    """Open the card form for an order. Makes no charge."""
    get_owned_order(token, current_user, db)
    _enforce_card_setup_rate_limit(request, current_user)
    return CardSetupResponse(**start_card_setup(current_user, db))


@app.post("/reviews/{token}/place", response_model=ReviewResponse)
def place_reviewed_order(
    token: str,
    payload: PlaceOrderRequest,
    background: BackgroundTasks,
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> ReviewResponse:
    """Place the order. Makes no charge: each gift is charged when we send it."""
    placement = get_owned_order(token, current_user, db)
    card, card_name, save_for_future = _chosen_card(payload, current_user, db)
    place_order(
        placement,
        card=card,
        card_name=card_name,
        expected_total_cents=payload.total_cents,
        agreement=payload.agreement,
        save_for_future=save_for_future,
        source="web",
        db=db,
    )
    background.add_task(send_address_requests, placement.id)
    background.add_task(announce_ready_gifts, placement.id)
    return _review_response(placement, current_user, db)


@app.post("/reviews/{token}/card", response_model=ReviewResponse)
def change_order_card(
    token: str,
    payload: ChangeCardRequest,
    background: BackgroundTasks,
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> ReviewResponse:
    """Use another card for an order's unpaid gifts. Makes no charge."""
    placement = get_owned_order(token, current_user, db)
    card, card_name, save_for_future = _chosen_card(payload, current_user, db)
    change_card(
        placement,
        card=card,
        card_name=card_name,
        agreement=payload.agreement,
        save_for_future=save_for_future,
        source="web",
        db=db,
    )
    background.add_task(announce_ready_gifts, placement.id)
    return _review_response(placement, current_user, db)


def _get_gift_in_order(token: str, gift_id: int, user: UserModel, db: Session) -> GiftOrderModel:
    placement = get_owned_order(token, user, db)
    for gift in order_gifts(placement, db):
        if gift.id == gift_id:
            return gift
    raise HTTPException(status_code=404, detail="Gift order not found.")


@app.post("/reviews/{token}/gifts/{gift_id}/approval", response_model=ApprovalResponse)
def start_approval(
    token: str,
    gift_id: int,
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> ApprovalResponse:
    """Let the seller approve, with their bank, the charge our team already started."""
    return ApprovalResponse(**approval_details(_get_gift_in_order(token, gift_id, current_user, db)))


@app.post("/reviews/{token}/gifts/{gift_id}/approval/check", response_model=ReviewResponse)
def finish_approval(
    token: str,
    gift_id: int,
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> ReviewResponse:
    gift = _get_gift_in_order(token, gift_id, current_user, db)
    check_approval(gift, db)
    return _review_response(gift.placement, current_user, db)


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
    address request shipping from the recipient. Guests cannot import.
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

    staged_orders: list[GiftOrderModel] = []
    for row in parsed_rows:
        prospect = _find_or_create_prospect_for_import(
            owner=current_user,
            name=row.recipient_name,
            email=row.recipient_email
            or f"import-{token_urlsafe(8).lower()}@no-email.closeandkeep.local",
            db=db,
        )
        address_values = (
            empty_shipping_address_values()
            if row.request_recipient_address
            else shipping_address_values(parts=row.address_parts, blob=row.shipping_address)
        )
        staged_orders.append(
            GiftOrderModel(
                owner_user_id=current_user.id,
                prospect_id=prospect.id,
                gift_id=row.gift_id,
                recipient_name=row.recipient_name,
                **address_values,
                recipient_email=row.recipient_email,
                note=row.note,
                address_requested=row.request_recipient_address,
            )
        )
    placement = start_order(current_user, staged_orders, source="csv", db=db)
    db.commit()

    return GiftOrderImportResponse(
        created=[_gift_order_response(order, include_analytics=True) for order in staged_orders],
        review_url=order_review_url(placement),
    )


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

    address_values = shipping_address_values(
        parts=parts_from_shipping_payload(payload),
        blob=payload.shipping_address,
    )
    values: dict[str, str | None] = {**address_values}
    if payload.recipient_name:
        values["recipient_name"] = payload.recipient_name.strip()

    # Atomic claim: only one concurrent submit can transition no_address → address set.
    result = db.execute(
        update(GiftOrderModel)
        .where(
            GiftOrderModel.id == order.id,
            GiftOrderModel.status == "no_address",
            or_(
                GiftOrderModel.shipping_address.is_(None),
                GiftOrderModel.shipping_address == "",
            ),
        )
        .values(**values)
    )
    if result.rowcount == 0:
        db.rollback()
        db.refresh(order)
        return AddressRequestPublicResponse(
            recipient_name=order.recipient_name,
            gift_id=order.gift_id,
            note=order.note,
            already_submitted=True,
        )

    db.refresh(order)

    receive_address(order, db)
    # One-time link: clear token/code so PII is not re-fetchable.
    record_address_outcome(order, "submit", channel, db)
    _clear_address_request_token(order)
    db.add(order)
    db.commit()
    db.refresh(order)
    announce_ready(order, db)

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


@app.get("/gift-orders/expired-address-requests", response_model=list[GiftOrderResponse])
def list_expired_address_request_orders(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[GiftOrderResponse]:
    records = list_expired_address_requests(current_user.id, db)
    return [
        _gift_order_response(record, include_analytics=True)
        for record in records
    ]


@app.get("/gift-orders/{order_id}", response_model=GiftOrderResponse)
def get_gift_order(
    order_id: int,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> GiftOrderResponse:
    order = db.get(GiftOrderModel, order_id)
    if not order or order.owner_user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Gift order not found.")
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
    """Set or correct ship-to. An order waiting on its address moves on."""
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
    apply_shipping_address(order, values)
    if was_waiting:
        receive_address(order, db)
        _clear_address_request_token(order)
    db.add(order)
    db.commit()
    db.refresh(order)
    if was_waiting:
        announce_ready(order, db)
    return order


@app.post("/admin/gift-orders/{order_id}/charge", response_model=AdminGiftOrderResponse)
def admin_charge_gift_order(
    order_id: int,
    _admin: UserModel = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> AdminGiftOrderResponse:
    """Charge the seller's card for one gift, right before placing its order.

    This is the only place a charge starts. Pressing it again never charges twice.
    """
    order = db.get(GiftOrderModel, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Gift order not found.")
    charge_gift(order, db)
    return _admin_gift_order_response(
        order,
        db.get(UserModel, order.owner_user_id),
        db.get(ProspectModel, order.prospect_id),
        include_analytics=order.owner_user_id == _admin.id,
    )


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

    # The admin form always sends a status, so one that wasn't changed isn't a request.
    if payload.status is not None and payload.status != previous_status:
        # Unpaid orders move on by themselves; an admin can only cancel them.
        is_paid = order.payment_status == "paid"
        if not is_paid and payload.status != "canceled":
            raise HTTPException(
                status_code=400,
                detail="Order must be paid before it can move through fulfillment.",
            )
        if is_paid and payload.status in {"draft", "no_address", "ready"}:
            raise HTTPException(
                status_code=400,
                detail="Paid orders cannot return to a pre-payment status.",
            )
        if is_paid:
            if payload.status == "canceled":
                _clear_address_request_token(order)
            order.status = payload.status
        else:
            cancel_unpaid_gift(order, db)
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
