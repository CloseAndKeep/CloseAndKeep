# DECISIONS.md

# CloseAndKeep - Technical decisions

Last updated: 2026-12-24

## Architecture direction

- Hosting model: **split hosting**
- Frontend: **Next.js 14** on **Vercel**
- Backend: **FastAPI (Python)**
- API hosting: **Render** (primary choice for MVP simplicity)
- Database: **Neon Postgres**
- Email provider: **Resend**
- Auth approach: **app-managed sessions** (server-side sessions via secure HttpOnly cookie)
- Billing model: **one-time payment per gift order** (Stripe Checkout in `mode: payment`). **Subscriptions are not used in the MVP.**

## Billing model (locked: one-time payments)

CloseAndKeep charges **per gift order**, not via subscription. When a user submits a gift order, the API creates a Stripe Checkout session in `mode: payment`; the order stays
`pending_payment` until Stripe confirms payment (via webhook, with a fetch-time fallback that
re-checks the Checkout session), at which point it moves to `queued` for fulfillment.

- No subscription tiers, no weekly order caps, no billing portal are in scope for the MVP.
- The unused `users.subscription_status` / `users.subscription_plan` scaffolding columns were
  removed (migration `0007`). `users.stripe_customer_id` is kept and is now populated the first
  time a user checks out, so their orders group under one Stripe customer. Reintroduce
  subscription columns if/when a recurring plan is introduced.

## Security and payments hardening (2026-07)

Locked behaviors after medium-severity review:

| Area | Decision |
|------|----------|
| CSV import | Cap upload size (`CSV_IMPORT_MAX_BYTES`, default 256 KiB) and data rows (`CSV_IMPORT_MAX_ROWS`, default 100). |
| Fulfill amounts | Before marking paid, reject Checkout `amount_total` that **exceeds** the sum of catalog Stripe prices for linked orders (amounts below catalog are allowed for promos). Over-amount → do not advance payment state (webhook still returns 200 so Stripe does not retry forever). |
| Promo / test codes | Checkout already has `allow_promotion_codes`. Create the 1¢ test promotion code `TEST1C` in the Stripe Dashboard **test mode only** (coupon is fixed **Discount amount** = catalog price − 1¢; Stripe has no “set charge to $0.01” field). No app env var. Keep live/customer coupons as a **separate** coupon + code; never reuse `TEST1C` in live mode. Runbook: `api/README.md` Payments behavior. |
| Cancel before payment | Expire the order's open Checkout Session first, and fail closed (502) if Stripe can't. If the card was already charged, return 409 and don't refund; if the payment is still processing, return 502. Other unpaid orders on a shared CSV checkout get a new session. |
| Rate limits | Prefer shared store via `REDIS_URL` when scaling workers/instances; in-process limiter is fine for single-worker Render. |
| Address tokens | Tokens expire after `ADDRESS_REQUEST_TTL_DAYS` (default 7). Cleared after use or cancel. An expired link cancels an order still waiting on its address. |
| Passwords | Min length `PASSWORD_MIN_LENGTH` (default 12); must include a letter and a digit. Duplicate signup returns a generic 400 (`unable to create account`) — no email enumeration. |
| Session cookie | `SESSION_COOKIE_SECURE` defaults to **true** when `APP_ENV=production` (override explicitly for local HTTP). |
| Gift catalog (web) | Pack ids/labels live in `web/lib/gift-catalog.ts`; live prices from `GET /gifts`. |
| Web client | Dashboard/domain screens use shared `apiFetch` from `web/lib/api.ts` (credentials + consistent errors). |

## Why these choices

- Split hosting keeps frontend and API independently scalable.
- FastAPI fits current team familiarity with Python and speeds MVP delivery.
- Render keeps backend deploys and environment setup simple for first production launches.
- Neon gives fast setup, managed Postgres, and a clean developer workflow.
- Resend offers simple transactional email integration for MVP notifications.
- App-managed session auth keeps control in-app and supports straightforward logout and session invalidation behavior.
- Amount checks and fail-closed cancel prevent local state from diverging from Stripe money movement.
- Redis-backed rate limits avoid per-process counters when running more than one worker or instance.

## Implementation order (historical / complete for MVP core)

1. Scaffold backend service (`api/`) with FastAPI app, env loading, health route.
2. Connect Neon Postgres and set up migrations (Alembic).
3. Implement app-managed session auth (signup/login/logout/session check).
4. Wire frontend auth calls to backend and protect dashboard routes.
5. Configure Resend for the internal new-order notification (customer status / auth emails deferred).
6. Deploy frontend to Vercel and backend to Render with staging env vars.
7. Gift orders + Stripe Checkout + admin fulfillment + CSV import + address-request flow.
8. Medium hardening (caps, amount verification, Redis rate limits, token TTL, password policy).

## Schema notes

- Alembic revisions through `0012_salesforce_integrations` (CRM connections, prospect CRM ids, reminder events).
- API keys: `0010_api_keys` — user-scoped keys for programmatic create paths.

## CRM integrations (2026-07)

- **CRMs:** Salesforce first; HubSpot uses the same trigger pattern.
- **Trigger:** Opportunity/Deal stage matches configured name (default **Demo Completed**).
- **Timing:** Reminder email to the connected salesperson is sent **immediately**.
- **CTA:** Deep link to `/orders/new?prospect_id=…&from=sf_reminder` (Salesforce) or `from=hs_reminder` (HubSpot) with note prompt.
- **Intake:** `POST /integrations/{salesforce|hubspot}/events` (webhook secret) preferred; `POST /integrations/{salesforce|hubspot}/sync` polls as fallback.
- OAuth tokens encrypted at rest with `INTEGRATION_TOKEN_FERNET_KEY`.
- v1: one CRM org/portal connection per CloseAndKeep user (no shared team connections).

## CRM cookie note + address → auto-order (2026-08)

- **Custom fields:** Salesforce Opportunity `Cookie_Note__c` / `Cookie_Company__c` / `Cookie_Street__c` / `Cookie_City__c` / `Cookie_State__c` / `Cookie_Postal_Code__c` (optional `Cookie_Street2__c`); HubSpot deal `cookie_note` / `cookie_company` / `cookie_street` / `cookie_city` / `cookie_state` / `cookie_postal_code` (optional `cookie_street2`). Env-overridable. Legacy `Cookie_Address__c` / `cookie_address` is still read if the split fields are blank.
- **First OAuth connect** enables `auto_order_enabled` with default pack `cookies-4`.
- **Auto-order:** uses CRM note (or default thank-you note); street+city+state+ZIP present → `pending_payment`; blank address → existing address-request flow.
- Webhook payloads may include optional `cookie_note`, `cookie_company`, and `cookie_street` / `cookie_city` / `cookie_state` / `cookie_postal_code` (or legacy `cookie_address`).
- Custom CRMs use API keys + `POST /gift-orders` with `note` and structured shipping fields (no OAuth adapter). Auto-order-on-stage remains OAuth-only; custom CRMs use a Send cookies button.

## Gift note length (2026-11)

- Cap gift notes at **150 characters** (`GIFT_NOTE_MAX_LENGTH`) to match Crumbl’s printed gift-note / checkout field. Website + CSV reject longer notes; CRM auto-order truncates. DB columns stay `String(1000)` so older rows remain valid. CSV preferred header is **Note: 150 char** (Comment / Gift note still alias).

## Monthly billing removed (2026-12)

- **Removed:** monthly billing (`owed` orders charged to a saved card at month end), the max spending limit, the setup-mode card save on Profile, the `/billing` page, and the month-end Render cron. Migration `0031_drop_monthly_billing` drops `users.billing_mode`, `users.max_spending_cents`, `users.spending_limit_notified_at`, and `gift_orders.billing_period`.
- **Why:** gifts shipped before the month-end charge, so a failed charge left us unable to collect. The spending limit only capped that monthly balance.
- **Next:** every order (single order, CSV import, MCP) moves to one saved-card payment path, built in later PRs. `users.stripe_customer_id` and `users.stripe_default_payment_method_id` are kept for it.

## Card holds removed (2026-12)

- **Removed:** the manual-capture Checkout for ask-the-recipient orders (`capture_method=manual`, `defer_capture`), the `authorized` payment status, capture on address submit, releasing the hold on cancel or decline, the `payment_intent.canceled` webhook, and the seller "hold expired" email. Payment statuses are `pending`, `paid` and `canceled`. No migration.
- **Why:** a hold can be captured only once and lapses after about 7 days ([Stripe: place a hold on a payment method](https://docs.stripe.com/payments/place-a-hold-on-a-payment-method)). Multicapture and extended authorizations are IC+ only.
- **Kept:** the recipient link and redeem code, the 7-day link expiry (an expired link cancels the order), the recipient follow-up email, and **Resend** on expired links, which now emails a new link.
- **Next:** ask-the-recipient orders are paid after the address arrives. See Pay links.

## Pay links (2026-12)

- **Ask-the-recipient orders:** the recipient is emailed as soon as the order is placed, before any payment. When the address arrives (link, redeem code or admin), the seller is emailed a link to pay. Nothing ships until it is paid for. The recipient may send an address for a gift the seller never pays for; saved cards will close that gap.
- **What:** that email, the MCP `confirm_gift_order` tool and the CRM auto-order email link to `{WEB_BASE_URL}/pay/{token}`, which sends the seller on to Stripe Checkout. The website and `POST /gift-orders` still use the Stripe URL: the website redirects right away, and the published API docs tell clients to expect a Stripe URL.
- **Why:** the link is on our domain, and it outlives Checkout, which expires after 24 hours at most ([Stripe: create a Checkout Session](https://docs.stripe.com/api/checkout/sessions/create) > `expires_at`). The card is still entered on Stripe's page.
- **One Checkout at a time:** the link reuses the open Checkout and starts a new one only after it expired, with the orders' rows locked so two opens can't each start one. If a completed Checkout's payment hasn't settled, it shows "confirming".
- **Token:** `gift_orders.pay_token` (migration `0032`), random, shared by the orders in one Checkout. An order that gets its own Checkout later gets its own token.
- **The page is a client page, like `/ship`,** not a server redirect: it can wait out a cold API and show paid or canceled orders. It is not indexed.
- **CSV import** emails recipients after the response is sent, two per second, to stay under Resend's limit.
- **No saved cards.** They come back with organizations (a card on the org or the individual, charged when the address arrives).
