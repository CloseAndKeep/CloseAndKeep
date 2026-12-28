# Sign in with Microsoft

OpenID Connect server flow for work, school, and personal Microsoft accounts. Code: `api/app/microsoft_auth.py`, with the steps shared with Google in `api/app/oidc.py` and the `/auth/{provider}/*` routes in `api/app/main.py`.

Microsoft's docs: [authorization code flow](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-auth-code-flow) · [checking tokens](https://learn.microsoft.com/en-us/entra/identity-platform/access-tokens) · [button branding](https://learn.microsoft.com/en-us/entra/identity-platform/howto-add-branding-in-apps)

## Set up Microsoft

Use an account CloseAndKeep controls. Registering the app is free, but Microsoft asks for an Azure account.

1. In the [Microsoft Entra admin center](https://entra.microsoft.com), open **Entra ID** → **App registrations** → **New registration**.
   - Name: `CloseAndKeep` (users see this).
   - Supported account types: **Any Entra ID Tenant + Personal Microsoft accounts**.
2. Copy the **Application (client) ID** from **Overview**.
3. **Authentication** → **Add Redirect URI** → **Web**. Add these exactly:

   | Where | Redirect URI |
   |-------|--------------|
   | Production | `https://closeandkeep.com/__cak_api/auth/microsoft/callback` and `https://www.closeandkeep.com/__cak_api/auth/microsoft/callback` |
   | Local | `http://localhost:8000/auth/microsoft/callback` |

   Production needs both because the site answers on both hosts and they do not share cookies. For `localhost`, Microsoft [ignores the port](https://learn.microsoft.com/en-us/entra/identity-platform/reply-url#localhost-exceptions), so other local ports work too. The `*.localhost` addresses from `scripts/dev.sh` do not: use `PORTLESS=0 scripts/dev.sh`.
4. **Certificates & secrets** → **New client secret**. Copy the **Value** now, not the Secret ID. Never commit it or paste it into chat.
5. **Token configuration** → **Add optional claim** → **ID** → `xms_edov` → **Add**. Without it, work and school accounts cannot sign in until they are connected from Profile.
6. **Branding & properties**: set the home page `https://closeandkeep.com`, terms `https://closeandkeep.com/terms`, privacy statement `https://closeandkeep.com/privacy`, and a transparent 50×50 logo under 15 KB.

**The client secret expires**, after [24 months at most](https://learn.microsoft.com/en-us/entra/identity-platform/how-to-add-credentials). Put the date in a calendar. Before it, create a second secret, change it on Render, then delete the old one. If it expires, Microsoft sign-in stops (`invalid_client` in the API logs) and people can still log in with their email.

## Turn it on

| Where | Set |
|-------|-----|
| `api/.env` / Render | `MICROSOFT_CLIENT_ID`, `MICROSOFT_CLIENT_SECRET` |
| `web/.env.local` / Vercel | `NEXT_PUBLIC_MICROSOFT_SIGN_IN=true`, then redeploy |

Set the Render keys first. Until the Vercel flag is on, no Microsoft button is shown.

## Account rules

- Accounts are matched by Microsoft's `sub`, which never changes for a person in this app. A new app registration gives everyone a new `sub`, so do not replace it.
- **The email is used only when Microsoft verified it.** The admin of any Microsoft organization can set it to someone else's address. It counts as verified when [`xms_edov`](https://learn.microsoft.com/en-us/entra/identity-platform/optional-claims-reference) is true, or for personal accounts, which no outside admin controls and which do not get that claim.
- We never email a code for Microsoft sign-in.

| First Microsoft sign-in | Email verified | Email not verified |
|-------------------------|----------------|--------------------|
| No account | Created and signed in | Refused: use Google or email, then connect Microsoft from Profile |
| Account with that email | Connected and signed in, and the user is emailed about it | Refused, with the same message |
| Account connected to another Microsoft user | Refused | Refused, with the same message |

- From Profile, a signed-in user can connect any Microsoft account. Connecting and disconnecting follow the same rules as Google (`docs/google-sign-in.md`).
- Microsoft tokens are used once to read the ID token and are never stored.

## Companies that block it

By default, people can approve basic sign-in themselves. Some IT teams turn that off or allow only [verified publishers](https://learn.microsoft.com/en-us/entra/identity-platform/publisher-verification-overview). Verification is free but needs a Microsoft partner account. Those people can use their email instead.

## Security sources

Check these before changing a protection. State, nonce, PKCE, and cookies are listed in `docs/google-sign-in.md`.

| Protection | Source |
|------------|--------|
| Email claim not used to find or open an account unless Microsoft verified it | [Microsoft](https://learn.microsoft.com/en-us/entra/identity-platform/claims-validation), [Microsoft Security Response Center](https://msrc-ppe.microsoft.com/blog/2023/06/potential-risk-of-privilege-escalation-in-azure-ad-applications/) |
| Which emails count as verified | [Microsoft](https://learn.microsoft.com/en-us/entra/identity-platform/optional-claims-reference) |
| Issuer must match the token's organization and the signing key's issuer | [Microsoft](https://learn.microsoft.com/en-us/entra/identity-platform/access-tokens#validate-the-issuer) |
| Signing keys fetched again every 24 hours, or when a key is unknown | [Microsoft](https://learn.microsoft.com/en-us/entra/identity-platform/access-tokens) |
| Only RS256 signatures accepted | [RFC 8725 section 3.1](https://www.rfc-editor.org/rfc/rfc8725.html#section-3.1) |
| Separate callback address and state cookie for each provider | [RFC 9700 section 4.4](https://www.rfc-editor.org/rfc/rfc9700.html#section-4.4) |
