# CloseAndKeep — New user guide

CloseAndKeep helps sales teams send cookie gifts after a pitch, track prospects, and (optionally) trigger those gifts from Salesforce or HubSpot.

> Maintainers: when you change signup, orders, order status emails, CSV import, Integrations, Profile (photo, card on file, password, auto-order), promo codes at checkout, or CRM-related settings, update this file in the same change. See `.cursor/rules/user-guide.mdc`.

---

## Getting started

1. Go to **Get started** → create an account (name, company, email, password — at least 12 characters with a letter and a number).
2. Verify your email from the link we send.
3. You’ll land on the **Dashboard**.
4. From the left nav you can use **Prospects**, **Orders**, **Analytics**, **Integrations**, **AI connections**, **API keys**, and **Profile**. Admins also see **Admin**.

The Dashboard shows open, won, and lost counts plus your overall win rate. It also compares **close rates** for prospects who received cookies versus those who did not. Close rate is won ÷ (won + lost) for each group; open deals are not included. If a group has no closed outcomes yet, you will see a dash and “Not enough outcomes.”

**Analytics** (the button on the Dashboard, or **Analytics** in the nav) shows how often recipients open the address link or redeem page on **your own gifts**, how many of those gifts get an address, declines, expired links, and recent address activity. You cannot see another account’s analytics. You can filter by all time, the last 30 days, or the last 7 days. These counts do not include IP addresses, device details, or location. Your order page also shows how many times that gift’s address page was opened.

**Needs you today** lists unpaid checkouts to finish, gifts still waiting on a shipping address, and orders that just shipped so you can follow up.

**Typical first gift (manual):**

1. **Prospects** → add someone you’re working. Search by name or email, and filter the list by Open, Won, or Lost.
2. **Orders** → **Send cookies** (or start from the prospect — name, email, and pack are filled in).
3. Choose pack size (**4** or **12** cookies), add a note up to **150 characters** (Crumbl’s gift-note limit; you can save cookie-note templates and reuse them on new orders), enter shipping (company is optional — use it for office / building delivery) or skip address so we email them for it. If they never reply, that link lasts about **7 days**; if it expires, the order is canceled.
4. Your first order opens Stripe Checkout. If you entered the address, you pay there; if you skipped it, Checkout only saves your card. Either way Checkout saves your card for later orders. Have a code? Enter it on the Stripe checkout page. After Checkout — or if you leave it — you stay signed in and land on **Orders** (`/orders`), which says **Payment received.** or, when Checkout only saved your card, **Card saved.**

**How payment works:**

- **Card on file.** After your first Checkout, each new order is charged to your saved card when you place it. You are not sent to Checkout again; the order's page opens and says **Charged to your card on file.** See or change the card under **Profile** → **Card on file**.
- **Address requests.** If you skip the address, we email the recipient once your card is saved, and charge your card when they send their address. Until your card is saved, the order's page shows **Payment required** with **Complete checkout**.
- **Declined card.** If your card is declined when you place an order, the form says so and opens Checkout to pay with another card, which becomes your new card on file. If it is declined when a recipient sends their address, we email you a link to the order, which says your card was declined; **Complete checkout** there pays for it.
- **Confirming a payment.** Now and then Stripe takes a moment to confirm a charge. The order shows that we're confirming the payment; you can't pay for it again or cancel it until Stripe answers, usually within minutes. If placing an order ends while its charge is being confirmed, you land on that order. A CSV import that ends that way lands on **Orders**, which says we're confirming your payment; open an order to see when it's paid.
- **Complete checkout.** On an unpaid order, **Complete checkout** pays it the same way placing it does: with a card on file it charges the card (or emails the recipient for their address), otherwise it opens Checkout.
- **Payment column.** **Orders** and each order's page show where payment stands: **Paid**, **Confirming**, **Declined**, **Needs checkout**, **Waiting on address** or **Canceled**. **Declined** and **Needs checkout** are highlighted because they need you to **Complete checkout**.
- **Card brand changed.** If your bank reissues your card under a different brand (for example, Visa to Mastercard), we remove it and email you to add your card again. Until then, new orders go to Checkout.
- Card numbers never touch CloseAndKeep; Stripe stores the card. Orders placed from connected AI tools, CRM auto-orders, and CSV import use the same card.

**After you send a gift:**

We email **you** (the person who sent the gift), not the prospect, when the order **ships** and again when it is **delivered**.

If you skipped the address and the recipient never sends one, the shipping link expires after about **7 days** and the order is canceled. Place a new order if you still want to send cookies.

Guest mode exists for a quick look, but guests can’t import CSVs or connect a CRM.

### Expired address links

The **Dashboard** and **Orders** list show gifts whose shipping link expired before the recipient sent an address. **Resend** sends a new link so you do not have to rebuild the order.

---

## CSV files

Use CSV when you want to create many cookie orders at once.

### Where to go

- **Orders** → **Import CSV** (`/orders/import`)
- Also linked from creating a new order

### Prepare the file

1. On the import page, click **Download template** or **Download example**.
2. Keep a **header row**.
3. Fill columns:

| Column | Required? | What to put |
|--------|-----------|-------------|
| **Name** | Yes | Recipient name |
| **Email** | Recommended | Needed if you leave shipping blank (we email them for shipping) |
| **Cookies** | Yes | Header must stay **Cookies** (or **Cookie count** / **Number of cookies**). The cell is **4** or **12** only. Do not add a note in the header. |
| **Company** | Optional | Workplace / building name (helps office deliveries) |
| **Street** | Optional* | Street address |
| **Street2** | Optional | Apt, suite, unit |
| **City** | Optional* | City |
| **State** | Optional* | 2-letter state (e.g. IL) |
| **Postal Code** | Optional* | ZIP / postal code |
| **Note: 150 char** | Optional | Gift note on the cookie order (max **150** characters). Leave blank for the default. Plain **Note**, **Comment**, or **Gift note** also work as the column name. |

\*Street, City, State, and Postal Code are required **together**. Leave all of them blank to request the address from the recipient. A single **Address** column still works for older files.

The **Cookies** column is the one people rename. `Number of Cookies (4 or 12)` is rejected. Rename that column to `Cookies` and leave `4` or `12` in the cells. **Download template** starts with a one-line reminder, then the header. You can delete the reminder; import skips it.

Example:

```csv
Name,Email,Cookies,Company,Street,Street2,City,State,Postal Code,Note: 150 char
Jane Smith,jane@example.com,4,,123 Main St,,Springfield,IL,62704,Thanks for the great meeting!
Bob Jones,bob@example.com,12,,,,,,,
```

### Import steps

1. Choose your `.csv` file (or drop it on the upload box). You can import another file after the first one.
2. Click **Import CSV**.
3. If validation fails, **no orders are created** — fix the listed row errors and try again.

From Excel, use **File → Save As** and choose **CSV UTF-8 (Comma delimited) (*.csv)**. Older Excel lists that type as **CSV (Comma delimited) (*.csv)**. From Google Sheets, use **File → Download → Comma-separated values (.csv)**. Uploading the workbook (`.xlsx`, `.xlsm`, or `.xls`) will not import, and renaming it to `.csv` does not convert it. Sheets can use commas, semicolons, or tabs; a title row above the headers is fine. If a column is named something like `Number of Cookies (4 or 12)`, the error names that column. Rename it to `Cookies`.
4. If it succeeds:
   - **Card on file** → rows with an address are charged to it together. Recipients without an address are emailed right away; rows without an email get a redeem code for you to share (open the order to see it).
   - **No card on file** → one Stripe checkout covers the whole file: it charges for rows with an address and saves your card. After it, we email recipients without an address. You stay signed in and return to **Orders**.
   - **Rows without street/city/state/ZIP** are charged when the recipient sends an address. If they do not reply within about **7 days**, that order is canceled.
   - When a checkout is needed, the results show one **Complete checkout** button for the whole file.

### Limits & notes

- Max about **100 data rows** and **256 KB** per file.
- Must be signed in (not guest).
- Default gift note when **Note: 150 char** is blank or missing: *“Enjoy these cookies — a small thank-you from us.”*
- Gift note max **150 characters** (same as the website; matches Crumbl’s printed gift note). Longer notes reject that row.
- CSV is for **importing gift orders only** (not exporting prospects/orders).

---

## Connecting to CRM (and options after connect)

Supported CRMs today: **Salesforce** and **HubSpot**. Custom CRMs use the **API** (see below).

When a deal/opportunity hits a stage in your **stage recipes**, CloseAndKeep **auto-creates a cookie order** using **Cookie Note** and the cookie company/street/city/state/ZIP fields from the CRM (auto-order turns on when you first connect). You can send a **different pack** for Demo vs Closed Won vs Renewal. Auto-order waits if the CRM email looks unusable and we would need to email the recipient for an address — you’ll get an email to fix the contact or send cookies yourself. Incomplete or junk address fields are ignored (we ask the recipient instead). We will not auto-send another box to the same person within **90 days**. Failed auto-orders can be retried from **Integrations**. If auto-order is later turned off on Profile, you get a reminder email instead (with that stage’s pack preselected).

Integrations shows **Recent activity** for those CRM events (for example “Acme Demo Completed → cookies ordered”). If your Salesforce or HubSpot login expires, the page shows a reconnect notice and we email you once with a link back to Integrations.

### Connect (Salesforce / HubSpot)

1. In your CRM, add the **stage** and **Cookie Note / company / street / city / state / ZIP** fields (tables below).
2. Open **Integrations** in CloseAndKeep.
3. Click **Connect Salesforce** or **Connect HubSpot**.
4. Approve access in the CRM OAuth screen.
5. You’ll return to Integrations with a success message — auto-order is enabled (default pack: **4 cookies**).
6. Confirm **stage recipes** match your CRM stages → **Save recipes**. First connect starts with **Demo Completed → 4 cookies**, **Closed Won → 12 cookies**, and **Renewal → 4 cookies**. Add, edit, or remove rows as needed.
7. Click **Check setup**. CloseAndKeep looks at your CRM and tells you if the Cookie fields or the trigger stage name are missing (this is advisory — connect still succeeds if something is missing).
8. Put the deal in a recipe stage (for example **Demo Completed** or **Closed Won**) with note + address filled, then click **Sync now** (or wait for your webhook/Flow).

You can connect one org/portal per CRM per CloseAndKeep user.

### CRM fields you need

#### 1. Stage to add (if it doesn’t exist)

| What | Details |
|------|---------|
| **Stage names** | Defaults: **Demo Completed**, **Closed Won**, **Renewal** (edit the list under **Stage recipes** in Integrations). Each stage maps to a pack (4 or 12 cookies). |
| **Salesforce** | Add each recipe stage on the Opportunity sales path / stage picklist so `StageName` can equal that value |
| **HubSpot** | Add each recipe stage as a deal stage label in your deal pipeline (label must match, ignoring case) |

#### 2. Custom fields to add (gift details)

Create these on the **Opportunity** (Salesforce) or **Deal** (HubSpot). Reps fill them before/when moving to a recipe stage.

| Purpose | Salesforce API name | HubSpot internal name | Type |
|---------|---------------------|-----------------------|------|
| Personal gift message | **Cookie_Note__c** | **cookie_note** | Long text / multi-line |
| Company (optional) | **Cookie_Company__c** | **cookie_company** | Text |
| Street | **Cookie_Street__c** | **cookie_street** | Text |
| Apt / suite (optional) | **Cookie_Street2__c** | **cookie_street2** | Text |
| City | **Cookie_City__c** | **cookie_city** | Text |
| State | **Cookie_State__c** | **cookie_state** | Text (2-letter) |
| ZIP / postal code | **Cookie_Postal_Code__c** | **cookie_postal_code** | Text |

- If street, city, state, and ZIP are all filled → the order is charged to your card on file. Without a card on file, we email you a Stripe checkout link.
- If those fields are blank → we still create the order and email the recipient for shipping (after your card is saved), then charge your card when they reply. A legacy **Cookie_Address__c** / **cookie_address** long-text field is still read if the split fields are empty.
- If **Cookie Note** is blank → we use: *“Thanks for meeting with us — enjoy these cookies!”*
- Cookie Note / gift notes are capped at **150 characters** (Crumbl’s limit). Longer CRM notes are shortened when we auto-create the order.

Field API names can be overridden with env vars (`SALESFORCE_COOKIE_NOTE_FIELD`, `SALESFORCE_COOKIE_COMPANY_FIELD`, `SALESFORCE_COOKIE_STREET_FIELD`, `SALESFORCE_COOKIE_CITY_FIELD`, `SALESFORCE_COOKIE_STATE_FIELD`, `SALESFORCE_COOKIE_POSTAL_CODE_FIELD`, and the HubSpot `HUBSPOT_COOKIE_*_PROPERTY` equivalents).

#### 3. Standard fields we also read

**Salesforce**

| Object | Field | Required? | Why |
|--------|-------|-----------|-----|
| Opportunity | **Id** | Yes | Unique deal key |
| Opportunity | **Name** | Fallback | Used if contact name is blank |
| Opportunity | **StageName** | Yes | Must match one of your stage recipes |
| Opportunity | **ContactId** (primary contact) | Strongly recommended | Who we gift |
| Contact | **Name** | Strongly recommended | Recipient name |
| Contact | **Email** | Strongly recommended | Address-request email when address is blank |

**HubSpot**

| Object | Property | Required? | Why |
|--------|----------|-----------|-----|
| Deal | **dealname** | Fallback | Used if contact name is blank |
| Deal | **dealstage** | Yes | Must match one of your stage recipes |
| Deal | **Associated contact** | Strongly recommended | We take the first associated contact |
| Contact | **firstname** / **lastname** | Strongly recommended | Recipient name |
| Contact | **email** | Strongly recommended | Address-request email when address is blank |

#### 4. Webhook / Flow payload (optional admin setup)

If your admin posts stage events to CloseAndKeep instead of relying only on **Sync now**, include:

| Field | Salesforce event | HubSpot event |
|-------|------------------|---------------|
| Deal id | `opportunity_id` | `deal_id` |
| Stage | `stage_name` | `stage_name` |
| Contact name | `contact_name` | `contact_name` |
| Contact email | `contact_email` | `contact_email` |
| Gift note | `cookie_note` (optional) | `cookie_note` (optional) |
| Company | `cookie_company` (optional) | `cookie_company` (optional) |
| Street | `cookie_street` (optional) | `cookie_street` (optional) |
| Apt / suite | `cookie_street2` (optional) | `cookie_street2` (optional) |
| City | `cookie_city` (optional) | `cookie_city` (optional) |
| State | `cookie_state` (optional) | `cookie_state` (optional) |
| ZIP | `cookie_postal_code` (optional) | `cookie_postal_code` (optional) |
| Shipping (legacy) | `cookie_address` (optional) | `cookie_address` (optional) |

Map these from the custom CRM fields above. Split street/city/state/ZIP is preferred; `cookie_address` is only used if the split fields are blank.

### Options on Integrations (after connect)

| Option | What it does |
|--------|----------------|
| **Stage recipes** | List of CRM stage → cookie pack (and optional note if Cookie Note is blank). Defaults: Demo Completed → 4 cookies, Closed Won → 12 cookies, Renewal → 4 cookies. Click **Save recipes**. |
| **Check setup** | After you connect, confirms the Cookie fields and trigger stage name exist in your CRM. Missing fields or an unknown stage name are warnings — they do not disconnect you. |
| **Sync now** | Manually poll recent matching opportunities/deals (reads Cookie Note and company/street/city/state/ZIP). |
| **Disconnect** | Remove the CRM connection. |
| **Recent activity** | Last CRM events (stage hits → cookies ordered or reminder sent, or “Salesforce/HubSpot login expired”). |
| **Reconnect** | Shown if the CRM login expires. Click **Reconnect** (or use the email we send once) to authorize again. |
| **Failed auto-orders** | Retry a failed or held CRM auto-order. We still will not send another box to the same person within 90 days. |
| Status / last poll / org or portal | Connection health info — status reads **Needs reconnect** when the login has expired. |

After you connect a CRM, auto-order controls also appear on **Profile**.

### Custom CRM (your own system)

There is no OAuth “Connect” for a home-grown CRM. Use the API:

1. Sign up at closeandkeep.com (not guest), verify email, then **API keys** → create a `cak_…` key (shown once).
2. HTTP examples live under footer **API** (`/developers`). For agents that call the API, download the **Advanced: API skill** zip from **Use with AI** or **API keys**. Full CRM button walkthrough: `docs/custom-crm-setup.md`.
3. In your CRM, add a **Send cookies** button plus **Cookie note**, optional **company**, and street / city / state / ZIP fields. Do not require a deal-stage change. When the rep clicks the button, call:
   - `POST /prospects` with name + email
   - `POST /gift-orders` with `gift_id`, `recipient_name`, **`note`**, and either **`shipping_street` + `shipping_city` + `shipping_state` + `shipping_postal_code`** (optional **`shipping_company`**) or `request_recipient_address: true` (and `recipient_email` so we can ask for shipping)
4. The order is charged to your card on file. Without one, open the response's `checkout_url` to pay and save your card.

### MCP Connect (Claude / ChatGPT / Cursor)

To place orders from chat without pasting an API key:

1. Sign up (not guest) and verify your email.
2. Open **Use with AI** (`/developers/ai`) and copy the MCP URL (today: `https://closeandkeep-api.onrender.com/mcp`).
3. In Claude, ChatGPT, or Cursor, add that URL as a connector / MCP server, then **Connect** and **Allow** on CloseAndKeep.
4. Ask the AI to send cookies. It drafts the gift, and when you confirm it charges your card on file. Without one, you get a CloseAndKeep link that opens Stripe's checkout, where you pay and save your card. The link keeps working until the gift is paid for or canceled. Manage or disconnect under **AI connections**.

### AI Helper: Order Cookies (no Connect)

If your team will not Connect anything, use **AI Helper** instead:

1. Open **Use with AI** (`/developers/ai`) and download **AI Helper: Order Cookies** instructions (`INSTRUCTIONS.txt`).
2. Someone on your team pastes that file once into a shared Claude Project (or ChatGPT custom GPT).
3. Ask the AI to send cookies (name, email, pack, note). After you confirm, it gives a CloseAndKeep `/send?…` link with the form prefilled.
4. Open the link and confirm on Review. Your card on file is charged, or you pay on Stripe. Card numbers never go into the chat.

---

## Profile

Open **Profile** from the nav to manage your account, photo, card on file, password, and (if Salesforce or HubSpot is connected) auto-order.

### Account details

Your profile shows:

| Field | Notes |
|-------|--------|
| **Name** | From signup (display only on Profile today) |
| **Email** | From signup (display only on Profile today) |
| **Company** | Shown when you entered one at signup |

### Profile photo

1. On **Profile**, click **Upload photo** (or **Change photo** if one is already set).
2. Choose a **JPEG**, **PNG**, or **WebP** image up to **2 MB**.
3. To clear it, click **Remove**.

Your photo can appear in recipient emails (for example address-request messages) so the gift feels more personal. Without a photo, initials are shown on your Profile instead.

Guests do not use this full Profile flow the same way as registered accounts.

### Card on file

**Card on file** shows the card each gift order is charged to, by brand and last 4 digits. Stripe stores the card; CloseAndKeep never sees the full number.

- **Replace card** opens Stripe Checkout to save a different card. Nothing is charged.
- **Remove card** removes it after you confirm. Your next order asks for a card at checkout. Orders still waiting on a recipient's address keep waiting; when the address arrives, we email you to complete checkout.
- With no card on file, **Add card** opens Stripe Checkout to save one. You also save one at checkout on your next order. If we emailed you to add your card again (after your bank changed its brand), use **Add card** here.

After Checkout you come back to **Profile**, which says **Card saved.** If you leave Checkout, nothing changes. If the card can't be loaded, **Retry** tries again. How we use the card is in the **Terms of Service**, section 3.3 (`/terms#saved-card`).

### Change password

1. Scroll to **Change password** on Profile.
2. Enter your current password and a new one.
3. New password rules: at least **12 characters**, with at least **one letter** and **one number**, and different from the current password.

### Auto-order (Salesforce or HubSpot)

After Salesforce or HubSpot is connected, Profile shows auto-order controls:

| Option | What it does |
|--------|----------------|
| **Auto-order on CRM stage** | Salesforce/HubSpot only. Automatically create a cookie order from CRM Cookie Note and street/city/state/ZIP when a recipe stage hits (on by default after first CRM connect). Waits if the CRM email looks unusable and we need an address from the recipient. Custom CRMs use a **Send cookies** button instead. |
| **Auto-order pack size** | Fallback pack when no stage recipes are saved (Salesforce/HubSpot). Stage recipes override this per stage. |

---

## Quick checklist for a new account

1. Sign up and verify email
2. On **Profile**: upload a photo (optional) so recipients see you on gift emails
3. Add a prospect and send one test order
4. (Optional) Import a small CSV to see how a batch of orders is paid
5. (Optional) Custom CRM: add a **Send cookies** button plus Cookie note and street/city/state/ZIP. Salesforce/HubSpot: add the **Demo Completed** stage (or your chosen name) and make sure deals have a contact with name + email
6. (Optional) Connect Salesforce or HubSpot → save stage recipes → **Check setup** → try **Sync now**
