from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from secrets import compare_digest, token_urlsafe
from urllib.parse import urlencode
from typing import Literal
import logging
import re

logger = logging.getLogger(__name__)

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
from pydantic import AwareDatetime, BaseModel, EmailStr, Field, field_validator, model_validator
import stripe
from sqlalchemy import func, inspect, or_, select, update
from sqlalchemy.exc import IntegrityError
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
from .accounts import AccountExistsError, link_identity, verified_account
from .auth_email import (
    send_magic_link,
    send_sign_in_notice,
)
from .charges import (
    APPROVAL,
    PaymentDetails,
    approval_details,
    change_card,
    charge_gift,
    check_approval,
    orders_needing_card,
    payment_details,
    payment_succeeded_at_stripe,
    tell_team_address_arrived,
    tell_team_orders_placed,
)
from .config import GIFT_ID, settings
from .admin_orders import (
    cancel_order,
    cancel_reason,
    count_by_status,
    find_orders,
    set_status,
    status_options,
    tell_seller,
)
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
from .db import SessionLocal, database_url
from . import dev_seed, google_auth, magic_link, microsoft_auth, oidc, pending_signup
from .oidc import SignInError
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
    Card,
    confirm_card,
    count_unpaid_orders,
    delete_card_if_unneeded,
    remove_saved_card,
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
    PromoCodeModel,
    ProspectModel,
    UserModel,
)
from .jobs.address_request_followups import send_due_address_request_followups
from .jobs.notify_dead_letters import retry_notify_dead_letters
from .notify_dead_letter import list_ops_notify_dead_letters
from .order_email import send_orderer_gift_declined
from .rate_limit import client_ip, limiter
from .session_store import (
    delete_session,
    get_session,
    purge_expired_sessions,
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
from .orders import (
    find_same_order,
    next_step_url,
    orders_to_review,
    place_orders,
    receive_address,
    review_url,
    send_address_requests,
)
from .promo_codes import discounted, find_promo_code, order_counts
from .stripe_payments import (
    gift_price,
    _gift_label,
    ensure_stripe_webhook_configured,
    list_gift_prices,
    log_late_checkout_payment,
)
from .web_urls import DEFAULT_NEXT_PATH, web_origin


@asynccontextmanager
async def lifespan(_: FastAPI):
    purge_expired_sessions()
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


class MagicLinkRequest(BaseModel):
    email: EmailStr
    next: str | None = None
    origin: str | None = None


class MagicLinkConfirmRequest(BaseModel):
    token: str = Field(min_length=1, max_length=512)
    email: EmailStr


class LoginCodeConfirmRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=512)
    code: str = Field(min_length=1, max_length=20)


class SignupDetailsRequest(BaseModel):
    name: str = Field(max_length=255)
    company: str = Field(max_length=255)


SignInProvider = Literal["google", "microsoft"]
SIGN_IN_PROVIDERS = {"google": google_auth, "microsoft": microsoft_auth}


class ProviderLinkRequest(BaseModel):
    origin: str | None = None


class ProspectCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    email: EmailStr
    deal_status: str = Field(default="open", pattern="^(open|won|lost)$")


class ProspectResponse(BaseModel):
    id: int
    name: str
    email: str
    deal_status: str


class ProspectCreateResponse(ProspectResponse):
    # True when the seller already had a prospect with this name and email; it is returned unchanged.
    reused: bool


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
    # redeem code.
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
    # Read from Stripe, and only for one order at a time; lists leave them empty.
    card_label: str | None = None
    paid_at: datetime | None = None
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


class SavedCardResponse(BaseModel):
    label: str | None = None
    # Gifts already ordered with this card and not charged yet.
    gifts_waiting: int = 0


class ReviewGift(BaseModel):
    id: int
    gift_id: str
    recipient_name: str
    recipient_email: str | None = None
    prospect_email: str | None = None
    # Empty when we ask the recipient for it.
    shipping_address: str | None = None
    note: str
    status: str
    price_cents: int
    needs_approval: bool = False


class ReviewResponse(BaseModel):
    # draft | needs_card (placed, but a charge didn't go through) | placed | canceled
    state: str
    gifts: list[ReviewGift]
    total_cents: int
    # The code in the total, and what it takes off.
    promo_code: str | None = None
    discount_cents: int = 0
    # The seller's saved card, if the order needs a card.
    card_label: str | None = None


class PlaceOrderRequest(BaseModel):
    # The total the seller saw; the order isn't placed if it changed.
    total_cents: int = Field(ge=0)
    # The saved card they saw. Refused if they've changed it since.
    card_label: str | None = Field(default=None, max_length=100)
    # A finished card form. Leave out to use the saved card.
    setup_intent_id: str | None = Field(default=None, min_length=1, max_length=255)
    save_card: bool = False
    promo_code: str | None = Field(default=None, max_length=100)


class OrderQuoteResponse(BaseModel):
    """What the order form shows beside the card."""

    total_cents: int
    promo_code: str | None = None
    discount_cents: int = 0
    card_label: str | None = None


class PlaceGiftRequest(PlaceOrderRequest):
    gift: GiftOrderCreateRequest


class PlaceGiftResponse(BaseModel):
    order_id: int


class ApprovalResponse(BaseModel):
    client_secret: str
    payment_method_id: str
    publishable_key: str


class CardSetupResponse(BaseModel):
    client_secret: str
    publishable_key: str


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
    """Only the fields that are sent change."""

    status: str | None = Field(
        default=None,
        pattern="^(draft|no_address|ready|needs_card|queued|ordered|shipped|delivered|canceled)$",
    )
    recipient_name: str | None = Field(default=None, max_length=255)
    recipient_email: EmailStr | None = None
    note: str | None = Field(default=None, max_length=GIFT_NOTE_MAX_LENGTH)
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

    @field_validator("recipient_name", "note")
    @classmethod
    def _keep_required_text(cls, value: str | None) -> str:
        text = _strip_optional_text(value)
        if text is None:
            raise ValueError("This can't be empty.")
        return text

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
    # The code this order used. Its discount is already in price_cents.
    promo_code: str | None = None
    discount_percentage: int | None = None
    placed_at: datetime | None = None
    # The statuses an admin can set on this order.
    status_options: list[str]
    # declined | link_expired, when it wasn't our team that canceled it.
    cancel_reason: str | None = None
    refunded: bool = False


class AdminTellSellerRequest(BaseModel):
    news: Literal["shipped", "delivered"]


class PromoCodeCreateRequest(BaseModel):
    code: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9-]+$")
    discount_percentage: int = Field(ge=1, le=99)
    # Empty if it never ends.
    expires_at: AwareDatetime | None = None


class PromoCodeUpdateRequest(BaseModel):
    # Now turns the code off. Empty turns it on, with no end date.
    expires_at: AwareDatetime | None


class PromoCodeResponse(BaseModel):
    id: int
    code: str
    discount_percentage: int
    expires_at: datetime | None
    is_active: bool
    order_count: int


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
    note: str | None = Field(default=None, max_length=GIFT_NOTE_MAX_LENGTH)

    @field_validator("stage_name")
    @classmethod
    def _strip_recipe_stage(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("stage_name must not be blank")
        return stripped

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


def _set_session_cookie(response: Response, session_id: str) -> None:
    response.set_cookie(
        key=settings.session_cookie_name,
        value=session_id,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
        max_age=60 * 60 * 24 * settings.session_ttl_days,
    )


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def _user_email_verified(user: UserModel) -> bool:
    return user.email_verified_at is not None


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
    expected_role = "admin" if _is_admin_email(user.email) else "user"
    if user.role != expected_role:
        user.role = expected_role
        db.add(user)
        db.commit()
        db.refresh(user)
    return user


def _gift_order_response(
    order: GiftOrderModel,
    *,
    include_analytics: bool = False,
    payment: PaymentDetails = PaymentDetails(),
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
        card_label=payment.card_label,
        paid_at=payment.paid_at,
        card_problem=payment.problem,
        review_url=next_step_url(order),
    )


def _admin_gift_order_response(
    order: GiftOrderModel,
    owner: UserModel,
    prospect: ProspectModel,
    *,
    include_analytics: bool = False,
    payment: PaymentDetails = PaymentDetails(),
    promo: PromoCodeModel | None = None,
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
        card_label=payment.card_label,
        paid_at=payment.paid_at,
        card_problem=payment.problem,
        review_url=next_step_url(order),
        owner_user_id=order.owner_user_id,
        owner_email=owner.email if owner else "",
        owner_name=owner.name if owner else None,
        owner_company=owner.company if owner else None,
        prospect_name=prospect.name if prospect else "",
        prospect_email=prospect.email if prospect else "",
        promo_code=promo.code if promo else None,
        discount_percentage=promo.discount_percentage if promo else None,
        placed_at=order.placed_at,
        status_options=status_options(order),
        cancel_reason=cancel_reason(order),
        refunded=payment.refunded,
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
                detail="Log in on the website to confirm your email, then use this key again.",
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
        raise HTTPException(status_code=401, detail="Not authenticated.")

    request.state.auth_method = "session"
    request.state.authenticated_at = session.authenticated_at
    user = _sync_admin_role(user, db)
    _set_session_cookie(response, session.session_id)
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


def _enforce_auth_rate_limit(request: Request) -> None:
    limiter.check(
        f"auth:ip:{client_ip(request)}",
        limit=settings.rate_limit_auth_ip,
        window_seconds=settings.rate_limit_auth_ip_window_seconds,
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
    """Retry failed ops new-order Resend emails."""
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
    session = rotate_session(previous_session_id, user.id)
    _set_session_cookie(response, session.session_id)


def _enforce_login_email_limits(request: Request, email: str) -> None:
    # The first limit stops one person from using up someone else's links. The
    # second still protects the inbox from many senders.
    for key, limit in (
        (f"magic-link:email-ip:{email}:{client_ip(request)}", settings.rate_limit_magic_link_email),
        (f"magic-link:email:{email}", settings.rate_limit_magic_link_email_total),
    ):
        limiter.check(
            key, limit=limit, window_seconds=settings.rate_limit_magic_link_email_window_seconds
        )


@app.post("/auth/magic-link")
def request_magic_link(
    payload: MagicLinkRequest, request: Request, db: Session = Depends(get_db)
) -> dict[str, str]:
    """Email a login link and code. Answers the same way whether or not an account exists."""
    email = _normalize_email(payload.email)
    _enforce_auth_rate_limit(request)
    _enforce_login_email_limits(request, email)
    login = magic_link.create_link(
        db, email=email, next_path=payload.next, origin=payload.origin
    )
    if not send_magic_link(
        to_email=email,
        link_url=login.url,
        code=login.code,
        ttl_minutes=magic_link.LINK_TTL_MINUTES,
    ):
        raise HTTPException(
            status_code=503, detail="We could not send the email right now. Try again."
        )
    return {"message": "Check your email for a login code.", "request_id": login.request_id}


def _set_signup_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=pending_signup.cookie_name(),
        value=token,
        max_age=pending_signup.TTL_SECONDS,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
    )


def _finish_email_login(
    confirmed: magic_link.ConfirmedEmail, request: Request, response: Response, db: Session
) -> dict[str, str]:
    """Log in, or start a sign-up. ``details_required`` sends the browser to the signup page."""
    user = verified_account(db, confirmed.email)
    if user is None:
        token = pending_signup.create(
            db, email=confirmed.email, name=None, next_path=confirmed.next_path
        )
        db.commit()
        _set_signup_cookie(response, token)
        return {"status": "details_required"}
    db.commit()
    db.refresh(user)
    _start_user_session(user, request, response, db)
    return {"status": "ok", "next_path": confirmed.next_path}


@app.post("/auth/magic-link/confirm")
def confirm_magic_link(
    payload: MagicLinkConfirmRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Use a login link."""
    _enforce_auth_rate_limit(request)
    try:
        confirmed = magic_link.use_link(
            db, token=payload.token.strip(), email=_normalize_email(payload.email)
        )
        return _finish_email_login(confirmed, request, response, db)
    except magic_link.WrongEmailError as exc:
        raise HTTPException(
            status_code=403, detail="This link was sent to a different email address."
        ) from exc
    except magic_link.InvalidLinkError as exc:
        raise HTTPException(
            status_code=400, detail="This login link has expired or was already used."
        ) from exc


@app.post("/auth/magic-link/code")
def confirm_login_code(
    payload: LoginCodeConfirmRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Use the code from a login email, in the browser that asked for it."""
    _enforce_auth_rate_limit(request)
    try:
        confirmed = magic_link.use_code(
            db, request_id=payload.request_id, code=re.sub(r"[\s-]", "", payload.code)
        )
        return _finish_email_login(confirmed, request, response, db)
    except magic_link.WrongCodeError as exc:
        raise HTTPException(
            status_code=400, detail="That code is not right. Use the code from our newest email."
        ) from exc
    except magic_link.TooManyCodesError as exc:
        raise HTTPException(
            status_code=429, detail="Too many tries. Click the link in the email instead."
        ) from exc
    except magic_link.InvalidLinkError as exc:
        raise HTTPException(
            status_code=400, detail="This code has expired or was already used. Send a new one."
        ) from exc


SIGNUP_EXPIRED = "Your sign-up timed out. Start again."


@app.get("/auth/signup/details")
def get_signup_details(
    request: Request, response: Response, db: Session = Depends(get_db)
) -> dict[str, str | None]:
    """What we already know about the unfinished sign-up in this browser."""
    pending = pending_signup.find(db, request.cookies.get(pending_signup.cookie_name()))
    if pending is None:
        raise HTTPException(status_code=404, detail=SIGNUP_EXPIRED)
    response.headers["Cache-Control"] = "no-store"
    return {"name": pending.name}


@app.post("/auth/signup/details")
def finish_signup(
    payload: SignupDetailsRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Create the account for the unfinished sign-up in this browser."""
    _enforce_auth_rate_limit(request)
    name, company = payload.name.strip(), payload.company.strip()
    if not (name and company):
        raise HTTPException(status_code=400, detail="Enter your name and company.")
    cookie_name = pending_signup.cookie_name()
    try:
        finished = pending_signup.finish(
            db, request.cookies.get(cookie_name), name=name, company=company
        )
        db.commit()
    except (AccountExistsError, IntegrityError) as exc:
        # They made the account another way, such as in a second tab.
        db.rollback()
        raise HTTPException(
            status_code=409, detail="This email already has an account. Log in instead."
        ) from exc
    if finished is None:
        raise HTTPException(status_code=404, detail=SIGNUP_EXPIRED)
    user, next_path = finished
    db.refresh(user)
    response.delete_cookie(
        cookie_name, httponly=True, secure=settings.session_cookie_secure, samesite="lax"
    )
    _start_user_session(user, request, response, db)
    return {"status": "ok", "next_path": next_path}


_LOOPBACK_HOSTS = {"127.0.0.1", "::1"}


def _dev_login_allowed(request: Request) -> bool:
    """Local login needs development mode, a local SQLite database, and a request from this machine."""
    host = request.client.host if request.client else ""
    return (
        settings.app_env.lower() == "development"
        and database_url.startswith("sqlite")
        and host in _LOOPBACK_HOSTS
    )


@app.post("/auth/dev-login", include_in_schema=False)
def dev_login(request: Request, response: Response, db: Session = Depends(get_db)) -> dict[str, str]:
    """Sign in as the local dev user (scripts/setup.sh). Anywhere else this route answers 404."""
    if not _dev_login_allowed(request):
        raise HTTPException(status_code=404, detail="Not Found")
    user = db.query(UserModel).filter(UserModel.email == dev_seed.DEV_EMAIL).first()
    if user is None:
        raise HTTPException(
            status_code=404, detail="No local dev user yet. Run scripts/setup.sh first."
        )
    _start_user_session(user, request, response, db)
    return {"status": "ok"}


def _sign_in_redirect(origin: str, path: str, **params: str) -> RedirectResponse:
    query = f"?{urlencode(params)}" if params else ""
    return RedirectResponse(
        f"{origin}{path}{query}", status_code=303, headers={"Cache-Control": "no-store"}
    )


def _sign_in_error_code(provider: str, exc: Exception) -> str:
    """Log why sign-in stopped and return the code the web app explains to the user."""
    if isinstance(exc, SignInError):
        # %r escapes line breaks: the detail can hold text from the request.
        logger.warning("%s sign-in stopped: %s (%r)", provider, exc.code, str(exc)[:300])
        return exc.code
    # The only HTTPException here is a rate limit. An IntegrityError means two
    # callbacks raced for the same account; its text holds user data.
    logger.warning("%s sign-in stopped: %s", provider, type(exc).__name__)
    return f"{provider}_{'rate_limited' if isinstance(exc, HTTPException) else 'failed'}"


def _set_state_cookie(response: Response, provider: str, pending: oidc.PendingSignIn) -> None:
    response.set_cookie(
        key=oidc.state_cookie_name(provider),
        value=oidc.encode_pending(pending),
        max_age=oidc.STATE_TTL_SECONDS,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
    )


@app.get("/auth/{provider}/start")
def provider_sign_in_start(
    provider: SignInProvider,
    request: Request,
    origin: str | None = None,
    next: str | None = None,
) -> RedirectResponse:
    """Send the browser to Google or Microsoft. ``origin`` is the web host the user is on."""
    auth = SIGN_IN_PROVIDERS[provider]
    pending = oidc.new_pending_sign_in(origin=origin, next_path=next)
    try:
        if not auth.is_configured():
            raise SignInError(f"{provider}_unavailable")
        _enforce_auth_rate_limit(request)
        url = auth.authorization_url(pending)
    except (SignInError, HTTPException) as exc:
        return _sign_in_redirect(
            pending.origin,
            "/login",
            error=_sign_in_error_code(provider, exc),
            next=pending.next_path,
        )
    response = RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})
    _set_state_cookie(response, provider, pending)
    return response


@app.post("/auth/{provider}/link")
def provider_link_start(
    provider: SignInProvider,
    payload: ProviderLinkRequest,
    request: Request,
    response: Response,
    current_user: UserModel = Depends(get_current_user),
) -> dict[str, str]:
    """Start connecting a provider to the signed-in account. Returns the provider's URL."""
    label = provider.title()
    if request.state.auth_method != "session":
        raise HTTPException(status_code=403, detail=f"Log in to connect {label}.")
    if getattr(current_user, f"{provider}_sub") is not None:
        raise HTTPException(status_code=409, detail=f"{label} is already connected.")
    _require_recent_login(request)
    auth = SIGN_IN_PROVIDERS[provider]
    if not auth.is_configured():
        raise HTTPException(status_code=503, detail=f"{label} sign-in is not available.")
    _enforce_auth_rate_limit(request)
    pending = oidc.new_pending_sign_in(
        origin=payload.origin, next_path="/profile", link_user_id=current_user.id
    )
    try:
        url = auth.authorization_url(pending)
    except SignInError as exc:
        logger.warning("%s connect could not start: %s", provider, exc)
        raise HTTPException(
            status_code=502, detail=f"Could not reach {label}. Try again."
        ) from exc
    _set_state_cookie(response, provider, pending)
    return {"url": url}


@app.post("/auth/{provider}/disconnect")
def provider_disconnect(
    provider: SignInProvider,
    request: Request,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Remove a provider from the signed-in account. Email login always still works."""
    label = provider.title()
    if request.state.auth_method != "session":
        raise HTTPException(status_code=403, detail=f"Log in to disconnect {label}.")
    if getattr(current_user, f"{provider}_sub") is None:
        raise HTTPException(status_code=409, detail=f"{label} is not connected.")
    _require_recent_login(request)
    setattr(current_user, f"{provider}_sub", None)
    db.commit()
    _notify_sign_in_changed(current_user, provider, added=False)
    return {"message": f"{label} disconnected."}


@app.get("/auth/{provider}/callback")
def provider_sign_in_callback(
    provider: SignInProvider,
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """The provider sends the browser back here. Always answers with a redirect to the web app."""
    cookie_name = oidc.state_cookie_name(provider)
    pending = oidc.decode_pending(request.cookies.get(cookie_name))
    try:
        # State ties this response to the browser that started sign-in.
        if pending is None or not oidc.matches(pending.state, state):
            raise SignInError(f"{provider}_expired")
        if error:
            reason = "cancelled" if error == "access_denied" else "failed"
            raise SignInError(f"{provider}_{reason}", error)
        if not code:
            raise SignInError(f"{provider}_failed", "callback has no code")
        _enforce_auth_rate_limit(request)
        identity = SIGN_IN_PROVIDERS[provider].fetch_identity(code=code, pending=pending)
        if pending.link_user_id is not None:
            response = _finish_provider_link(provider, identity.sub, pending, request, db)
        else:
            response = _finish_provider_sign_in(provider, identity, pending, request, db)
    except (SignInError, HTTPException, IntegrityError) as exc:
        db.rollback()
        error_code = _sign_in_error_code(provider, exc)
        if pending is not None and pending.link_user_id is not None:
            response = _sign_in_redirect(pending.origin, "/profile", error=error_code)
        else:
            response = _sign_in_redirect(
                pending.origin if pending else web_origin(None),
                "/login",
                error=error_code,
                next=pending.next_path if pending else DEFAULT_NEXT_PATH,
            )
    # State is single use.
    response.delete_cookie(
        cookie_name,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
    )
    return response


def _notify_sign_in_changed(user: UserModel, provider: str, *, added: bool) -> None:
    if not send_sign_in_notice(
        to_email=user.email,
        provider=provider.title(),
        added=added,
        contact_url=f"{settings.web_base_url.rstrip('/')}/contact",
    ):
        logger.error("%s sign-in notice was not sent for user_id=%s", provider, user.id)


def _finish_provider_sign_in(
    provider: str,
    identity: google_auth.GoogleIdentity | microsoft_auth.MicrosoftIdentity,
    pending: oidc.PendingSignIn,
    request: Request,
    db: Session,
) -> RedirectResponse:
    user = SIGN_IN_PROVIDERS[provider].user_for_identity(db, identity)
    if user is None:
        token = pending_signup.create(
            db,
            email=identity.email,
            name=identity.name,
            next_path=pending.next_path,
            **{f"{provider}_sub": identity.sub},
        )
        db.commit()
        response = _sign_in_redirect(pending.origin, pending_signup.PAGE_PATH)
        _set_signup_cookie(response, token)
        return response
    added = inspect(user).attrs[f"{provider}_sub"].history.has_changes()
    db.commit()
    db.refresh(user)
    if added:
        _notify_sign_in_changed(user, provider, added=True)
    response = _sign_in_redirect(pending.origin, pending.next_path)
    _start_user_session(user, request, response, db)
    return response


def _finish_provider_link(
    provider: str,
    sub: str,
    pending: oidc.PendingSignIn,
    request: Request,
    db: Session,
) -> RedirectResponse:
    session = get_session(request.cookies.get(settings.session_cookie_name))
    if session is None or session.user_id != pending.link_user_id:
        raise SignInError(f"{provider}_expired")
    user = db.get(UserModel, session.user_id)
    if user is None:
        raise SignInError(f"{provider}_expired")
    link_identity(db, user, provider=provider, sub=sub)
    db.commit()
    _notify_sign_in_changed(user, provider, added=True)
    return _sign_in_redirect(pending.origin, "/profile", **{provider: "connected"})


@app.post("/auth/logout")
def logout(request: Request, response: Response) -> dict[str, str]:
    delete_session(request.cookies.get(settings.session_cookie_name))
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
        "email_verified": _user_email_verified(user),
        "google_connected": user.google_sub is not None,
        "microsoft_connected": user.microsoft_sub is not None,
        "has_avatar": bool(user.avatar_data),
        "auto_order_enabled": bool(user.auto_order_enabled),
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

    if payload.auto_order_enabled is not None:
        current_user.auto_order_enabled = payload.auto_order_enabled

    db.add(current_user)
    db.commit()
    db.refresh(current_user)
    return _me_response(current_user, db)


@app.get("/auth/me/card", response_model=SavedCardResponse)
def get_my_card(
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> SavedCardResponse:
    card = saved_card(current_user)
    if card is None:
        return SavedCardResponse()
    return SavedCardResponse(label=card.label, gifts_waiting=count_unpaid_orders(card, db))


@app.post("/auth/me/card/setup", response_model=CardSetupResponse)
def set_up_my_card(
    request: Request,
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> CardSetupResponse:
    """Open the card form. Makes no charge."""
    _enforce_card_setup_rate_limit(request, current_user)
    return CardSetupResponse(**start_card_setup(current_user, db))


@app.put("/auth/me/card", response_model=SavedCardResponse)
def save_my_card(
    payload: SaveCardRequest,
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> SavedCardResponse:
    """Save the card from a finished form, replacing any saved one. Makes no charge."""
    card = confirm_card(current_user, payload.setup_intent_id)
    save_card(current_user, card, db)
    return SavedCardResponse(label=card.label)


@app.delete("/auth/me/card", response_model=SavedCardResponse)
def delete_my_card(
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> SavedCardResponse:
    remove_saved_card(current_user, db)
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


@app.get("/api-keys", response_model=list[ApiKeyResponse])
def get_api_keys(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ApiKeyResponse]:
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
        log_late_checkout_payment(payload_object)
    elif event_type == "payment_intent.succeeded":
        payment_succeeded_at_stripe(payload_object, db)

    return {"received": True}


@app.get("/prospects", response_model=list[ProspectResponse])
def list_prospects(
    q: str | None = None,
    deal_status: str | None = None,
    limit: int | None = Query(default=None, ge=1, le=100),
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
    query = select(ProspectModel).where(*filters).order_by(ProspectModel.created_at.desc())
    if limit is not None:
        query = query.limit(limit)
    records = db.scalars(query).all()
    return [
        ProspectResponse(
            id=record.id,
            name=record.name,
            email=record.email,
            deal_status=record.deal_status,
        )
        for record in records
    ]


# CSV rows without an email get a unique placeholder address on this domain. It is not a real
# address (the web form treats it as no email), so it is never accepted by POST /prospects.
IMPORT_NO_EMAIL_DOMAIN = "no-email.closeandkeep.local"


def _prospect_name_key(name: str) -> str:
    """A name as compared for matching: case and extra spaces ignored."""
    return " ".join(name.split()).casefold()


def _find_or_create_prospect(
    *,
    owner: UserModel,
    name: str,
    email: str,
    db: Session,
    deal_status: str = "open",
) -> tuple[ProspectModel, bool]:
    """Reuse the owner's prospect with this name and email, otherwise add one.

    Both must match (name ignoring case and extra spaces); a different name with a known email
    is a new prospect. Returns (prospect, created). Flushes but does not commit, so callers keep
    control of the transaction.
    """
    name_key = _prospect_name_key(name)
    same_email = db.scalars(
        select(ProspectModel)
        # Older rows may have mixed-case emails; incoming emails are already lowercased.
        .where(ProspectModel.owner_user_id == owner.id, func.lower(ProspectModel.email) == email)
        .order_by(ProspectModel.id)
    ).all()
    existing = next((p for p in same_email if _prospect_name_key(p.name) == name_key), None)
    if existing:
        return existing, False
    prospect = ProspectModel(
        owner_user_id=owner.id,
        name=name,
        email=email,
        deal_status=deal_status,
    )
    db.add(prospect)
    db.flush()
    return prospect, True


@app.post(
    "/prospects",
    response_model=ProspectCreateResponse,
    status_code=201,
    responses={200: {"model": ProspectCreateResponse, "description": "A prospect with this name and email already existed"}},
)
def create_prospect(
    payload: ProspectCreateRequest,
    response: Response,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ProspectCreateResponse:
    """Add a prospect. A name and email the seller already has return that prospect unchanged (200)."""
    prospect, created = _find_or_create_prospect(
        owner=current_user,
        name=payload.name.strip(),
        email=_normalize_email(str(payload.email)),
        deal_status=payload.deal_status,
        db=db,
    )
    if created:
        db.commit()
        db.refresh(prospect)
    else:
        response.status_code = 200
    return ProspectCreateResponse(
        id=prospect.id,
        name=prospect.name,
        email=prospect.email,
        deal_status=prospect.deal_status,
        reused=not created,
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
    order = _new_gift(payload, current_user, db)
    db.add(order)
    db.commit()
    db.refresh(order)
    return _gift_order_response(order, include_analytics=True)


def _new_gift(
    payload: GiftOrderCreateRequest, current_user: UserModel, db: Session
) -> GiftOrderModel:
    """Check what the seller entered. Saves nothing."""
    prospect = db.get(ProspectModel, payload.prospect_id)
    if not prospect or prospect.owner_user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Prospect not found.")

    if payload.request_recipient_address:
        address_values = empty_shipping_address_values()
    else:
        address_values = shipping_address_values(
            parts=parts_from_shipping_payload(payload),
            blob=payload.shipping_address,
        )

    return GiftOrderModel(
        owner_user_id=current_user.id,
        prospect_id=payload.prospect_id,
        gift_id=GIFT_ID,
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


def _review_response(
    orders: list[GiftOrderModel],
    user: UserModel,
    db: Session,
    promo: PromoCodeModel | None = None,
) -> ReviewResponse:
    drafts = [order for order in orders if order.status == "draft"]
    if drafts:
        state, orders = "draft", drafts
        prices = [gift_price(order.gift_id) for order in orders]
        total = sum(discounted(price, promo) for price in prices)
    else:
        # Placed orders already have their final price.
        promo = None
        failed = orders_needing_card(orders, db)
        if failed:
            state, orders = "needs_card", failed
        else:
            state = "canceled" if all(o.status == "canceled" for o in orders) else "placed"
        prices = [order.price_cents or 0 for order in orders]
        total = sum(prices)
    card = saved_card(user) if state in {"draft", "needs_card"} else None
    prospect_emails = dict(
        db.execute(
            select(ProspectModel.id, ProspectModel.email).where(
                ProspectModel.id.in_([order.prospect_id for order in orders])
            )
        ).tuples().all()
    )
    return ReviewResponse(
        state=state,
        gifts=[
            ReviewGift(
                id=order.id,
                gift_id=order.gift_id,
                recipient_name=order.recipient_name,
                recipient_email=order.recipient_email,
                prospect_email=prospect_emails.get(order.prospect_id),
                shipping_address=order.shipping_address,
                note=order.note,
                status=order.status,
                price_cents=price,
                needs_approval=payment_details(order, db).problem == APPROVAL
                if order.status == "needs_card"
                else False,
            )
            for order, price in zip(orders, prices, strict=True)
        ],
        total_cents=total,
        promo_code=promo.code if promo else None,
        discount_cents=sum(prices) - total,
        card_label=card.label if card else None,
    )


def _chosen_card(payload: PlaceOrderRequest, user: UserModel) -> Card:
    """The card the seller typed in or, if they didn't, the saved one they were shown."""
    if payload.setup_intent_id:
        return confirm_card(user, payload.setup_intent_id)
    card = saved_card(user)
    if card is None:
        raise HTTPException(status_code=400, detail="Please add a card first.")
    if card.label != payload.card_label:
        raise HTTPException(
            status_code=409,
            detail="Your saved card changed since you opened this page. Please check it again.",
        )
    return card


def _save_chosen_card(
    payload: PlaceOrderRequest, card: Card, user: UserModel, db: Session
) -> None:
    if payload.setup_intent_id and payload.save_card:
        save_card(user, card, db)


@app.get("/order-quote", response_model=OrderQuoteResponse)
def quote_order_form(
    promo_code: str | None = Query(default=None, max_length=100),
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> OrderQuoteResponse:
    """The price and saved card for a gift the seller is still filling in. Saves nothing."""
    promo = find_promo_code(promo_code, current_user, db)
    price = gift_price(GIFT_ID)
    total = discounted(price, promo)
    card = saved_card(current_user)
    return OrderQuoteResponse(
        total_cents=total,
        promo_code=promo.code if promo else None,
        discount_cents=price - total,
        card_label=card.label if card else None,
    )


@app.post("/gift-orders/place", response_model=PlaceGiftResponse)
def place_gift(
    payload: PlaceGiftRequest,
    request: Request,
    background: BackgroundTasks,
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> PlaceGiftResponse:
    """Create and place a gift from the order form, or do neither. Makes no charge."""
    _enforce_order_create_rate_limit(request, current_user)
    order = _new_gift(payload.gift, current_user, db)
    same = find_same_order(order, db)
    if same:
        return PlaceGiftResponse(order_id=same.id)
    promo = find_promo_code(payload.promo_code, current_user, db)
    card = _chosen_card(payload, current_user)
    db.add(order)
    db.flush()
    # Saves the order too. If this refuses, nothing is saved.
    placed = place_orders(
        [order], card=card, expected_total_cents=payload.total_cents, db=db, promo=promo
    )
    _save_chosen_card(payload, card, current_user, db)
    background.add_task(send_address_requests, placed)
    background.add_task(tell_team_orders_placed, placed)
    return PlaceGiftResponse(order_id=order.id)


@app.get("/reviews/{numbers}", response_model=ReviewResponse)
def get_review(
    numbers: str,
    promo_code: str | None = Query(default=None, max_length=100),
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> ReviewResponse:
    """The orders in a review link: one number, or several separated by commas."""
    orders = orders_to_review(numbers, current_user, db)
    promo = find_promo_code(promo_code, current_user, db)
    return _review_response(orders, current_user, db, promo)


@app.post("/reviews/{numbers}/place", response_model=ReviewResponse)
def place_reviewed_orders(
    numbers: str,
    payload: PlaceOrderRequest,
    background: BackgroundTasks,
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> ReviewResponse:
    """Place the orders. Makes no charge: each gift is charged when we send it."""
    orders = orders_to_review(numbers, current_user, db)
    promo = find_promo_code(payload.promo_code, current_user, db)
    card = _chosen_card(payload, current_user)
    placed = place_orders(
        orders, card=card, expected_total_cents=payload.total_cents, db=db, promo=promo
    )
    if placed:
        _save_chosen_card(payload, card, current_user, db)
        background.add_task(send_address_requests, placed)
        background.add_task(tell_team_orders_placed, placed)
    return _review_response(orders, current_user, db)


@app.post("/reviews/{numbers}/card", response_model=ReviewResponse)
def change_order_card(
    numbers: str,
    payload: PlaceOrderRequest,
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> ReviewResponse:
    """Use another card for orders whose card didn't work. Makes no charge."""
    orders = orders_to_review(numbers, current_user, db)
    card = _chosen_card(payload, current_user)
    ready = change_card(orders, card=card, expected_total_cents=payload.total_cents, db=db)
    if ready:
        _save_chosen_card(payload, card, current_user, db)
    return _review_response(orders, current_user, db)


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

    Columns: Name, Email, Note: 150 char (optional), Address
    (optional). Blank comments use the default gift note. Rows without an
    address request shipping from the recipient.
    """
    _enforce_order_create_rate_limit(request, current_user)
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
        prospect, _ = _find_or_create_prospect(
            owner=current_user,
            name=row.recipient_name,
            email=row.recipient_email
            or f"import-{token_urlsafe(8).lower()}@{IMPORT_NO_EMAIL_DOMAIN}",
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
    db.add_all(staged_orders)
    db.commit()

    return GiftOrderImportResponse(
        created=[_gift_order_response(order, include_analytics=True) for order in staged_orders],
        review_url=review_url(staged_orders),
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
    tell_team_address_arrived(order, db)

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
        delete_card_if_unneeded(owner, order.stripe_payment_method_id, db)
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


@app.get("/gift-orders/expired-holds", response_model=list[GiftOrderResponse])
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
    return _gift_order_response(
        order, include_analytics=True, payment=payment_details(order, db)
    )


def _get_own_order(order_id: int, user: UserModel, db: Session) -> GiftOrderModel:
    return orders_to_review(str(order_id), user, db)[0]


@app.post("/gift-orders/{order_id}/approval", response_model=ApprovalResponse)
def start_approval(
    order_id: int,
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> ApprovalResponse:
    """Let the seller approve, with their bank, the charge our team already started."""
    return ApprovalResponse(**approval_details(_get_own_order(order_id, current_user, db)))


@app.post("/gift-orders/{order_id}/approval/check", status_code=204)
def finish_approval(
    order_id: int,
    current_user: UserModel = Depends(get_browser_user),
    db: Session = Depends(get_db),
) -> None:
    check_approval(_get_own_order(order_id, current_user, db), db)


def _promo_code_response(promo: PromoCodeModel, order_count: int) -> PromoCodeResponse:
    expires_at = promo.expires_at
    if expires_at and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return PromoCodeResponse(
        id=promo.id,
        code=promo.code,
        discount_percentage=promo.discount_percentage,
        expires_at=expires_at,
        is_active=expires_at is None or expires_at > datetime.now(UTC),
        order_count=order_count,
    )


@app.get("/admin/promo-codes", response_model=list[PromoCodeResponse])
def admin_list_promo_codes(
    _admin: UserModel = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> list[PromoCodeResponse]:
    counts = order_counts(db)
    codes = db.scalars(select(PromoCodeModel).order_by(PromoCodeModel.id.desc()))
    return [_promo_code_response(promo, counts.get(promo.id, 0)) for promo in codes]


@app.post("/admin/promo-codes", response_model=PromoCodeResponse, status_code=201)
def admin_create_promo_code(
    payload: PromoCodeCreateRequest,
    _admin: UserModel = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> PromoCodeResponse:
    promo = PromoCodeModel(
        code=payload.code.upper(),
        discount_percentage=payload.discount_percentage,
        expires_at=payload.expires_at,
    )
    db.add(promo)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409, detail=f"{payload.code.upper()} already exists."
        ) from exc
    return _promo_code_response(promo, 0)


@app.patch("/admin/promo-codes/{promo_code_id}", response_model=PromoCodeResponse)
def admin_update_promo_code(
    promo_code_id: int,
    payload: PromoCodeUpdateRequest,
    _admin: UserModel = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> PromoCodeResponse:
    """Change when a code ends. Its percentage can't change, so past orders stay true."""
    promo = db.get(PromoCodeModel, promo_code_id)
    if not promo:
        raise HTTPException(status_code=404, detail="Promo code not found.")
    promo.expires_at = payload.expires_at
    db.commit()
    return _promo_code_response(promo, order_counts(db).get(promo.id, 0))


@app.get("/admin/gift-orders", response_model=list[AdminGiftOrderResponse])
def admin_list_gift_orders(
    status: str | None = None,
    search: str | None = None,
    _admin: UserModel = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> list[AdminGiftOrderResponse]:
    """``status`` can be several, separated by commas."""
    return [
        _admin_gift_order_response(
            order, owner, prospect, include_analytics=order.owner_user_id == _admin.id
        )
        for order, owner, prospect in db.execute(find_orders(status, search))
    ]


@app.get("/admin/gift-orders/counts", response_model=dict[str, int])
def admin_count_gift_orders(
    _admin: UserModel = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    """How many orders have each status."""
    return count_by_status(db)


def _admin_find_order(order_id: int, db: Session) -> GiftOrderModel:
    order = db.get(GiftOrderModel, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Gift order not found.")
    return order


def _admin_order_detail(
    order: GiftOrderModel, admin: UserModel, db: Session
) -> AdminGiftOrderResponse:
    return _admin_gift_order_response(
        order,
        db.get(UserModel, order.owner_user_id),
        db.get(ProspectModel, order.prospect_id),
        include_analytics=order.owner_user_id == admin.id,
        payment=payment_details(order, db),
        promo=db.get(PromoCodeModel, order.promo_code_id) if order.promo_code_id else None,
    )


@app.get("/admin/gift-orders/{order_id}", response_model=AdminGiftOrderResponse)
def admin_get_gift_order(
    order_id: int,
    _admin: UserModel = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> AdminGiftOrderResponse:
    return _admin_order_detail(_admin_find_order(order_id, db), _admin, db)


def _admin_shipping_provided(payload: AdminOrderUpdateRequest) -> bool:
    return bool(payload.model_fields_set & _ADMIN_SHIPPING_FIELDS)


def _admin_apply_shipping_address(
    order: GiftOrderModel,
    payload: AdminOrderUpdateRequest,
    db: Session,
) -> GiftOrderModel:
    """Set or correct ship-to. An order waiting on its address moves on."""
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
        tell_team_address_arrived(order, db)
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
    order = _admin_find_order(order_id, db)
    charge_gift(order, db)
    return _admin_order_detail(order, _admin, db)


@app.post("/admin/gift-orders/{order_id}/cancel", response_model=AdminGiftOrderResponse)
def admin_cancel_gift_order(
    order_id: int,
    _admin: UserModel = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> AdminGiftOrderResponse:
    """Cancel an order so it can't be charged. Doesn't refund one that already was."""
    order = _admin_find_order(order_id, db)
    cancel_order(order, db)
    return _admin_order_detail(order, _admin, db)


@app.post("/admin/gift-orders/{order_id}/tell-seller", response_model=AdminGiftOrderResponse)
def admin_tell_seller(
    order_id: int,
    payload: AdminTellSellerRequest,
    _admin: UserModel = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> AdminGiftOrderResponse:
    """Mark a gift shipped or delivered and email its seller."""
    order = _admin_find_order(order_id, db)
    tell_seller(order, payload.news, db)
    return _admin_order_detail(order, _admin, db)


@app.patch("/admin/gift-orders/{order_id}", response_model=AdminGiftOrderResponse)
def admin_update_gift_order(
    order_id: int,
    payload: AdminOrderUpdateRequest,
    _admin: UserModel = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> AdminGiftOrderResponse:
    """Edit an order. Setting a status only changes the label; actions have their own routes."""
    order = _admin_find_order(order_id, db)
    previous_status = order.status

    # Address first so admin can add ship-to and advance status in one save.
    if _admin_shipping_provided(payload):
        order = _admin_apply_shipping_address(order, payload, db)
    # A status that wasn't changed isn't a request, even if the address just moved the order on.
    if payload.status is not None and payload.status != previous_status:
        set_status(order, payload.status, db)
    # Use fields_set so blank strings (stripped to None) still clear the column.
    for field in ("recipient_name", "recipient_email", "note", "tracking_number", "admin_notes"):
        if field in payload.model_fields_set:
            setattr(order, field, getattr(payload, field))
    db.commit()
    db.refresh(order)
    return _admin_order_detail(order, _admin, db)


def _integration_response(row: IntegrationConnectionModel) -> IntegrationConnectionResponse:
    recipes = effective_stage_recipes(row)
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
    rows = db.scalars(
        select(IntegrationConnectionModel).where(
            IntegrationConnectionModel.owner_user_id == current_user.id
        )
    ).all()
    return [
        _integration_response(row)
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
    event = db.get(CrmReminderEventModel, event_id)
    if not event or event.owner_user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Integration event not found.")
    return retry_failed_auto_order(db, event=event)


@app.get("/integrations/salesforce/connect", response_model=SalesforceConnectResponse)
def salesforce_connect(
    current_user: UserModel = Depends(get_current_user),
) -> SalesforceConnectResponse:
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
    return _integration_response(row)


@app.delete("/integrations/{connection_id}", response_model=IntegrationConnectionResponse)
def disconnect_integration(
    connection_id: int,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> IntegrationConnectionResponse:
    row = db.get(IntegrationConnectionModel, connection_id)
    if not row or row.owner_user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Integration not found.")
    response = _integration_response(row)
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
