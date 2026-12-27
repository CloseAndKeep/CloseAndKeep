# API (FastAPI)

CloseAndKeep backend: auth, prospects, gift orders (Stripe Checkout), CSV import, public address-request links, admin fulfillment, and API keys.

## Local development

1. Create and activate a virtual environment.
2. Install dependencies:
   - `pip install -r requirements.txt`
   - For tests: `pip install -r requirements-dev.txt`
3. Copy env template:
   - `copy .env.example .env` (Windows PowerShell)
4. Set `DATABASE_URL` in `.env` (Neon connection string for shared dev/staging, or local Postgres/SQLite for tests).
5. Run migrations:
   - `python -m alembic upgrade head`
6. Run the API:
   - `python -m uvicorn app.main:app --reload --port 8000`

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest tests/ -q
```

Tests use an isolated DB and a Stripe stub (`tests/conftest.py`). They do not call live Stripe.

## Environment

See `.env.example` for the full list. Important knobs:

| Variable | Purpose |
|----------|---------|
| `DATABASE_URL` | Postgres (Neon) or SQLite for local/tests |
| `ADMIN_EMAILS` | Comma-separated emails granted `admin` on signup/login (allowlist only; no domain catch-all) |
| `SESSION_COOKIE_SECURE` | Defaults **true** when `APP_ENV=production` |
| `TRUST_PROXY` | Trust first `X-Forwarded-For` hop (set on Render) |
| `REDIS_URL` | Optional shared rate-limit store (multi-worker / multi-instance) |
| `RATE_LIMIT_AUTH_*` | Login / signup / guest IP + email buckets |
| `RATE_LIMIT_ORDER_CREATE*` / `RATE_LIMIT_ORDER_CREATE_IP*` | Gift-order create limits |
| `RATE_LIMIT_API_KEY_CREATE*` | API-key create limits |
| `CSV_IMPORT_MAX_BYTES` / `CSV_IMPORT_MAX_ROWS` | Upload caps (defaults 256 KiB / 100 rows) |
| `ADDRESS_REQUEST_TTL_DAYS` | Public address-link lifetime (default 7) |
| `PASSWORD_MIN_LENGTH` | Signup minimum password length (default 12; letter + digit required) |
| `STRIPE_*` | Secret key, publishable key, webhook secret, default / per-pack price IDs |
| `RESEND_*` / `ORDER_NOTIFICATION_TO` | Team emails, including "Ready to fulfill" |

## Main routes

**Auth**

- `POST /auth/signup`, `POST /auth/login`, `POST /auth/verify-email`, `POST /auth/resend-verification`, `POST /auth/guest`, `POST /auth/logout`, `GET /auth/me`

**Catalog / health**

- `GET /health`
- `GET /gifts` — cookie packs with live Stripe unit amounts

**Prospects / dashboard**

- `GET|POST /prospects`, `GET|PATCH /prospects/{id}` — list accepts `q` (name/email) and `deal_status` (`open|won|lost`)
- `GET /dashboard/summary` — includes gifted vs ungifted close-rate counts
- `GET /dashboard/needs-attention` — waiting on you, no-address, just-shipped (owner-scoped, capped)
- `GET|POST|PATCH|DELETE /note-templates` — per-user saved cookie-note templates (max 20)

**Gift orders**

- `POST /gift-orders` — create a draft; `review_url` is where the seller places it
- `GET /gift-orders`, `GET /gift-orders/{id}`
- `GET /gift-orders/expired-address-requests` — orders canceled when their address link expired
- `GET /gift-orders/import/template`, `GET /gift-orders/import/example`
- `POST /gift-orders/import` — CSV batch (size/row capped)

**Placing an order** (browser session of the seller who made it; API keys are refused)

- `GET /reviews/{token}` — gifts, total, card and the wording the seller agrees to
- `PUT /reviews/{token}/promo-code` — use a promo code, or take it off with an empty one
- `POST /reviews/{token}/card-setup` — open the card form
- `POST /reviews/{token}/place` — place the order; charges nothing
- `POST /reviews/{token}/card` — use another card for unpaid gifts; charges nothing
- `POST /reviews/{token}/gifts/{id}/approval`, `…/approval/check` — approve a charge the bank stopped
- `GET|PUT|DELETE /auth/me/card`, `POST /auth/me/card/setup` — the saved card

**Public address request** (no session; token in URL)

- `GET|POST /public/address-requests/{token}` — expires after TTL; cleared after submit/cancel/auth expiry

**Billing**

- `POST /billing/webhook` — Stripe events: `payment_intent.succeeded`, `setup_intent.setup_failed`, `payment_method.detached`, `payment_method.updated`, `payment_method.automatically_updated`, and `checkout.session.completed` for checkouts opened before saved cards

**API keys**

- `GET|POST /api-keys`, `DELETE /api-keys/{id}`

**Integrations (Salesforce + HubSpot)**

- `GET /integrations` — list CRM connections (includes `stage_recipes` + `token_status`)
- `GET /integrations/events` — last CRM journal events (stage hits + login expired); `?retryable=true` filters failed/held auto-orders
- `POST /integrations/events/{id}/retry` — retry a failed or held auto-order
- `GET /integrations/salesforce/connect` — OAuth authorize URL
- `GET /integrations/salesforce/callback` — OAuth callback (redirects to web)
- `POST /integrations/salesforce/events` — immediate stage-recipe webhook intake
- `POST /integrations/salesforce/sync` — poll Opportunities in recipe stages
- `POST /integrations/salesforce/check-setup` — advisory Cookie_* field + stage-label report
- `GET /integrations/hubspot/connect` — OAuth authorize URL
- `GET /integrations/hubspot/callback` — OAuth callback (redirects to web)
- `POST /integrations/hubspot/events` — immediate stage-recipe webhook intake
- `POST /integrations/hubspot/sync` — poll Deals in recipe stages
- `POST /integrations/hubspot/check-setup` — advisory cookie_* property + stage-label report
- `PATCH|DELETE /integrations/{id}` — update stage recipes / disconnect

**Admin**

- `GET /admin/gift-orders`, `GET|PATCH /admin/gift-orders/{id}`
- `POST /admin/gift-orders/{id}/charge` — charge the card for one gift, right before ordering it. The only place a charge starts.

## Payments behavior (as built)

A card is charged when our team presses **Charge card** on a gift, right before placing its bakery order, and at no other time.

1. **Placed.** Each gift's price and the order's card are locked. $0.
2. **Ready.** The address is known, or arrives. The team gets a "Ready to fulfill" email. $0.
3. **Charge card.** One PaymentIntent for one gift, at its locked price. Paid → the team can order it. Declined → don't order it; the seller has 7 days to use another card.

- A gift is marked `charging` before Stripe is called, and each press has its own idempotency key, so it can't be charged twice. If Stripe's answer is lost, the gift can't be charged, ordered or canceled until we find out what happened.
- `python -m app.jobs.payments` (cron, every 10 minutes) looks up lost answers, cancels gifts whose card wasn't fixed, cancels drafts nobody placed, retries address emails and deletes cards nothing needs. It never starts a charge.
- Promo codes are created, expired and turned off in Stripe. They're checked when the order is placed, the discounted price is locked, and the code isn't looked at again. Stripe doesn't count these uses, so codes with a use limit, a customer, a minimum, a first-order rule or specific products are refused, and so are codes that take a gift below 50¢. One gift per order; not on CSV files.
- Code: `app/placements.py` (placing), `app/promo_codes.py` (codes), `app/charges.py` (charging), `app/cards.py` (cards).

## Notes

- Session storage is database-backed (`sessions` table).
- Gift ids accepted by the API are defined in `app/config.py` (`GIFT_CATALOG`).
- Alembic migrations live in `alembic/versions/` (through `0031_drop_monthly_billing`).
- Rate limits: in-process by default; set `REDIS_URL` when running multiple workers/instances.
- Ops new-order Resend failures for paid orders are retried hourly by the Render cron `closeandkeep-notify-dead-letters` (`python -m app.jobs.notify_dead_letters`). You can also `POST /internal/jobs/notify-dead-letters` with `CRON_SECRET`.
- `REGIFT_WINDOW_DAYS` (default 90) skips a second auto-order to the same person inside that window.
