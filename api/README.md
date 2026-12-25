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
| `STRIPE_*` | Secret key, webhook secret, default / per-pack price IDs |
| `RESEND_*` / `ORDER_NOTIFICATION_TO` | Internal new-order email |

## Main routes

**Auth**

- `POST /auth/signup`, `POST /auth/login`, `POST /auth/verify-email`, `POST /auth/resend-verification`, `POST /auth/guest`, `POST /auth/logout`, `GET /auth/me`

**Catalog / health**

- `GET /health`
- `GET /gifts` — cookie packs with live Stripe unit amounts

**Prospects / dashboard**

- `GET|POST /prospects`, `GET|PATCH /prospects/{id}` — list accepts `q` (name/email) and `deal_status` (`open|won|lost`)
- `GET /dashboard/summary` — includes gifted vs ungifted close-rate counts
- `GET /dashboard/needs-attention` — unpaid, no-address, just-shipped (owner-scoped, capped)
- `GET|POST|PATCH|DELETE /note-templates` — per-user saved cookie-note templates (max 20)

**Gift orders**

- `POST /gift-orders` — create; charges the card on file, or returns a Checkout URL. A 409 while the charge is being confirmed keeps the order and names it: `{"detail": {"message": "We're confirming a payment for this order. Try again in a few minutes.", "order_id": 12}}`
- `GET /gift-orders`, `GET /gift-orders/{id}` — every order response has `payment_state`: `paid`, `confirming`, `declined`, `needs_checkout`, `awaiting_address` or `canceled`. `awaiting_address` means the recipient was asked (emailed, or holds a redeem code because there is no email) and payment waits for the address, even if the card on file was removed since: the card is charged then, or the seller is emailed to complete checkout. A waiting order whose recipient hasn't been asked yet is `needs_checkout`
- `GET /gift-orders/expired-address-requests` — orders canceled when their address link expired
- `POST /gift-orders/{id}/resend-address` — email a new address link
- `POST /gift-orders/{id}/checkout` — Complete checkout: places the unpaid order again (charges the card on file or sends the address request, `checkout_url: null`), or opens Checkout after a decline or with no card. Returns the order with `checkout_url`. 409 while a saved-card charge is being confirmed
- `GET /gift-orders/import/template`, `GET /gift-orders/import/example`
- `POST /gift-orders/import` — CSV batch (size/row capped). An error after some orders were charged or are being charged keeps those orders and lists them: `{"detail": {"message": "…", "order_ids": [12, 13]}}`

**Public address request** (no session; token in URL)

- `GET|POST /public/address-requests/{token}` — expires after TTL; cleared after submit/cancel/auth expiry

**Pay links** (no session; token in URL)

- `POST /public/pay/{token}` — what `/pay/{token}` on the web calls. Returns `{checkout_url, payment_state}`: the orders' open Checkout, or a new one if it expired; `checkout_url` is null when there is nothing to pay. It never charges the card on file

**Billing**

- `GET /auth/me` — includes `has_saved_card` (from our DB; no Stripe call)
- `GET /auth/me/payment-method` — `{brand, last4}` of the card on file from Stripe, or `null` (a card removed in the Stripe Dashboard is forgotten; 502 if Stripe can't be reached)
- `POST /auth/me/payment-method/setup` — Checkout in setup mode to add or replace the card on file
- `DELETE /auth/me/payment-method` — remove (detach) the card on file
- `POST /billing/checkout-sessions/{session_id}/fulfill` — the Checkout landing page fulfills the seller's own session before rendering; returns `{charged}` (true for a payment, false when it only saved the card or was a Checkout from before the saved-card release, which only emails ops). Rate-limited like order creation
- `POST /billing/webhook` — Stripe events: `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed`, `payment_intent.succeeded`, `payment_intent.payment_failed`, `payment_method.automatically_updated`. Configure the Stripe Dashboard endpoint to send all six.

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

## Payments behavior (as built)

- One path for every order (form, CSV import, MCP, CRM auto-order, Complete checkout): `place_orders` in `app/stripe_payments.py`.
- **No card on file:** one Checkout Session covers every order placed together. With address-known orders it is `mode: payment` with those orders as line items and `payment_intent_data.setup_future_usage: off_session`; with none it is `mode: setup`. Either way it saves the card. Metadata lists the line-item orders (`line_item_order_ids`) and the orders waiting on an address (`waiting_order_ids`). `custom_text.submit.message` links `/terms#saved-card`.
- **Card on file:** address-known orders are charged first with one PaymentIntent (`off_session: true`, `confirm: true`, idempotency key from the order ids, payment method, amount, currency and step); recipients waiting on an address are emailed after. The orders are claimed atomically before any Stripe call and stay marked in flight (with the key and exact request) until the charge settles; meanwhile they can't be paid again or canceled. A charge with no answer after 2 minutes is re-sent unchanged with its key (within 23 hours) or looked up in the customer's PaymentIntents created since an hour before it started (after), at most once a minute per order, from the order page, MCP lookup, Complete checkout, cancel and the hourly sweep. A claim whose request was never recorded is released after 10 minutes with one email; the key and request are recorded with a conditional UPDATE on the claim, so a released claim never sends. Stripe requests time out after 20 seconds (`STRIPE_TIMEOUT_SECONDS` in `app/stripe_payments.py`), which keeps the time between claim and record to about 4 minutes. A decline settled by webhook emails the seller. A decline sends the seller to Checkout for those orders. Errors where Stripe didn't run the charge (rate limit 503; authentication, permission, customer lookup 502) fail placement with nothing created. An idempotency error (another request with the key is running) returns 409 and keeps the order in flight. `payment_intent.succeeded` / `payment_intent.payment_failed` settle the charge through the same functions, so a lost response (connection error) is settled by the webhook and nothing happens twice.
- Fulfillment (`fulfill_checkout`) retrieves the session from Stripe with its line items, so the webhook, the landing page and the order page can all call it safely. It requires the line items and `amount_subtotal` (before discounts) to match the session's line-item orders exactly, marks only those paid, saves the card on file (detaching the one it replaces), and emails recipients waiting on an address, who then leave the session.
- A completed Checkout from before the saved-card release (session metadata `gift_order_ids`, or `purpose: save_payment_method`) is not fulfilled: ops gets one email per session (`send_ops_legacy_checkout_completed`, deduplicated in `ops_notices`) and settles it by hand. Complete checkout on its orders returns 409. Right after deploying the release, run `python -m app.jobs.expire_legacy_checkout_sessions` (dry run) and then with `--apply` to expire every open legacy session.
- A payment recorded on a canceled order keeps it canceled, sends no receipt or fulfillment, and emails ops to refund it.
- Deferred address: the order waits on `no_address` until the recipient submits, then the card on file is charged. If that fails (or there is no card), the order stays `pending_payment` and the seller gets one email linking to it. A link that expires (~7 days) cancels the order.
- A `payment_method.automatically_updated` event that changes the card brand clears the card on file and emails the seller once to add it again, so the next order goes through Checkout (Stripe: a new brand needs a new agreement before off-session charges).
- Cancel of an unpaid order **fails closed** if Stripe cannot expire its open Checkout Session (local state unchanged, HTTP 502).
- Checkout already sets `allow_promotion_codes: True` in payment mode. The app does **not** store a coupon code or env var; the seller types it in Stripe Checkout’s promo box. Charges to the card on file are at catalog price.

### Test promotion code `TEST1C` (Dashboard, test mode only)

Stripe coupons are **amount off** or **percentage off**. There is no Dashboard field that sets the charge to $0.01. Percentage-off is wrong here because the 4- and 12-cookie packs have different prices and will not land on 1¢. Use a fixed **Discount amount** of `catalog_price − $0.01` (look up the live Price under **Product catalog** / **Products**). Stripe usually will not charge $0, so do not set amount-off ≥ the pack price.

One amount-off coupon cannot leave 1¢ on both packs. Prefer **Apply to specific products** = the 4-cookie product, and test with a 4-cookie order. Create a second test coupon if you also need 1¢ on the 12-pack.

1. In the Stripe Dashboard, turn on **Test mode** (toggle). Never create `TEST1C` in live mode.
2. Open **Product catalog → Coupons** (same page as **Products → Coupons**).
3. Click **+ New** / **Create a coupon**.
4. **Type:** Discount amount (fixed). **Discount amount:** pack price minus $0.01 (USD). **Duration:** once. Optionally limit with **Apply to specific products**.
5. Enable **Use customer-facing promotion codes** and set the **Code** to `TEST1C`.
6. Restrict if the Dashboard offers it: **Limit to a specific customer** (pick your existing Stripe Customer — there is no free-text email field), **Eligible for first-time order only**, and a low redemption limit.
7. Create any **live / customer** coupon as a **separate** coupon + promotion code. Never reuse `TEST1C` in live mode.

Fulfillment checks `amount_subtotal` (before discounts), so promotion codes fulfill. See `DECISIONS.md` (promo / test codes row).

## Notes

- Session storage is database-backed (`sessions` table).
- Gift ids accepted by the API are defined in `app/config.py` (`GIFT_CATALOG`).
- Alembic migrations live in `alembic/versions/` (through `0033_ops_notices`).
- Rate limits: in-process by default; set `REDIS_URL` when running multiple workers/instances.
- Ops new-order Resend failures for paid orders are retried hourly by the Render cron `closeandkeep-notify-dead-letters` (`python -m app.jobs.notify_dead_letters`). You can also `POST /internal/jobs/notify-dead-letters` with `CRON_SECRET`.
- Saved-card charges whose answer never came are reconciled hourly by the Render cron `closeandkeep-saved-card-reconcile` (`python -m app.jobs.saved_card_reconcile`), so a lost charge at the address step never stalls unseen. You can also `POST /internal/jobs/saved-card-reconcile` with `CRON_SECRET`. It needs `STRIPE_SECRET_KEY` as well as the database and Resend settings.
- `REGIFT_WINDOW_DAYS` (default 90) skips a second auto-order to the same person inside that window.
