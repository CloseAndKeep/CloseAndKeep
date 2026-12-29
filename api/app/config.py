from pydantic import BaseModel
from dotenv import load_dotenv
import os


load_dotenv()


def _env_bool(name: str, default: str) -> bool:
    return os.getenv(name, default).lower() == "true"


def _default_session_cookie_secure() -> str:
    # Fail closed in production: HTTPS-only cookies unless explicitly overridden.
    env = os.getenv("APP_ENV", "development").lower()
    return "true" if env == "production" else "false"


class Settings(BaseModel):
    app_name: str = os.getenv("APP_NAME", "CloseAndKeep API")
    app_env: str = os.getenv("APP_ENV", "development")
    api_base_url: str = os.getenv("API_BASE_URL", "http://localhost:8000")
    web_base_url: str = os.getenv("WEB_BASE_URL", "http://localhost:3000")
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./closeandkeep.db")
    session_cookie_name: str = os.getenv("SESSION_COOKIE_NAME", "closeandkeep_session")
    session_cookie_secure: bool = _env_bool(
        "SESSION_COOKIE_SECURE", _default_session_cookie_secure()
    )
    # People stay logged in until they are away this long. The renewal time limits
    # database writes. Both match Auth.js: https://authjs.dev/reference/core#session
    session_ttl_days: int = int(os.getenv("SESSION_TTL_DAYS", "30"))
    session_renew_after_hours: int = int(os.getenv("SESSION_RENEW_AFTER_HOURS", "24"))
    admin_emails: set[str] = {
        email.strip().lower()
        for email in os.getenv("ADMIN_EMAILS", "").split(",")
        if email.strip()
    }
    stripe_secret_key: str = os.getenv("STRIPE_SECRET_KEY", "")
    # Sent to the browser with each card form; safe to share.
    stripe_publishable_key: str = os.getenv("STRIPE_PUBLISHABLE_KEY", "")
    stripe_webhook_secret: str = os.getenv("STRIPE_WEBHOOK_SECRET", "")
    # Default one-time price when a per-pack price env var is not set.
    stripe_price_id: str = os.getenv("STRIPE_PRICE_ID", "")
    resend_api_key: str = os.getenv("RESEND_API_KEY", "")
    resend_from: str = os.getenv("RESEND_FROM", "Agent@closeandkeep.com")
    # Comma-separated inboxes for new-order ops alerts.
    order_notification_to: list[str] = [
        email.strip().lower()
        for email in os.getenv(
            "ORDER_NOTIFICATION_TO",
            "agent@closeandkeep.com",
        ).split(",")
        if email.strip()
    ]
    cors_origins: list[str] = [
        origin.strip()
        for origin in os.getenv(
            "CORS_ORIGINS",
            "http://localhost:3000,http://127.0.0.1:3000",
        ).split(",")
        if origin.strip()
    ]
    # Sliding-window limits for API-key create and gift-order create paths.
    rate_limit_api_key_create: int = int(os.getenv("RATE_LIMIT_API_KEY_CREATE", "10"))
    rate_limit_api_key_create_window_seconds: int = int(
        os.getenv("RATE_LIMIT_API_KEY_CREATE_WINDOW_SECONDS", "3600")
    )
    rate_limit_order_create: int = int(os.getenv("RATE_LIMIT_ORDER_CREATE", "30"))
    rate_limit_order_create_window_seconds: int = int(
        os.getenv("RATE_LIMIT_ORDER_CREATE_WINDOW_SECONDS", "60")
    )
    rate_limit_order_create_ip: int = int(os.getenv("RATE_LIMIT_ORDER_CREATE_IP", "60"))
    rate_limit_order_create_ip_window_seconds: int = int(
        os.getenv("RATE_LIMIT_ORDER_CREATE_IP_WINDOW_SECONDS", "60")
    )
    # Card forms opened, so our form can't be used to test stolen cards.
    rate_limit_card_setup: int = int(os.getenv("RATE_LIMIT_CARD_SETUP", "30"))
    rate_limit_card_setup_ip: int = int(os.getenv("RATE_LIMIT_CARD_SETUP_IP", "60"))
    rate_limit_card_setup_window_seconds: int = int(
        os.getenv("RATE_LIMIT_CARD_SETUP_WINDOW_SECONDS", "3600")
    )
    # Auth endpoints (login / signup), per IP.
    rate_limit_auth_ip: int = int(os.getenv("RATE_LIMIT_AUTH_IP", "30"))
    rate_limit_auth_ip_window_seconds: int = int(
        os.getenv("RATE_LIMIT_AUTH_IP_WINDOW_SECONDS", "60")
    )
    # Login-link emails to one address: from one IP, then from everyone together.
    rate_limit_magic_link_email: int = int(os.getenv("RATE_LIMIT_MAGIC_LINK_EMAIL", "5"))
    rate_limit_magic_link_email_total: int = int(
        os.getenv("RATE_LIMIT_MAGIC_LINK_EMAIL_TOTAL", "20")
    )
    rate_limit_magic_link_email_window_seconds: int = int(
        os.getenv("RATE_LIMIT_MAGIC_LINK_EMAIL_WINDOW_SECONDS", "900")
    )
    # Login codes tried for one address per day, across all its emails.
    rate_limit_login_code_email: int = int(os.getenv("RATE_LIMIT_LOGIN_CODE_EMAIL", "20"))
    # Shared rate-limit store for multi-worker / multi-instance deploys.
    # When unset, counters stay in-process (fine for a single uvicorn worker).
    redis_url: str = os.getenv("REDIS_URL", "").strip()
    # When true, trust the first X-Forwarded-For hop (only behind a proxy that
    # overwrites that header). Leave false for direct exposure.
    trust_proxy: bool = _env_bool("TRUST_PROXY", "false")
    # CSV import caps (bytes of upload body, and max data rows after parse).
    csv_import_max_bytes: int = int(os.getenv("CSV_IMPORT_MAX_BYTES", str(256 * 1024)))
    csv_import_max_rows: int = int(os.getenv("CSV_IMPORT_MAX_ROWS", "100"))
    # Profile photo upload cap (stored in the users table for MVP).
    avatar_max_bytes: int = int(os.getenv("AVATAR_MAX_BYTES", str(2 * 1024 * 1024)))
    # Days an address-request link stays valid.
    address_request_ttl_days: int = int(os.getenv("ADDRESS_REQUEST_TTL_DAYS", "7"))
    # Hours after the first address-request email before a follow-up is sent.
    address_request_followup_hours: int = int(
        os.getenv("ADDRESS_REQUEST_FOLLOWUP_HOURS", "72")
    )
    # Do not auto-order another gift to the same person within this many days.
    regift_window_days: int = int(os.getenv("REGIFT_WINDOW_DAYS", "90"))
    # Shared secret for POST /internal/jobs/* (Render cron or manual trigger).
    cron_secret: str = os.getenv("CRON_SECRET", "").strip()
    # Sign in with Google (OAuth client of type "Web application").
    google_client_id: str = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    google_client_secret: str = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    # Sign in with Microsoft (Entra app registration).
    microsoft_client_id: str = os.getenv("MICROSOFT_CLIENT_ID", "").strip()
    microsoft_client_secret: str = os.getenv("MICROSOFT_CLIENT_SECRET", "").strip()
    # Salesforce Connected App + cookie-reminder webhooks.
    salesforce_client_id: str = os.getenv("SALESFORCE_CLIENT_ID", "").strip()
    salesforce_client_secret: str = os.getenv("SALESFORCE_CLIENT_SECRET", "").strip()
    salesforce_redirect_uri: str = os.getenv(
        "SALESFORCE_REDIRECT_URI",
        "",
    ).strip()
    salesforce_login_url: str = os.getenv(
        "SALESFORCE_LOGIN_URL", "https://login.salesforce.com"
    ).strip().rstrip("/")
    salesforce_webhook_secret: str = os.getenv("SALESFORCE_WEBHOOK_SECRET", "").strip()
    # Opportunity custom fields for gift note + shipping (create in Salesforce).
    salesforce_cookie_note_field: str = os.getenv(
        "SALESFORCE_COOKIE_NOTE_FIELD", "Cookie_Note__c"
    ).strip()
    salesforce_cookie_company_field: str = os.getenv(
        "SALESFORCE_COOKIE_COMPANY_FIELD", "Cookie_Company__c"
    ).strip()
    salesforce_cookie_street_field: str = os.getenv(
        "SALESFORCE_COOKIE_STREET_FIELD", "Cookie_Street__c"
    ).strip()
    salesforce_cookie_street2_field: str = os.getenv(
        "SALESFORCE_COOKIE_STREET2_FIELD", "Cookie_Street2__c"
    ).strip()
    salesforce_cookie_city_field: str = os.getenv(
        "SALESFORCE_COOKIE_CITY_FIELD", "Cookie_City__c"
    ).strip()
    salesforce_cookie_state_field: str = os.getenv(
        "SALESFORCE_COOKIE_STATE_FIELD", "Cookie_State__c"
    ).strip()
    salesforce_cookie_postal_code_field: str = os.getenv(
        "SALESFORCE_COOKIE_POSTAL_CODE_FIELD", "Cookie_Postal_Code__c"
    ).strip()
    # Legacy single-blob field; used when structured street/city/state/zip are blank.
    salesforce_cookie_address_field: str = os.getenv(
        "SALESFORCE_COOKIE_ADDRESS_FIELD", "Cookie_Address__c"
    ).strip()
    # HubSpot private app / OAuth app + cookie-reminder webhooks.
    hubspot_client_id: str = os.getenv("HUBSPOT_CLIENT_ID", "").strip()
    hubspot_client_secret: str = os.getenv("HUBSPOT_CLIENT_SECRET", "").strip()
    hubspot_redirect_uri: str = os.getenv("HUBSPOT_REDIRECT_URI", "").strip()
    hubspot_webhook_secret: str = os.getenv("HUBSPOT_WEBHOOK_SECRET", "").strip()
    # Deal custom properties for gift note + shipping (create in HubSpot).
    hubspot_cookie_note_property: str = os.getenv(
        "HUBSPOT_COOKIE_NOTE_PROPERTY", "cookie_note"
    ).strip()
    hubspot_cookie_company_property: str = os.getenv(
        "HUBSPOT_COOKIE_COMPANY_PROPERTY", "cookie_company"
    ).strip()
    hubspot_cookie_street_property: str = os.getenv(
        "HUBSPOT_COOKIE_STREET_PROPERTY", "cookie_street"
    ).strip()
    hubspot_cookie_street2_property: str = os.getenv(
        "HUBSPOT_COOKIE_STREET2_PROPERTY", "cookie_street2"
    ).strip()
    hubspot_cookie_city_property: str = os.getenv(
        "HUBSPOT_COOKIE_CITY_PROPERTY", "cookie_city"
    ).strip()
    hubspot_cookie_state_property: str = os.getenv(
        "HUBSPOT_COOKIE_STATE_PROPERTY", "cookie_state"
    ).strip()
    hubspot_cookie_postal_code_property: str = os.getenv(
        "HUBSPOT_COOKIE_POSTAL_CODE_PROPERTY", "cookie_postal_code"
    ).strip()
    # Legacy single-blob property; used when structured street/city/state/zip are blank.
    hubspot_cookie_address_property: str = os.getenv(
        "HUBSPOT_COOKIE_ADDRESS_PROPERTY", "cookie_address"
    ).strip()
    # Fernet key for encrypting CRM OAuth tokens at rest.
    integration_token_fernet_key: str = os.getenv("INTEGRATION_TOKEN_FERNET_KEY", "").strip()


# Canonical cookie-pack catalog. This is the single source of truth for which
# gift ids the API will accept; anything not listed here is rejected before it
# can reach Stripe.
GIFT_CATALOG: tuple[dict[str, object], ...] = ({"id": "cookies-4", "cookie_count": 4},)

# The one product. Every order is this pack, so no request carries a pack.
GIFT_ID: str = str(GIFT_CATALOG[0]["id"])

_GIFT_PRICE_ENV_KEYS: dict[str, str] = {
    "cookies-4": "STRIPE_PRICE_COOKIES_4",
}


def gift_cookie_count(gift_id: str) -> int | None:
    for item in GIFT_CATALOG:
        if str(item["id"]) == gift_id:
            return int(item["cookie_count"])
    return None


def stripe_price_for_gift(gift_id: str) -> str:
    env_key = _GIFT_PRICE_ENV_KEYS.get(gift_id)
    if env_key:
        specific = os.getenv(env_key, "").strip()
        if specific:
            return specific
    return settings.stripe_price_id


settings = Settings()
