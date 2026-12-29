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
| Login methods | Emailed 6-digit code or link, Google, or Microsoft. There are no passwords: the routes and the forms were removed. |
| Email login links | Expire after 10 minutes and work once; only a hash is stored. Opening one in another browser asks for the email it was sent to. Sources: `docs/google-sign-in.md`. The emailed page needs a click, because email scanners open links. Someone new is asked for a name and company before the account is created. |
| One login page | `/login` is for everyone; there is no separate signup form. Every account has a name and company, so someone new who confirmed their email is sent to `/signup` to add them, and the account is created only then. Until then the API keeps an unfinished sign-up for 2 hours, as Clerk does. Sources: `docs/google-sign-in.md`. |
| Email login codes | The same email has a 6-digit code, so people can read it on a phone and log in on a laptop. It expires after 10 minutes, works once, and works only in the browser that asked. 5 tries per code and 20 per address per day; after that the link still works. Stored with scrypt because 6 digits are easy to guess from a plain hash. Sources: `docs/google-sign-in.md`. |
| Google sign-in | Added to app-managed sessions instead of moving to an auth provider. Match accounts by Google `sub`; link or create by email only when Google controls the address (Gmail or Workspace). Otherwise the person uses email and connects Google from Profile, so we never need a separate verification email. Details: `docs/google-sign-in.md`. |
| Microsoft sign-in | Match accounts by Microsoft `sub`. Link or create by email only when Microsoft verified it (`xms_edov`, or a personal account), because any Microsoft admin can fake it. Otherwise the person uses Google or email and connects Microsoft from Profile. No codes. The client secret expires after 24 months at most. Details and sources: `docs/microsoft-sign-in.md`. |
| Session length | 30 days, renewed at most once a day while the person uses the site, with no fixed end. These are the [Auth.js defaults](https://authjs.dev/reference/core#session). NIST suggests a full login at least every 30 days; we do not force one because every login needs an email or Google. Adding or removing Google still needs a login in the last 5 minutes. |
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
8. Medium hardening (caps, amount verification, Redis rate limits, token TTL).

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

## Guest mode removed (2026-12)

- Everyone needs an account. The login button, `POST /auth/guest`, and all guest checks are gone.
- Migration `0033_end_guest_sessions` ends open guest sessions, because without the checks they would act as full accounts. Old guest users and their orders stay so the orders can ship.

## Monthly billing removed (2026-12)

- **Removed:** monthly billing (`owed` orders charged to a saved card at month end), the max spending limit, the setup-mode card save on Profile, the `/billing` page, and the month-end Render cron. Nothing reads or writes `users.billing_mode`, `users.max_spending_cents`, `users.spending_limit_notified_at` or `gift_orders.billing_period` any more. The columns are dropped in a separate, later deploy, because migrations run while the old code is still live.
- **Why:** gifts shipped before the month-end charge, so a failed charge left us unable to collect. The spending limit only capped that monthly balance.
- **Next:** every order (single order, CSV import, MCP) moves to one saved-card payment path, built in later PRs. `users.stripe_customer_id` and `users.stripe_default_payment_method_id` are kept for it.

## Card holds removed (2026-12)

- **Removed:** the manual-capture Checkout for ask-the-recipient orders (`capture_method=manual`, `defer_capture`), the `authorized` payment status, capture on address submit, releasing the hold on cancel or decline, and the `payment_intent.canceled` webhook. Payment statuses are `pending`, `paid` and `canceled`. No migration.
- **Why:** a hold can be captured only once and lapses after about 7 days ([Stripe: place a hold on a payment method](https://docs.stripe.com/payments/place-a-hold-on-a-payment-method)). Multicapture and extended authorizations are IC+ only.
- **Kept:** the recipient link and redeem code, the 7-day link expiry (an expired link cancels the order), the recipient follow-up email, and the email telling the seller a link expired. **Resend** was removed: the seller places a new order instead.
- **Next:** ask-the-recipient orders get the saved-card payment path in the next PR. Until it lands they are created unpaid with no payment step.
