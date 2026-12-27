# CloseAndKeep

Post-pitch gifting for sales teams who want to stand out after the demo.

## Repo layout

- `web/` - Next.js 14 frontend deployed on Vercel
- `api/` - FastAPI backend
- `USER_GUIDE.md` - end-user instructions (getting started, CSV import, CRM)
- `Architecture.MD`, `DECISIONS.md`, `SoftwareRequirements.MD`, `TaskList.MD`, `Test.MD` - project docs

## Local development

Quick setup (macOS/Linux, Node 24+ via nvm, optional [uv](https://docs.astral.sh/uv/)):

```bash
scripts/setup.sh   # env files, Python and web packages, Portless, local SQLite DB + dev user
scripts/dev.sh     # API and web app together; Ctrl-C stops both
```

`setup.sh` is safe to re-run. In a git worktree it takes a few seconds, because web packages are cloned from the main checkout when they match; a separate clone runs `npm ci` the first time. It creates `admin@example.com` in the local database only (an admin when `ADMIN_EMAILS` includes it); sign in with the **Local login** button on the login page.

`dev.sh` uses [Portless](https://portless.sh) so every checkout gets its own URLs and several worktrees can run at once: `http://closeandkeep.localhost:1356` (API at `http://api.closeandkeep.localhost:1356`), or `http://<branch>.closeandkeep.localhost:1356` in a worktree or clone on another branch, where `<branch>` is the last part of the branch name. It runs its own Portless proxy on port 1356. `PORTLESS=0 scripts/dev.sh` uses `localhost:3000` and `:8000` instead. Stripe webhooks are not forwarded; run `stripe listen` yourself when testing payments.

Manual setup:

Frontend:

```bash
cd web
npm install
copy .env.example .env.local
npm run dev
```

Backend:

```bash
cd api
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
python -m alembic upgrade head
uvicorn app.main:app --reload
```

API tests:

```bash
cd api
pip install -r requirements-dev.txt
python -m pytest tests/ -q
```

Working in several git worktrees? Keep one copy of your local env files outside the repo and copy them into each worktree (macOS/Linux):

```bash
scripts/copy-local-env.sh --save   # once, from a checkout that has api/.env and web/.env.local
scripts/copy-local-env.sh          # in each new worktree (add --force to replace existing files)
```

The files are kept in `~/.config/closeandkeep` (override with `CLOSEANDKEEP_ENV_DIR`) and are never committed.

See `api/README.md` and `api/.env.example` for env vars (Stripe, Resend, optional `REDIS_URL`, CSV caps, address-request TTL).

## Deployment

The frontend deploys to Vercel from `web/`. The backend deploys to Render from `api/` via the `render.yaml` Blueprint at the repo root.

### Backend (Render)

1. Push the repo to GitHub (the Blueprint reads from there).
2. In Render: **New > Blueprint**, select this repo. Render detects `render.yaml` and creates a service called `closeandkeep-api`.
3. When prompted, fill in the `sync: false` env vars:
   - `DATABASE_URL` - Neon Postgres connection string (use `postgresql://...?sslmode=require`; the app rewrites it to `postgresql+psycopg://` at runtime).
   - `CORS_ORIGINS` - comma-separated list of your Vercel origins (for example `https://closeandkeep.com,https://www.closeandkeep.com`). Required even when using the proxy, because the browser forwards its `Origin` header through Vercel.
   - `WEB_BASE_URL` - public URL of the Vercel app (used in Stripe redirects).
   - `API_BASE_URL` - public URL of this Render service (for example `https://closeandkeep-api.onrender.com`).
   - `ADMIN_EMAILS`, `RESEND_API_KEY`, `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `STRIPE_PRICE_ID` - leave blank or fill in as available.
   - **Login needs email:** people log in with an emailed code or link, so `RESEND_API_KEY` and a verified `RESEND_FROM` domain are required in production.
   - Google sign-in (optional): `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, then `NEXT_PUBLIC_GOOGLE_SIGN_IN=true` on Vercel. Steps: `docs/google-sign-in.md`.
   - Microsoft sign-in (optional): `MICROSOFT_CLIENT_ID`, `MICROSOFT_CLIENT_SECRET`, then `NEXT_PUBLIC_MICROSOFT_SIGN_IN=true` on Vercel. Steps: `docs/microsoft-sign-in.md`.
   - CRM (optional until you use Integrations): `SALESFORCE_CLIENT_ID`, `SALESFORCE_CLIENT_SECRET`, `SALESFORCE_WEBHOOK_SECRET`, `HUBSPOT_CLIENT_ID`, `HUBSPOT_CLIENT_SECRET`, `HUBSPOT_WEBHOOK_SECRET`, `INTEGRATION_TOKEN_FERNET_KEY`. Without the client id/secret for a provider, Connect returns 503.
   - `SESSION_COOKIE_SECURE` is set to `true` in `render.yaml` (also the default when `APP_ENV=production`).
   - `TRUST_PROXY=true` on Render so IP rate limits use `X-Forwarded-For`.
   - Optional `REDIS_URL` if you scale beyond a single uvicorn worker/instance (shares rate-limit counters).
   - **Order emails:** set `RESEND_API_KEY` (replace the `re_xxxxxxxxx` placeholder with your real key). For internal alerts only, the default `RESEND_FROM` is `onboarding@resend.dev`. With that sender, Resend only allows mail to **your Resend account email** (match is **case-sensitive**—we normalize `ORDER_NOTIFICATION_TO` to lowercase before sending). For other recipients or customer-facing mail, verify a domain at Resend and set `RESEND_FROM` to an address on that domain.
4. The build runs `pip install -r requirements.txt && python -m alembic upgrade head`, so each deploy runs migrations against Neon before the new code starts serving. Hourly Render crons run address-request follow-ups and ops new-order email retries; a daily cron runs monthly billing. New cron services from a Blueprint sync need the same `DATABASE_URL` / `RESEND_*` as the API.
5. After the first successful deploy, verify with `curl https://<your-render-host>/health`.

### Frontend (Vercel)

- Deploy from the `web/` directory (Vercel Project Settings > Root Directory = `web`).
- Set **`BACKEND_URL`** on Vercel to the Render service URL (for example `https://closeandkeep-api.onrender.com`, no trailing slash). The Next app rewrites browser calls from `https://yourdomain.com/__cak_api/...` to that backend, so you do not need `NEXT_PUBLIC_API_BASE_URL` and cookies stay first-party on the Vercel origin.
- Alternative (not recommended): set **`NEXT_PUBLIC_API_BASE_URL`** to the API origin to have the browser call Render directly. With this setup, `CORS_ORIGINS` on Render must include the exact Vercel origins, and you should change the API's session cookie to `SameSite=None; Secure` so cross-site requests carry it.

## Product overview

CloseAndKeep helps SaaS sellers close more deals and keep more customers by turning post-pitch follow-up into simple, trackable gift sends.

**Billing model:** one-time payment per gift order via Stripe Checkout. There is **no subscription** in the MVP — users pay once, at checkout, for each gift they send.

The MVP focuses on:

- landing page and pricing
- signup and login (emailed code or link, Google, or Microsoft; anti-enumeration)
- dashboard
- prospect tracking (with deal outcome / win-rate)
- gift ordering workflow (pay-per-order at checkout; optional recipient address link)
- CSV gift-order import (size/row capped)
- admin fulfillment queue (status + tracking)
- deal outcome tracking
- follow-up reminders (UI scaffold; backend deferred)

## Project notes

- Frontend: Next.js 14, React, TypeScript, Tailwind CSS (`web/lib/api.ts`, `web/lib/gift-catalog.ts`)
- Backend: FastAPI, Python
- Database: Neon Postgres (Alembic through `0011_address_request_expiry`)
- Auth: secure server-managed sessions (`SESSION_COOKIE_SECURE` defaults true in production)
- Payments: Stripe Checkout, **one-time payment per gift order** (no subscriptions); reject Checkout amounts that exceed catalog prices on fulfill
- Admin: `ADMIN_EMAILS` allowlist grants the admin role; admins fulfill orders at `/admin`
- Rate limits: in-process by default; optional Redis via `REDIS_URL`

See `DECISIONS.md` for locked technical choices and `Architecture.MD` for system design details.
