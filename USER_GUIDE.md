# CloseAndKeep — New user guide

CloseAndKeep helps sales teams send cookie gifts after a pitch, track prospects, and (optionally) trigger those gifts from Salesforce or HubSpot.

> Maintainers: when you change signup, orders, order status emails, CSV import, Integrations, Profile (photo, auto-order), saved cards, or CRM-related settings, update this file in the same change. See `.cursor/rules/user-guide.mdc`.

---

## Getting started

1. Click **Log in**, **Get started**, or **Send cookies**. They all open the same page. Enter your email and click **Continue with email**, or click **Sign in with Google** or **Sign in with Microsoft**.
2. If you used your email, we send you a 6-digit code. Type it on the page you already have open and click **Log in**. Or click **Log in** in the message, then again on the page that opens. The code and link work once and expire after 10 minutes. The code only works in the browser where you asked for it. If you open the link on a different device, enter your email again. If you are new, we then ask for your name and company. Click **Create account** and you are logged in. If your Google account does not use a Gmail or Google Workspace address, log in with your email first, then connect Google from **Profile**.
3. You’ll land on the **Dashboard**.
4. From the left nav you can use **Prospects**, **Orders**, **Analytics**, **Integrations**, **AI connections**, **API keys**, and **Profile**. Admins also see **Admin**.

The Dashboard shows open, won, and lost counts plus your overall win rate. It also compares **close rates** for prospects who received cookies versus those who did not. Close rate is won ÷ (won + lost) for each group; open deals are not included. If a group has no closed outcomes yet, you will see a dash and “Not enough outcomes.”

**Analytics** (the button on the Dashboard, or **Analytics** in the nav) shows how often recipients open the address link or redeem page on **your own gifts**, how many of those gifts get an address, declines, expired links, and recent address activity. You cannot see another account’s analytics. You can filter by all time, the last 30 days, or the last 7 days. These counts do not include IP addresses, device details, or location. Your order page also shows how many times that gift’s address page was opened.

**Needs you today** lists orders you haven’t placed yet, gifts still waiting on a shipping address, and orders that just shipped so you can follow up.

**Logging in later:** go to **Log in**, enter your email, and click **Continue with email**. We email you a 6-digit code to type in, and a link you can click instead. Or use Google or Microsoft. If Microsoft cannot confirm your email, log in with Google or your email, then connect Microsoft from **Profile**. Never share the code; we will not ask you for it. You stay logged in until you have not used CloseAndKeep for 30 days. On a shared computer, click **Logout** when you are done. There are no passwords. If you made a password before, your account is the same; just use your email.

**Typical first gift (manual):**

1. **Prospects** → add someone you’re working. Search by name or email, and filter the list by Open, Won, or Lost.
2. **Orders** → **Send cookies** (or start from the prospect — name and email are filled in). It's one form: start typing the recipient's name or email and pick them from the list to fill in both, or just type a name and email. When you click **Place order**, we use the prospect with that same name and email, or add a new one to **Prospects** (a different name with the same email counts as a new prospect).
3. On the same form (every order is a **4-cookie** pack), add a note up to **150 characters** (Crumbl’s gift-note limit), enter shipping (company is optional — use it for office / building delivery) or skip address so we email them for it. If they never reply, that link lasts about **7 days**; if it expires, the order is canceled.
4. Check the total and the card beside the form, then click **Place order**. Your saved card is already filled in; you can use a different one. If you don’t have one, enter it there, and tick **Save this payment method for future orders** if you want to skip this step next time.

**You aren’t charged when you place an order.** We charge your card when we send the gift, at the price you saw. Nobody is emailed, and nothing is sent, until you place the order.

**After you place an order:**

We email **you** (the person who sent the gift), not the prospect, when the order **ships** and again when it is **delivered**.

If you skipped the address and the recipient never sends one, the shipping link expires after about **7 days**, the order is canceled and we email you. Place a new order if you still want to send cookies.

### Promo codes

Enter a code above the total and click **Apply** before you place the order. On a CSV file, it comes off every gift. If you order in Claude, tell it the code. You keep the lower price even if the code expires before we send the gift.

### Your card

**Profile** → **Card** shows the card we use for gifts you order. Add, change or remove it there. You can use a card, Apple Pay, Google Pay or Link.

Saving a card doesn’t charge it. Each gift is charged on its own, when we send it. Card details are entered in a secure form from Stripe; we only see the brand and last 4 digits.

### If your card doesn’t work

If your card is declined when we’re about to send a gift, we hold that gift, and **Orders** shows that it needs a card. Your other gifts carry on.

- Open the order and enter another card. Nothing is charged then; we charge it when we send the gift.
- Sometimes your bank only wants you to approve the charge. Click **Approve** on the same page.
- The new card is used for all your unpaid gifts that were on the old one. The page lists them.
- We won’t send that gift until you add a card that works.

When we do charge you, we email a receipt. The order page shows the amount, the card and the date, and your card statement shows **ORDER** and the order number.

### Expired address links

The **Dashboard** and **Orders** list show gifts whose shipping link expired before the recipient sent an address. Those gifts are canceled and you aren’t charged for them.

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
| **Company** | Optional | Workplace / building name (helps office deliveries) |
| **Street** | Optional* | Street address |
| **Street2** | Optional | Apt, suite, unit |
| **City** | Optional* | City |
| **State** | Optional* | 2-letter state (e.g. IL) |
| **Postal Code** | Optional* | ZIP / postal code |
| **Note: 150 char** | Optional | Gift note on the cookie order (max **150** characters). Leave blank for the default. Plain **Note**, **Comment**, or **Gift note** also work as the column name. |

\*Street, City, State, and Postal Code are required **together**. Leave all of them blank to request the address from the recipient. A single **Address** column still works for older files.

Every row is a **4-cookie** order, so there is no cookies column; a **Cookies** column from an older file is ignored. **Download template** starts with a one-line reminder, then the header. You can delete the reminder; import skips it.

Example:

```csv
Name,Email,Company,Street,Street2,City,State,Postal Code,Note: 150 char
Jane Smith,jane@example.com,,123 Main St,,Springfield,IL,62704,Thanks for the great meeting!
Bob Jones,bob@example.com,,,,,,,
```

### Import steps

1. Choose your `.csv` file (or drop it on the upload box). You can import another file after the first one.
2. Click **Import CSV**.
3. If validation fails, **no orders are created** — fix the listed row errors and try again.

From Excel, use **File → Save As** and choose **CSV UTF-8 (Comma delimited) (*.csv)**. Older Excel lists that type as **CSV (Comma delimited) (*.csv)**. From Google Sheets, use **File → Download → Comma-separated values (.csv)**. Uploading the workbook (`.xlsx`, `.xlsm`, or `.xls`) will not import, and renaming it to `.csv` does not convert it. Sheets can use commas, semicolons, or tabs; a title row above the headers is fine. If **Name** or **Email** is missing, the error lists the headers it did not recognize.
4. If it succeeds, you go to one review page for the whole file. Check the gifts and the total, then click **Place order**.
   - **Rows with an address** → we get them ready to send.
   - **Rows without street/city/state/ZIP** → we email the recipient a shipping link once you place the order. If they do not reply within about **7 days**, that gift is canceled, you aren’t charged for it, and we email you.

Each gift is charged on its own, when we send it.

### Limits & notes

- Max about **100 data rows** and **256 KB** per file.
- Must be signed in.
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
6. Confirm **stage recipes** match your CRM stages → **Save recipes**. First connect starts with **Demo Completed**, **Closed Won**, and **Renewal**; each sends a 4-cookie pack. Add, edit, or remove rows as needed.
7. Click **Check setup**. CloseAndKeep looks at your CRM and tells you if the Cookie fields or the trigger stage name are missing (this is advisory — connect still succeeds if something is missing).
8. Put the deal in a recipe stage (for example **Demo Completed** or **Closed Won**) with note + address filled, then click **Sync now** (or wait for your webhook/Flow).

You can connect one org/portal per CRM per CloseAndKeep user.

### CRM fields you need

#### 1. Stage to add (if it doesn’t exist)

| What | Details |
|------|---------|
| **Stage names** | Defaults: **Demo Completed**, **Closed Won**, **Renewal** (edit the list under **Stage recipes** in Integrations). Each stage sends a 4-cookie pack. |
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

- We create the order and email you a link to review and place it. Nothing is sent or charged until you do.
- If street, city, state, and ZIP are all filled → the gift ships there.
- If those fields are blank → we email the recipient for shipping once you place the order. A legacy **Cookie_Address__c** / **cookie_address** long-text field is still read if the split fields are empty.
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
| **Stage recipes** | List of CRM stages that send a 4-cookie pack (and an optional note if Cookie Note is blank). Defaults: Demo Completed, Closed Won, Renewal. Click **Save recipes**. |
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

1. Sign up at closeandkeep.com, then **API keys** → create a `cak_…` key (shown once).
2. HTTP examples live under footer **API** (`/developers`). For agents that call the API, download the **Advanced: API skill** zip from **Use with AI** or **API keys**. Full CRM button walkthrough: `docs/custom-crm-setup.md`.
3. In your CRM, add a **Send cookies** button plus **Cookie note**, optional **company**, and street / city / state / ZIP fields. Do not require a deal-stage change. When the rep clicks the button, call:
   - `POST /prospects` with name + email (if you already have a prospect with that same name and email, you get that one back instead of a duplicate)
   - `POST /gift-orders` with `recipient_name`, **`note`**, and either **`shipping_street` + `shipping_city` + `shipping_state` + `shipping_postal_code`** (optional **`shipping_company`**) or `request_recipient_address: true` (and `recipient_email` so we can ask for shipping)
4. Open the response's `review_url`, signed in to CloseAndKeep, to review and place the order. Your card is charged when we send the gift.

### MCP Connect (Claude / ChatGPT / Cursor)

To place orders from chat without pasting an API key:

1. Sign up.
2. Open **Use with AI** (`/developers/ai`) and copy the MCP URL (today: `https://closeandkeep-api.onrender.com/mcp`).
3. In Claude, ChatGPT, or Cursor, add that URL as a connector / MCP server, then **Connect** and **Allow** on CloseAndKeep.
4. Ask the AI to send cookies, to one person or several at once. You don’t need their address: we email each recipient for it once the order is placed. If you have it, give it to the AI. It shows you the gifts, the total and the card. Say yes and it places the order with your saved card. If you change something, it replaces the gifts it set up; if you say no, it cancels them. If you have no saved card, you get a link to add one and place the order. Either way, you’re charged when we send the gift, not when you order it. Manage or disconnect under **AI connections**.

### AI Helper: Order Cookies (no Connect)

If your team will not Connect anything, use **AI Helper** instead:

1. Open **Use with AI** (`/developers/ai`) and download **AI Helper: Order Cookies** instructions (`INSTRUCTIONS.txt`).
2. Someone on your team pastes that file once into a shared Claude Project (or ChatGPT custom GPT).
3. Ask the AI to send cookies (name, email, pack, note). After you confirm, it gives a CloseAndKeep `/send?…` link with the form prefilled.
4. Open the link, check the gift, and place the order. Your card is charged when we send the gift. Card numbers never go into the chat.

---

## Profile

Open **Profile** from the nav to manage your account, photo, and (if Salesforce or HubSpot is connected) auto-order.

### Account details

Your profile shows:

| Field | Notes |
|-------|--------|
| **Name** | From signup or your Google account (display only on Profile today) |
| **Email** | From signup or your Google account (display only on Profile today) |
| **Company** | Shown when you entered one at signup |

### Profile photo

1. On **Profile**, click **Upload photo** (or **Change photo** if one is already set).
2. Choose a **JPEG**, **PNG**, or **WebP** image up to **2 MB**.
3. To clear it, click **Remove**.

Your photo can appear in recipient emails (for example address-request messages) so the gift feels more personal. Without a photo, initials are shown on your Profile instead.

### Google and Microsoft sign-in

Under **Connected accounts** on Profile, click **Connect** next to Google or Microsoft. Its email can be different from your CloseAndKeep email. After that you can log in either way. Click **Disconnect** to remove it. If you logged in more than 5 minutes ago, we ask you to log in again first. We email you about either change.

### Auto-order (Salesforce or HubSpot)

After Salesforce or HubSpot is connected, Profile shows auto-order controls:

| Option | What it does |
|--------|----------------|
| **Auto-order on CRM stage** | Salesforce/HubSpot only. Automatically create a cookie order from CRM Cookie Note and street/city/state/ZIP when a recipe stage hits (on by default after first CRM connect). Waits if the CRM email looks unusable and we need an address from the recipient. Custom CRMs use a **Send cookies** button instead. |
| **Auto-order pack size** | Fallback pack when no stage recipes are saved (Salesforce/HubSpot). Stage recipes override this per stage. |

---

## Quick checklist for a new account

1. Sign up with your email, Google, or Microsoft
2. On **Profile**: upload a photo (optional) so recipients see you on gift emails
3. Add a prospect and send one test order
4. (Optional) Import a small CSV to learn batch orders
5. (Optional) Custom CRM: add a **Send cookies** button plus Cookie note and street/city/state/ZIP. Salesforce/HubSpot: add the **Demo Completed** stage (or your chosen name) and make sure deals have a contact with name + email
6. (Optional) Connect Salesforce or HubSpot → save stage recipes → **Check setup** → try **Sync now**
