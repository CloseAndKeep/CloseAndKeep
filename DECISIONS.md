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
- Billing model: **payment per gift order, charged to the card saved in Stripe Checkout** (see "Saved-card payment path" below). **Subscriptions are not used in the MVP.**

## Billing model (locked: one-time payments)

CloseAndKeep charges **per gift order**, not via subscription. How each order is paid is in
"Saved-card payment path (2026-12)" below; an order stays `pending_payment` until it is paid, at
which point it moves to `queued` for fulfillment.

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
| Fulfill amounts | Superseded 2026-12: fulfillment checks the session's line items and `amount_subtotal` exactly against the orders it was created for (see "Saved-card payment path"). A mismatch does not advance payment state (webhook still returns 200 so Stripe does not retry forever). |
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
- **Next:** ask-the-recipient orders get the saved-card payment path in the next PR. Until it lands they are created unpaid with no payment step.

## Saved-card payment path (2026-12)

- **One path for every order** (website form, CSV import, MCP, CRM auto-order, and **Complete checkout** on an unpaid order): `place_orders` in `api/app/stripe_payments.py`.
- **No card on file:** one Checkout Session for everything placed together. Address-known orders are its line items in `mode: payment` with `payment_intent_data.setup_future_usage: off_session` ([Stripe: save payment details during payment](https://docs.stripe.com/payments/checkout/save-during-payment) > Save payment methods to charge them off-session). With no address-known orders it is `mode: setup` ([Stripe: set up future payments](https://docs.stripe.com/payments/checkout/save-and-reuse?payment-ui=stripe-hosted) > Create a Checkout Session). The session's metadata records which orders are its line items (`line_item_order_ids`) and which wait on an address (`waiting_order_ids`), each continuing in `_2`, `_3`, … past Stripe's 500-character value limit. Recipients waiting on an address are emailed only after the session completes.
- **Fulfillment** pays exactly the session's line items ([Stripe: fulfill orders](https://docs.stripe.com/checkout/fulfillment) > Create a fulfillment function): it retrieves the session with `line_items` (paging through more with auto-pagination) and the intent's payment method expanded, checks `status == complete` and `payment_status != unpaid`, and requires the line items (price and quantity 1 each) and `amount_subtotal` and `currency` to match the orders in `line_item_order_ids` exactly. `amount_subtotal` is before discounts, so promotion codes still fulfill. Only those orders are marked paid. The card is saved on file, waiting orders get their address email and leave the session (they no longer depend on it, and order views stop retrieving it), so no path can treat a waiting order as paid by a Checkout. The webhook (`checkout.session.completed`, `checkout.session.async_payment_succeeded`), the Checkout landing page (`POST /billing/checkout-sessions/{id}/fulfill`, [Stripe: fulfill orders](https://docs.stripe.com/checkout/fulfillment) > Trigger fulfillment on your landing page) and the order page all call it; paid status and the address email are claimed with one conditional UPDATE each, so concurrent calls act once. An open setup session already reports `no_payment_required`, hence the `status` check.
- **Delayed payment failed:** `checkout.session.async_payment_failed` leaves the orders unpaid, moves them off the dead session, and emails the seller once (the move is the claim).
- **Card on file:** one PaymentIntent with `customer`, `payment_method`, `off_session: true`, `confirm: true` ([Stripe: set up future payments](https://docs.stripe.com/payments/checkout/save-and-reuse?payment-ui=stripe-hosted) > Charge the payment method later). Its idempotency key is hashed from the order ids, payment method id, amount, currency and step (placement or address), so anything that changes the request changes the key ([Stripe: idempotent requests](https://docs.stripe.com/api/idempotent_requests)). Metadata marks the PaymentIntent as a saved-card charge, names the step (`charge_context`) and the key, and lists its orders in `gift_order_ids` (chunked the same way). The card is checked before any Stripe call. At placement the charge (or the fallback Checkout) happens **before** any recipient is emailed.
- **Charge in flight:** before any Stripe call (the customer lookup included), one conditional UPDATE claims the orders by setting `saved_card_charge_started_at` where it is unset; a request that loses the claim gets 409 "We're confirming a payment for this order. Try again in a few minutes." Before `PaymentIntent.create` the orders store the idempotency key and the exact request: customer, payment method, amount, currency and step (migration `0032`; ids and amounts, no card data). That store is one conditional UPDATE on this claim; if reconciliation released the claim first, the request isn't sent (409 when another request has claimed the orders since, otherwise not charged, with no second email). While marked, Complete checkout and admin cancel return the same 409. Settling the charge (synchronously, by webhook or by reconciliation) clears the mark with one conditional UPDATE on the key; only the first settler acts.
- **Lost charges are reconciled** ([Stripe: error handling](https://docs.stripe.com/error-handling): "retry a connection error with the same key and parameters within the first 24 hours … or reconcile it before repeating the operation"). `reconcile_saved_card_charge` runs from the order page sync, the MCP order lookup, Complete checkout and cancel once a charge is 2 minutes old, at most once a minute per order (a conditional UPDATE on `saved_card_charge_reconciled_at`, so polling can't flood Stripe). Younger than 23 hours it re-sends the stored request unchanged with its key and settles on the result. Older, it lists the customer's PaymentIntents created since an hour before the charge started (allowing for clock skew; `PaymentIntent.list`, not Search, which is eventually consistent) and matches metadata `saved_card_charge_key`: a match settles by its status; no match means nothing was charged, so the order returns to `needs_checkout` and the seller gets one "Payment needed" email. A claim whose request was never recorded (the process stopped) is released after 10 minutes, also with one email. Stripe requests time out after 20 seconds (the SDK has no per-request timeout, so the HTTP client's applies to all), which keeps claim-to-record to about 4 minutes, well inside those 10. The hourly Render cron `closeandkeep-saved-card-reconcile` runs the same reconciliation over every order still marked, so a lost charge nobody looks at (for example at the address step) still settles.
- **Errors** ([Stripe: error handling](https://docs.stripe.com/error-handling)): `CardError` and `InvalidRequestError` are declines (`saved_card_declined_at` is set). At placement the seller goes to Checkout for those orders; after an address arrives the order stays `pending_payment` and the seller gets one email. `APIConnectionError`, `APIError` and a non-`succeeded` status leave the outcome unknown: the in-flight mark stays until the `payment_intent.*` webhook or reconciliation settles it. `IdempotencyError` means another request with the key is still running: the mark stays and the caller gets 409 (a new order is kept, not deleted, and the 409 detail names it: `{"message", "order_id"}` from `POST /gift-orders`, `{"message", "order_ids"}` from the import). `RateLimitError` (503), `AuthenticationError`, `PermissionError` and any Stripe error before the PaymentIntent is created (502) mean nothing was charged: placement fails cleanly and the new orders are deleted; after an address arrives the seller is emailed. A failed charge is never retried automatically (re-sending a lost request with its key is not a new charge).
- **Settling saved-card charges:** `payment_intent.succeeded` and `payment_intent.payment_failed` settle them through the same functions as the synchronous result ([Stripe: payment status updates](https://docs.stripe.com/payments/payment-intents/verifying-status) > Monitor a PaymentIntent with webhooks). Whenever the webhook, not the synchronous call, is first to settle a decline, the seller gets one "Payment needed" email, whatever the step: they are no longer waiting on the request (MCP, CRM, import, or they left the page). PaymentIntents created by Checkout carry no saved-card marker and are left to Checkout fulfillment.
- **Canceling a waiting order:** when a cancel finds the order's Checkout completed and fulfills it, the order being canceled gets no address request. A recipient's decline of a waiting order (never a line item) doesn't depend on Stripe: the order leaves the session locally, and the session is expired only when no other uncanceled order uses it; a Stripe error is logged and the decline goes ahead.
- **Card removed in the Dashboard:** `GET /auth/me/payment-method` on `resource_missing` forgets the card on file and returns null.
- **Checkouts from before this release** (recognized by the session metadata only the previous release wrote: `gift_order_ids` on its order Checkouts, or `purpose: save_payment_method` on its monthly-billing card setup; current Checkouts write neither. Old hold sessions used manual capture, so a completed one reports `unpaid`) are not fulfilled: there is no legacy fulfillment path. When the webhook (`checkout.session.completed`, `async_payment_succeeded` or `async_payment_failed`), the landing page or the order page meets a completed one, it logs an error and emails ops once per session (a row in `ops_notices`, migration `0033`, keyed `legacy-checkout:<session id>`; removed again if the email isn't sent, so the next delivery retries) with the session, PaymentIntent, `gift_order_ids`, amount and payment status; ops refunds the payment in the Stripe Dashboard (or cancels it if it is an uncaptured hold), cancels the orders in admin, and asks the seller to place them again (admin has no mark-paid action, and none is added). No order is marked paid. The landing page returns `{charged: false}`. Complete checkout on such an order returns 409 ("already paid in an earlier checkout") instead of charging again; an open legacy Checkout is expired and replaced, never reused; a cancel goes ahead (ops refunds). The one-off `python -m app.jobs.expire_legacy_checkout_sessions --apply` (dry run without `--apply`) expires every open legacy session right after the deploy.
- **Paid after cancel:** a payment recorded on a canceled order keeps it canceled, sends no receipt and no fulfillment, logs an error and emails ops (`ORDER_NOTIFICATION_TO`) to refund it.
- **`payment_state`** on every order response is computed on the server (`order_payment_state`): `paid`, `confirming` (charge in flight), `declined`, `awaiting_address` (the recipient was emailed, or has no email and the seller holds the redeem code; no Checkout pending; with or without a card on file, because payment waits for the address either way: the card is charged then, or with no card the seller gets one "Payment needed" email and completes checkout, as Terms 3.3 says), `needs_checkout`, `canceled`. Clients render it instead of deriving one from `status`/`payment_status`.
- **Complete checkout** (`POST /gift-orders/{id}/checkout`) places the order again: with a card on file it closes the order's earlier Checkout (expire, or fulfill it if it already completed), then charges the order or sends its address request and returns `checkout_url: null`. After a decline, or with no card, it opens (or reuses) a Checkout. This rescues an order whose first Checkout was abandoned before a card was saved elsewhere.
- **Consent:** Checkout's own payment-method reuse agreement is left on, and `custom_text.submit.message` links `/terms#saved-card` ([Stripe: customize Checkout](https://docs.stripe.com/payments/checkout/customization/policies) > Customize text and policies; [Stripe: save and reuse compliance](https://docs.stripe.com/payments/checkout/save-and-reuse?payment-ui=stripe-hosted)). Complete checkout is a seller-initiated charge under the same terms.
- **Replacing or removing:** a newly saved card detaches the one it replaces; `DELETE /auth/me/payment-method` detaches it. A card no longer attached to the customer is never saved, so a late retry of an older session can't bring back a removed card. `POST /auth/me/payment-method/setup` opens a setup-mode Checkout to add or replace the card. `/auth/me` reports only `has_saved_card` from our DB; `GET /auth/me/payment-method` asks Stripe for brand and last 4 (never stored).
- **Card brand changes:** a `payment_method.automatically_updated` event whose `previous_attributes.card.brand` differs clears the card on file and emails the seller once to add their card again (linking to `/profile`), because a new brand needs a new agreement before merchant-initiated charges ([Stripe: CITs and MITs](https://docs.stripe.com/payments/cits-and-mits) > Card brand changes).
- **CRM auto-order email** says why the seller is needed: `pay` (no card, address known), `add_card` ("Add your card so we can send this gift": no card and the address is still needed, or the card was dropped because the Stripe customer was replaced) or `declined`.
- **Re-gift window:** an unpaid order counts as a recent gift once its recipient has been emailed for an address.
- **Promo codes** apply in Checkout only. Charges to the card on file are at catalog price.

## Pay links (2026-12)

- **What:** the MCP `confirm_gift_order` tool and the CRM auto-order email link to `{WEB_BASE_URL}/pay/{token}`, which sends the seller on to Stripe Checkout. The website and `POST /gift-orders` still use the Stripe URL: the website redirects right away, and the published API docs tell clients to expect a Stripe URL.
- **Why:** the link is on our domain, and it outlives Checkout, which expires after 24 hours at most ([Stripe: create a Checkout Session](https://docs.stripe.com/api/checkout/sessions/create) > `expires_at`). The card is still entered on Stripe's page.
- **Opening a link never charges the card on file**, because email scanners open links. It only opens a Checkout.
- **One Checkout at a time:** the link reuses the open Checkout and starts a new one only after it expired, with the orders' rows locked so two opens can't each start one. If a completed Checkout's payment hasn't settled, it shows "confirming".
- **Token:** `gift_orders.pay_token` (migration `0034`), random, shared by the orders in one Checkout. An order that gets its own Checkout later gets its own token.
- **The page is a client page, like `/ship`,** not a server redirect: it can wait out a cold API and show paid or canceled orders. It is not indexed.
