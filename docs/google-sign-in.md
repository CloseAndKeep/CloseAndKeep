# Sign in with Google

OpenID Connect server flow, added to the existing app-managed sessions. Code: `api/app/google_auth.py`, with the steps shared with Microsoft in `api/app/oidc.py` and the `/auth/{provider}/*` routes in `api/app/main.py`. Microsoft: `docs/microsoft-sign-in.md`.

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

Set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in `api/.env` or on Render, before the website is deployed. The button always shows. Without the keys, clicking it says Google sign-in is not available and to use email instead. Production also needs `APP_ENV=production` and `WEB_BASE_URL` set to either closeandkeep.com host.

Local: open <http://localhost:3000>, not `127.0.0.1`.

## Before launch (production project)

1. Verify `closeandkeep.com` in [Google Search Console](https://search.google.com/search-console) (usually a DNS record), using an account that is an Owner of the Google project.
2. On **Audience**, click **Publish app**.
3. On **Branding**, click **Verify Branding**, then **Publish branding**. This usually takes minutes, or 2–3 business days if Google reviews it by hand. Until then, sign-in works but Google does not show our name and logo.

## Security sources

Each protection follows published guidance. Check these before changing one.

| Protection | Source |
|------------|--------|
| Unproven logins removed when the email is proven | [Firebase](https://firebase.google.com/docs/auth/web/email-link-auth#security_concerns), [Supabase](https://supabase.com/docs/guides/auth/identities#how-auth-links-identities) |
| `state`, `nonce`, ID token checks | [Google](https://developers.google.com/identity/openid-connect/openid-connect) |
| PKCE with S256 | [RFC 9700](https://www.rfc-editor.org/rfc/rfc9700.html#section-2.1.1), [RFC 7636](https://www.rfc-editor.org/rfc/rfc7636.html) |
| Discovery issuer check | [OpenID Connect Discovery 4.3](https://openid.net/specs/openid-connect-discovery-1_0.html#ProviderConfigurationValidation) |
| `__Host-` state cookie | [OWASP](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html) |
| Fresh login and email notice when Google is added or removed | [OWASP](https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html); the 5 minutes is [django-allauth's default](https://docs.allauth.org/en/latest/account/configuration.html) |

Email login links and codes:

| Protection | Source |
|------------|--------|
| The email must be entered to use a link opened on another device | [Firebase](https://firebase.google.com/docs/auth/web/email-link-auth#security_concerns) |
| 10-minute limit | [OWASP ASVS 6.5.5](https://github.com/OWASP/ASVS/blob/master/5.0/en/0x15-V6-Authentication.md) |
| Code: 6 random digits, works once | [OWASP ASVS 6.5.1, 6.5.3, 6.5.4](https://github.com/OWASP/ASVS/blob/master/5.0/en/0x15-V6-Authentication.md) |
| Code stored with a salted password hash (scrypt) | [OWASP ASVS 6.5.2](https://github.com/OWASP/ASVS/blob/master/5.0/en/0x15-V6-Authentication.md), [settings](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html#scrypt) |
| Code works only in the browser that asked | [OWASP ASVS 6.6.2](https://github.com/OWASP/ASVS/blob/master/5.0/en/0x15-V6-Authentication.md) |
| Few tries per code, and a daily limit per email | [OWASP ASVS 6.6.3](https://github.com/OWASP/ASVS/blob/master/5.0/en/0x15-V6-Authentication.md). [NIST](https://pages.nist.gov/800-63-4/sp800-63b/authenticators/) allows at most 100 wrong tries in a row; [Auth0](https://auth0.com/docs/authenticate/passwordless/authentication-methods/email-otp) allows 3 per code. We use 5 per code and 20 a day. |
| Token after `#`, then cleared from the address bar | [W3C capability URLs](https://www.w3.org/2001/tag/doc/capability-urls/) |
| `Referrer-Policy: no-referrer` | [OWASP](https://cheatsheetseries.owasp.org/cheatsheets/Forgot_Password_Cheat_Sheet.html) |
| Limit per email and IP, plus a higher limit per email | [Laravel Fortify](https://laravel.com/docs/12.x/fortify#authentication-throttling), [OWASP](https://cheatsheetseries.owasp.org/cheatsheets/Forgot_Password_Cheat_Sheet.html) |

## Name and company

Every account has a name and company. When someone new confirms their email with a code, a link, Google, or Microsoft, no account exists yet and they are not logged in. The API keeps an unfinished sign-up (`pending_signups`) and sends them to `/signup?step=details`. The account is created when they click **Create account**.

- The browser holds a random token in an HttpOnly cookie; only its hash is stored. It works once and lasts 2 hours.
- This is how [Clerk](https://clerk.com/docs/js-frontend/reference/objects/sign-up) does it: the user is created only when nothing is missing. [Devise](https://github.com/heartcombo/devise/wiki/OmniAuth:-Overview) also sends new Google users to the normal signup page.

## Account rules

- Accounts are matched by Google's `sub`, never by email after the first sign-in.
- "Google controls the email" means `email_verified` is true and the address is Gmail or Google Workspace (`hd` is set).

| First Google sign-in | Google controls the email | It does not |
|----------------------|---------------------------|-------------|
| No account | Asked for name and company, then created and signed in | Asked for name and company, then created; must verify by our email, then connect Google again from Profile |
| Verified account | Connected and signed in | Log in by email link, connect from Profile |
| Unverified account | Same as no account; the new details and login replace the old ones | Log in by email link first |
| Account connected to another Google user | Refused | Log in by email link |

- Verifying an email removes any Google login added before it. Otherwise a stranger who signed up first would keep access.
- Connecting or disconnecting Google needs a login in the last 5 minutes, and the user is emailed about either change.
- After disconnecting, signing in with a Google account that controls the same email connects it again, because that proves they own the email.
- Google tokens are used once to read the ID token and are never stored.
