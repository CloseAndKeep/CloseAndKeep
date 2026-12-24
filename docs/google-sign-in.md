# Sign in with Google

OpenID Connect server flow, added to the existing app-managed sessions. Code: `api/app/google_auth.py` and the `/auth/google/*` routes in `api/app/main.py`.

Google's docs: [OpenID Connect](https://developers.google.com/identity/openid-connect/openid-connect) · [web server flow](https://developers.google.com/identity/protocols/oauth2/web-server) · [button branding](https://developers.google.com/identity/branding-guidelines) · [OAuth policies](https://developers.google.com/identity/protocols/oauth2/policies)

## Set up Google

Google requires a **separate project for each environment**, so do this twice: "CloseAndKeep Dev" (localhost) and "CloseAndKeep" (production). Use an account CloseAndKeep controls, and add a second Owner.

1. **Create the project** at <https://console.cloud.google.com/projectcreate>.
2. **[Branding](https://console.developers.google.com/auth/branding)**
   - App name: `CloseAndKeep`.
   - User support email: users see this. It must be the Google Account you are logged in with, or a Google Group you manage.
   - Production only: add the authorized domain `closeandkeep.com` first. Then set the home page `https://closeandkeep.com`, privacy policy `https://closeandkeep.com/privacy`, terms `https://closeandkeep.com/terms`, and a square logo (120×120, under 1 MB).
3. **[Audience](https://console.developers.google.com/auth/audience)**: user type **External**.
4. **[Data Access](https://console.developers.google.com/auth/scopes)**: add only `openid`, `userinfo.email`, and `userinfo.profile`.
5. **[Clients](https://console.developers.google.com/auth/clients)** → **Create client** → **Web application**. Leave JavaScript origins empty. Add these redirect URIs exactly:

   | Project | Authorized redirect URIs |
   |---------|--------------------------|
   | Dev | `http://localhost:8000/auth/google/callback` |
   | Production | `https://closeandkeep.com/__cak_api/auth/google/callback` and `https://www.closeandkeep.com/__cak_api/auth/google/callback` |

   Production needs both because the site answers on both hosts and they do not share cookies.
6. **Copy the client secret now.** Google shows it once. Never commit it or paste it into chat.

## Turn it on

| Where | Set |
|-------|-----|
| `api/.env` / Render | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` |
| `web/.env.local` / Vercel | `NEXT_PUBLIC_GOOGLE_SIGN_IN=true`, then redeploy |

Set the Render keys first. Until the Vercel flag is on, no Google button is shown. Production also needs `APP_ENV=production` and `WEB_BASE_URL` set to either closeandkeep.com host.

Local: open <http://localhost:3000>, not `127.0.0.1`.

## Before launch (production project)

1. Verify `closeandkeep.com` in [Google Search Console](https://search.google.com/search-console) (usually a DNS record), using an account that is an Owner of the Google project.
2. On **Audience**, click **Publish app**.
3. On **Branding**, click **Verify Branding**, then **Publish branding**. This usually takes minutes, or 2–3 business days if Google reviews it by hand. Until then, sign-in works but Google does not show our name and logo.

## Account rules

- Accounts are matched by Google's `sub`, never by email after the first sign-in.
- "Google controls the email" means `email_verified` is true and the address is Gmail or Google Workspace (`hd` is set).

| First Google sign-in | Google controls the email | It does not |
|----------------------|---------------------------|-------------|
| No account | Created, verified, signed in | Created, must verify by our email |
| Verified account | Connected and signed in | Log in with password, connect from Profile |
| Unverified account | Old password, name, and company removed, then connected | Log in with password first |
| Account connected to another Google user | Refused | Log in with password |

- Google tokens are used once to read the ID token and are never stored.
- Not built: disconnecting Google, adding a password to a Google-only account, and password reset.
