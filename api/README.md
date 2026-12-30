# API (FastAPI)

CloseAndKeep backend: auth, prospects, gift orders, cards and charges, CSV import, public address-request links, admin fulfillment, and API keys.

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
| `SESSION_TTL_DAYS` | Days away before someone must log in again (default 30) |
| `SESSION_RENEW_AFTER_HOURS` | How often using the site renews the login (default 24) |
| `TRUST_PROXY` | Trust first `X-Forwarded-For` hop (set on Render) |
| `REDIS_URL` | Optional shared rate-limit store (multi-worker / multi-instance) |
| `RATE_LIMIT_AUTH_*` | Login / signup requests per IP |
| `RATE_LIMIT_MAGIC_LINK_EMAIL*` | Login-link emails to one address per 15 minutes (default 5 from one IP, 20 in total) |
| `RATE_LIMIT_LOGIN_CODE_EMAIL` | Login codes tried for one address per day (default 20) |
| `RATE_LIMIT_ORDER_CREATE*` / `RATE_LIMIT_ORDER_CREATE_IP*` | Gift-order create limits |
| `RATE_LIMIT_API_KEY_CREATE*` | API-key create limits |
| `CSV_IMPORT_MAX_BYTES` / `CSV_IMPORT_MAX_ROWS` | Upload caps (defaults 256 KiB / 100 rows) |
| `ADDRESS_REQUEST_TTL_DAYS` | Public address-link lifetime (default 7) |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | Sign in with Google; setup in `docs/google-sign-in.md` |
| `MICROSOFT_CLIENT_ID` / `MICROSOFT_CLIENT_SECRET` | Sign in with Microsoft; setup in `docs/microsoft-sign-in.md`. The secret expires |
| `STRIPE_*` | Secret key, publishable key, webhook secret, default / per-pack price IDs |
| `RESEND_*` / `ORDER_NOTIFICATION_TO` | Internal new-order email |

## Main routes

**Auth**

- `POST /auth/logout`, `GET /auth/me`
- `POST /auth/magic-link` — emails a one-time login link and 6-digit code; `POST /auth/magic-link/confirm` uses the link and `POST /auth/magic-link/code` uses the code (both log in, or answer `details_required` when someone new still owes a name and company)
- `GET /auth/signup/details` — what we know about the unfinished sign-up in this browser; `POST /auth/signup/details` adds the name and company and creates the account
- `{provider}` is `google` or `microsoft`
- `GET /auth/{provider}/start` — redirects to the provider; `GET /auth/{provider}/callback` — signs in and redirects to web
- `POST /auth/{provider}/link` — signed-in user connects the provider (returns its URL); `POST /auth/{provider}/disconnect` removes it. Both need a login in the last 5 minutes

**Catalog / health**

- `GET /health`
- `GET /gifts` — cookie packs with live Stripe unit amounts

**Prospects / dashboard**

- `GET|POST /prospects`, `GET|PATCH /prospects/{id}` — list accepts `q` (contains match on name or email), `deal_status` (`open|won|lost`) and `limit` (1–100, newest first). `POST` with a name and email the seller already has (name ignoring case and extra spaces) returns that prospect with `reused: true` (200); anything else creates one (201, `reused: false`). The CSV import uses the same rule.
- `GET /dashboard/summary` — includes gifted vs ungifted close-rate counts
- `GET /dashboard/needs-attention` — waiting on you, no-address, just-shipped (owner-scoped, capped)
- `GET|POST|PATCH|DELETE /note-templates` — per-user saved cookie-note templates (max 20)

**Gift orders**

- `POST /gift-orders` — create a draft; `review_url` is where the seller places it
- `GET /gift-orders`, `GET /gift-orders/{id}`
- `GET /gift-orders/expired-holds` — orders canceled when their address link expired
- `GET /gift-orders/import/template`, `GET /gift-orders/import/example`
- `POST /gift-orders/import` — CSV batch (size/row capped)

**Placing an order** (browser session of the seller who made it; API keys are refused)

- `GET /order-quote` — price and saved card for the order form, with an optional `promo_code`; saves nothing
- `POST /gift-orders/place` — create and place a gift from the order form; charges nothing
- `GET /reviews/{numbers}` — gifts, total and saved card, with an optional `promo_code`; `numbers` is one order number, or several separated by commas
- `POST /reviews/{numbers}/place` — place the orders; charges nothing
- `POST /reviews/{numbers}/card` — use another card after one didn't work; charges nothing
- `POST /gift-orders/{id}/approval`, `…/approval/check` — approve a charge the bank stopped
- `GET|PUT|DELETE /auth/me/card`, `POST /auth/me/card/setup` — the saved card

**Public address request** (no session; token in URL)

- `GET|POST /public/address-requests/{token}` — expires after TTL; cleared after submit/cancel/auth expiry

**Billing**

- `POST /billing/webhook` — Stripe events: `payment_intent.succeeded`, and `checkout.session.completed` for checkouts opened before saved cards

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

- `GET /admin/gift-orders` (`status`, one or several separated by commas; `search`), `GET /admin/gift-orders/counts`
- `GET|PATCH /admin/gift-orders/{id}` — edit an order. Setting `status` only changes the label: it never charges, refunds, emails or cancels.
- `POST /admin/gift-orders/{id}/cancel` — cancel an order so it can't be charged. Doesn't refund.
- `POST /admin/gift-orders/{id}/tell-seller` — mark a gift `shipped` or `delivered` and email its seller.
- `POST /admin/gift-orders/{id}/charge` — charge the card for one gift, right before ordering it. The only place a charge starts.
- `GET|POST /admin/promo-codes`, `PATCH /admin/promo-codes/{id}` — list and make promo codes, and change when one ends

## Payments behavior (as built)

A card is charged when our team presses **Charge card** on a gift, right before placing its bakery order, and at no other time.

1. **Placed.** The order's price and card are locked, and the team gets the new-order email. $0.
2. **Ready.** The address is known, or arrives. If it arrives later, the team gets the email again. $0.
3. **Charge card.** One PaymentIntent for one gift, at its locked price. Paid → the team can order it. Declined → don't order it until the seller adds a card that works.

- A gift is marked `charging` before Stripe is called, and Stripe charges each idempotency key once, so it can't be charged twice. If Stripe's answer is lost, the gift can't be ordered or canceled. Press **Charge card** again to look it up.
- We store the card's id, the price and the latest charge's id on the order. The card's brand, the date and the decline reason come from Stripe when a page needs them.
- Code: `app/orders.py` (placing), `app/charges.py` (charging), `app/cards.py` (cards).

## Notes

- Session storage is database-backed (`sessions` table).
- Gift ids accepted by the API are defined in `app/config.py` (`GIFT_CATALOG`).
- Alembic migrations live in `alembic/versions/` (through `0039_promo_codes`).
- Rate limits: in-process by default; set `REDIS_URL` when running multiple workers/instances.
- Ops new-order Resend failures are retried hourly by the Render cron `closeandkeep-notify-dead-letters` (`python -m app.jobs.notify_dead_letters`). You can also `POST /internal/jobs/notify-dead-letters` with `CRON_SECRET`.
- `REGIFT_WINDOW_DAYS` (default 90) skips a second auto-order to the same person inside that window.
