/**
 * Remembers which email asked for a login link, so opening the link in the same browser
 * does not ask again. Opened anywhere else, the person must enter the email. See
 * https://firebase.google.com/docs/auth/web/email-link-auth#security_concerns
 */
const STORAGE_KEY = "closeandkeep_login_email";

export function rememberLoginEmail(email: string) {
  try {
    window.localStorage.setItem(STORAGE_KEY, email);
  } catch {
    // Storage can be blocked. The link page asks for the email instead.
  }
}

export function rememberedLoginEmail(): string {
  try {
    return window.localStorage.getItem(STORAGE_KEY) ?? "";
  } catch {
    return "";
  }
}

export function forgetLoginEmail() {
  try {
    window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    // Nothing was stored.
  }
}
