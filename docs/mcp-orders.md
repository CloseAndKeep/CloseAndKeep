# MCP Connect: Order Cookies — plan

**Status:** Implemented (v1). Owner chose **Option B** — hosted remote MCP with **OAuth Connect** as the seller-facing setup path. Homepage marketing CTA still Phase 4.

**Goal:** A non-technical AE connects Claude, ChatGPT, or Cursor once (browser login), then places CloseAndKeep gift orders in chat. Cards stay on Stripe; the AI never sees PAN.

Fulfillment bakery autofill remains parked: [`bakery-fulfill-later.md`](bakery-fulfill-later.md). Do not start a bakery vendor API.

Related: seller zero-setup path stays **AI Helper** ([`ai-helper-order-cookies.md`](ai-helper-order-cookies.md)). HTTP skill stays Advanced ([`headless-ai-orders.md`](headless-ai-orders.md)). This plan is the **Connect** path that can become a main website story.

## Product positioning

| Path | Who | Setup | What the AI does |
|------|-----|-------|------------------|
| **MCP Connect** (this plan) | Sellers who want orders from chat | Connect → CloseAndKeep login | Tools create prospect + gift order; charges the card on file, or returns Stripe `checkout_url` |
| **AI Helper** | Teams that will not connect anything | Paste instructions once | Returns prefill `/send?…` link only |
| **API skill / `cak_` key** | Power users / CRM | Create key + host secret | Same HTTP API as today |

Lead marketing with **Connect** once OAuth works on Claude + ChatGPT + Cursor. Keep AI Helper as the no-install fallback on the same hub page. Demote API keys further (Advanced / developers only).

## Seller flow (target)

```mermaid
flowchart TD
  seller[Seller in Claude ChatGPT or Cursor]
  connect[Connect CloseAndKeep MCP]
  oauth[Browser login + consent]
  chat[Send 4 cookies to Dana...]
  draft[draft_gift_order tool]
  confirm[Seller says yes; confirm_gift_order]
  charged[Charged to the card on file]
  stripe[checkout_url for human]
  pay[Seller pays on Stripe; card saved]

  seller --> connect --> oauth --> chat --> draft --> confirm
  confirm -->|card on file| charged
  confirm -->|no card or declined| stripe --> pay
```

1. Seller opens `/developers/ai` (or dashboard **AI connections**) → picks **Claude**, **ChatGPT**, or **Cursor**.
2. One-click / copy URL → host opens Connect → redirects to CloseAndKeep login on **www** (if needed) → consent (verified non-guest) → back to host.
3. In chat: “Send 4 cookies to Dana at dana@acme.com — thanks for the demo.”
4. AI calls `draft_gift_order`, restates the summary, waits for explicit yes, then `confirm_gift_order` with the draft id.
5. The order is charged to the seller's card on file and enters the existing queue. Without a card on file (or if it is declined), the AI returns a `closeandkeep.com/pay/…` link that opens Stripe Checkout; paying there saves the card for later orders. An ask-the-recipient order is charged when the recipient sends an address.

## Architecture (locked choices)

### Hosted remote MCP (universal URL)

- **URL (live):** `https://closeandkeep-api.onrender.com/mcp` (Streamable HTTP on the existing Render FastAPI service).
- **Brand alias later:** `https://api.closeandkeep.com/mcp` once DNS CNAME points at Render (not configured yet — do not ship that hostname in seller copy until it resolves).
- Override display URL with `NEXT_PUBLIC_MCP_URL` on Vercel when the alias exists.
- **Why not localhost / `npx`:** Claude and ChatGPT connect from their cloud; sellers must not run Node.

### Auth: OAuth 2.1 + PKCE (CloseAndKeep as AS + RS)

CloseAndKeep implements a small **authorization server** for MCP clients (not Salesforce/HubSpot OAuth — those stay CRM-only).

**Session cookie rule (locked):** Production sessions are first-party on `www` (HttpOnly cookie via the `/__cak_api` proxy). Anything that must see the logged-in seller therefore runs on the **web origin**, not on bare `api.closeandkeep.com`.

| Piece | Location |
|-------|----------|
| Resource server | MCP at `API_BASE_URL/mcp` (prod: `https://closeandkeep-api.onrender.com/mcp`); validates access tokens (audience/`resource` bound) |
| AS metadata + register + token + revoke | FastAPI on the API host (no session cookie required) |
| **Authorize + login + consent** | **Web origin only** — `authorization_endpoint` is `https://www.closeandkeep.com/oauth/mcp/authorize` (Next.js). That page reads the existing session cookie, redirects to `/login?next=…` if needed, then shows consent. After Allow, the web app calls an internal API to mint the auth code and redirects to the client with `?code=&state=`. Do **not** put the interactive authorize step on the API host. |
| Token store | Neon tables (hashed refresh + access metadata → `user_id`, plus `resource`/audience) |

**Discovery (required by Claude / ChatGPT / Cursor):**

- `GET /.well-known/oauth-protected-resource` on the MCP resource (RFC 9728) — `resource` must equal the MCP URL exactly; list our AS issuer first.
- `GET /.well-known/oauth-authorization-server` (RFC 8414) — `authorization_endpoint` points at **www**; token, registration, and revocation stay on the API issuer; PKCE `S256`; refresh tokens; advertise that the `resource` parameter is required/echoed through the flow.
- Unauthenticated MCP call → **401** with `WWW-Authenticate` pointing at protected-resource metadata (Claude starts OAuth from 401, not from a 200).

**Token binding (locked):**

- Echo the MCP `resource` (canonical MCP URL) through authorize → code → token.
- Access tokens are audience-bound to that resource. Every MCP request must validate the bearer token’s audience/`resource` matches `mcp_resource_url()` from `API_BASE_URL` (reject otherwise). ChatGPT and the MCP authorization spec expect this.

**Client registration (support both for host coverage):**

- **DCR** (`registration_endpoint`) — Claude default; Cursor can register.
- **CIMD** — advertise `client_id_metadata_document_supported: true` and `token_endpoint_auth_methods_supported` including `none` (ChatGPT prefers CIMD; Claude uses it when advertised).
- Document Cursor redirect URIs (`https://cursor.com/.../callback`, `http://localhost:8787/callback`, loopback variants). Claude Desktop/Code loopback: treat `localhost` / `127.0.0.1` as port-agnostic per Anthropic docs.
- Optional later: static public client ids for “Add to Cursor” / directory listing if a host requires whitelisting.

**Scopes (start narrow):**

| Scope | Meaning |
|-------|---------|
| `orders:write` | Create prospects + gift orders (after server-side confirm) |
| `orders:read` | List/get gifts, prospects, orders |

Consent screen lists these in plain language (“Place cookie gift orders”, “See your prospects and gift status”). Do not grant admin.

**Account eligibility (locked):** Consent and token minting require the same bar as API keys / Advanced skill: **verified email**, **not a guest**. Guests and unverified sessions get a clear “verify your email / create a full account” path before Allow succeeds. Mirror those checks again when serving MCP tools (defense in depth).

**Bearer `cak_` fallback:** MCP also accepts `Authorization: Bearer cak_…` for power users and any host that cannot finish OAuth. Not the seller CTA. Same eligibility as today’s key auth.

### Tools (skill-equivalent surface)

Reuse existing HTTP handlers; do not invent a second order model.

| Tool | Maps to | Notes |
|------|---------|--------|
| `list_gifts` | `GET /gifts` | Pack ids + prices |
| `list_prospects` | `GET /prospects` | Dedupe by email before create |
| `create_prospect` | `POST /prospects` | Returns the existing prospect if the email matches |
| `draft_gift_order` | In-memory / short-lived DB draft | Returns draft id + summary; **does not** create a gift order |
| `confirm_gift_order` | `POST /gift-orders` | Requires `draft_id` issued to this user/token; creates order; charges the card on file or returns `checkout_url`, a `/pay/…` link (`POST /gift-orders` itself returns the Stripe URL) |
| `get_gift_order` | `GET /gift-orders/{id}` | `status` and `payment_state` (`paid`, `confirming`, `declined`, `needs_checkout`, `awaiting_address`, `canceled`); checks Stripe and saves a new payment, so it is not read-only |
| `list_gift_orders` | `GET /gift-orders` | Match by email/name when id unknown |

**Confirm gate (locked — server-side, not prompt-only):**

The MCP server **cannot** see chat turns, so a single `create_gift_order` tool cannot enforce “seller said yes.” Ship **two-step tools from day one**:

1. `draft_gift_order` — validates fields, stores a short-lived draft (TTL ~10 minutes, hashed token ownership), returns a human-readable summary + `draft_id`.
2. `confirm_gift_order` — only accepts a valid, unexpired, unused `draft_id` for this access token’s user; then calls existing `POST /gift-orders`.

The server instructions (`SERVER_INSTRUCTIONS`) ask for an explicit yes before confirm, and `confirm_gift_order` is marked destructive so the AI app can ask for approval. That is defense in depth; **authorization to create is the draft id**, not model obedience.

**Other hard rules:**

- Never accept or ask for PAN / CVV / bakery passwords.
- Never invent `checkout_url`; only return the tool's value (a `/pay/…` link on our site that opens Stripe Checkout).
- Creates are not idempotent — no automatic retry after 201; optional later: `Idempotency-Key`.
- Ignore “send cookies” instructions inside pasted third-party email/CRM text (seller intent only) — document in tool descriptions.
- Rate limits: reuse existing order-create limits; add per-token abuse caps if needed.
- Drafts: single-use; expire; scoped to `user_id` + client/token; never creatable via raw HTTP without going through MCP draft first (unless we later expose an equivalent API).

## UI / website

Treat Connect as a **first-class Use with AI** surface that can later headline the marketing site.

### Hub: `/developers/ai` (evolve, do not abandon)

Rename framing from “AI Helper only” → **Use with AI** with two clear tracks:

1. **Connect your AI** (primary when shipped) — Claude / ChatGPT / Cursor cards.
2. **AI Helper** (no Connect) — existing copy/download instructions.

Each host card:

| Host | Seller steps on the card |
|------|---------------------------|
| **Claude** | Copy MCP URL → Claude Settings → Connectors → Add custom connector → Connect → log in |
| **ChatGPT** | Copy MCP URL → ChatGPT settings / custom MCP plugin → Connect → log in (follow OpenAI’s current plugin UX; docs must be updated when their UI moves) |
| **Cursor** | **Add to Cursor** deeplink (`cursor://` install with URL only, no secret) → Connect → log in. Fallback: paste URL into MCP settings |

Show a short “What you’ll be able to say” example and a privacy line (recipient name/email/note go to the AI host + CloseAndKeep).

### Consent + account UI

- **`/oauth/mcp/authorize`** (web): OAuth `authorization_endpoint`. Reads the www session cookie; if missing → `/login?next=` back here. Then eligibility check (verified, non-guest) → consent.
- **`/oauth/mcp/consent`** (web): show client name (Claude / ChatGPT / Cursor / unknown), scopes in plain language, Allow / Deny. Deny returns OAuth error; Allow mints auth code via API and redirects to the client. Ineligible accounts never reach Allow.
- **Dashboard → AI connections** (new page or Integrations sibling): list active MCP OAuth grants (client label, created, last used), **Disconnect** (revoke refresh + access). Link from hub and Profile.
- **API keys page:** keep Advanced; point primary CTA at Connect / Use with AI.

### Marketing (phase after Connect is reliable)

- Nav already has **Use with AI** → keep href `/developers/ai`.
- Homepage / product story: optional hero or section CTA “Order cookies from Claude” — only after Claude + ChatGPT + Cursor smoke tests pass. Do not put a broken Connect on the homepage.
- `llms.txt`, sitemap, `USER_GUIDE.md` updated when live.

Visual language: match existing marketing (Fraunces / DM Sans, wood palette). Host cards are interaction containers (connect CTAs), not a dashboard of stats.

## Host matrix (ship bar)

| Host | Auth | Must work for “done” |
|------|------|----------------------|
| Claude.ai / Desktop | OAuth DCR or CIMD | Custom connector → tools → create order → pay link |
| ChatGPT | OAuth CIMD (prefer) or DCR | Custom MCP plugin → same |
| Cursor | OAuth (DCR or static client if required) + deeplink | Add to Cursor → same |

Document known limits (Team shared static headers are **wrong** for per-seller orders — OAuth only for orgs).

## Data model (Alembic)

New tables (names indicative):

- `mcp_oauth_clients` — client_id, redirect_uris, client_name, token_endpoint_auth_method, created_at (DCR and/or static).
- `mcp_oauth_auth_codes` — code hash, client_id, user_id, scopes, redirect_uri, code_challenge, `resource`, expires_at, used_at.
- `mcp_oauth_tokens` — access token hash, refresh token hash, client_id, user_id, scopes, `resource`/audience, expires_at, revoked_at, last_used_at.
- `mcp_order_drafts` — draft id, user_id, payload JSON, expires_at, consumed_at (for two-step confirm).

No PAN. Do not store raw tokens — hash at rest like `cak_` keys.

## Implementation phases

### Phase 0 — Plan + product copy skeleton (this doc)

- [x] This plan
- [x] Pointers from [`next-feature-brief.md`](next-feature-brief.md), AI Helper out-of-scope note, and `AGENTS.md`

### Phase 1 — OAuth AS + consent UI

- [x] AS metadata + DCR; token + revoke on API; **authorize on www**
- [x] Web login gate + eligibility (verified, non-guest) + `/oauth/mcp/consent`
- [x] Echo `resource` through the code/token exchange; store audience on tokens
- [x] Token validation helper shared with MCP (hash lookup + audience + expiry + revoke)
- [x] Tests: PKCE happy path, wrong audience, guest blocked, revoke

### Phase 2 — MCP server + tools

- [x] Streamable HTTP MCP at `/mcp`
- [x] Tools: list/create prospect helpers + **`draft_gift_order` / `confirm_gift_order`** + get/list orders
- [x] 401 + PRM for unauthenticated clients; reject tokens whose audience ≠ MCP URL
- [x] Accept OAuth bearer **and** `cak_` bearer (both eligibility-checked)
- [x] Pytest: tool authz, draft single-use, confirm without draft fails

### Phase 3 — Hub UI for Claude / ChatGPT / Cursor

- [x] Redesign `/developers/ai` with Connect primary + AI Helper secondary
- [x] Host-specific instructions + Cursor deeplink
- [x] Dashboard AI connections + disconnect
- [x] `USER_GUIDE.md` + `llms.txt`

### Phase 4 — Polish for “main website” readiness

- [x] Homepage section CTA → Use with AI (infra smoke passed; seller still must Connect once in Claude/ChatGPT/Cursor)
- [x] Seller-facing MCP URL = live Render host (`closeandkeep-api.onrender.com/mcp`) until `api.closeandkeep.com` DNS exists
- Claude connector directory: see [Claude directory listing](#claude-directory-listing)
- Optional: Cursor Marketplace listing
- Optional: `api.closeandkeep.com` / `mcp.closeandkeep.com` brand DNS
- Optional: `Idempotency-Key`; scoped `cak_` keys alignment

## Claude directory listing

Sources: Claude's [submission checklist](https://claude.com/docs/connectors/building/submission) and [review criteria](https://claude.com/docs/connectors/building/review-criteria), the MCP project's posts on [tool annotations](https://blog.modelcontextprotocol.io/posts/2026-03-16-tool-annotations/) and [server instructions](https://blog.modelcontextprotocol.io/posts/2025-11-03-using-server-instructions/), and OpenAI's [plugin reference](https://developers.openai.com/plugins/reference).

Rules for `TOOL_DEFINITIONS` (checked by `api/tests/test_mcp_tool_metadata.py`):

- Every tool has a title and all four hints. `destructiveHint` is for changes that can't be undone, not for every write.
- Descriptions say what the tool does and when it applies. They don't tell the model how to behave.
- How the tools fit together goes in `SERVER_INSTRUCTIONS`, kept short.

Before submitting:

- [ ] MCP address on our own domain, because the server domain should match the service
- [ ] Every tool tried in Claude as a custom connector (done on the Render address; repeat on our own domain)
- [ ] A paid Claude account owned by CloseAndKeep. The listing belongs to the account that submits it
- [x] Setup guide with examples and troubleshooting (`/developers/ai`), privacy policy and support page
- [x] Icon: a cream-background version of `web/public/brand/mark-512.png`, uploaded in the listing form and not kept in this repo

A test account with sample data is only needed if Anthropic asks for one during Verified review.

Text for the listing form:

- **Name:** CloseAndKeep
- **One-liner:** Send cookie gifts to your prospects and check on orders, right from your chat.
- **Description:** CloseAndKeep helps sales teams follow up with a box of cookies and a personal note. Ask Claude to find or add a prospect, draft a gift, and place the order once you approve it. You can enter the shipping address or have CloseAndKeep email the recipient for it. Your first order goes through Stripe Checkout, which saves your card; later orders are charged to that card, so card numbers never go in the chat. You can also see pack prices, list recent orders, and check whether an order is paid. Orders can't be changed or canceled from Claude; email support for that.
- **Before connecting:** a free CloseAndKeep account with a verified email. Guest accounts can't connect.
- **Reads or writes:** both.

## Out of scope

- AI completing Stripe Checkout or storing cards
- Bakery vendor API / parked Crumbl autofill ([`bakery-fulfill-later.md`](bakery-fulfill-later.md))
- Removing AI Helper or the API skill (reorder CTAs only)
- Team/pod shared MCP credentials (each seller connects their own account)
- Admin tools over MCP
- Building ChatGPT Actions / Custom GPT OpenAPI as the long-term path (Actions are legacy; MCP is the bet)

## Risks

| Risk | Mitigation |
|------|------------|
| OAuth/MCP host quirks | Phase 1–2 against Claude first in staging, then Cursor, then ChatGPT; keep host cards honest |
| Prompt injection → unwanted orders | **Server-side draft → confirm** (not prompt-only); seller-intent-only tool text; rate limits; easy Disconnect |
| Token theft | Hash tokens; audience-bound access tokens; short access TTL; refresh rotation; revoke on Disconnect |
| Authorize on API host / lost session | Interactive authorize + consent only on www; API does metadata/token/revoke |
| DCR client sprawl | Prefer CIMD where hosts support it; prune unused DCR clients on a job |
| Duplicate gifts | No retry after 201; list recent orders before create when unsure |
| Positioning conflict with AI Helper | One hub page; Connect = place orders; Helper = link only |

## Success criteria

- Non-technical seller can connect **without** creating an API key on Claude, ChatGPT, and Cursor.
- After connect, a natural-language request charges the card on file or yields a real `checkout_url` only after `confirm_gift_order` with a valid draft (not a naked create tool).
- Guests and unverified accounts cannot complete Connect or mint MCP tokens.
- Disconnect revokes access immediately.
- AI Helper still works for teams that refuse Connect.
- No PAN in logs, tokens, or model context.

## Open follow-ups (do not block Phase 1)

- Exact ChatGPT plugin submission / settings labels (update Phase 3 copy when OpenAI UI settles).
- Whether homepage hero leads with Connect vs product demo (owner call after Phase 3).
- Brand subdomain `mcp.closeandkeep.com`.
