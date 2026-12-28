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

/** A login email waiting for its code. `requestId` ties the code to this browser. */
export type PendingLogin = { requestId: string; email: string; isSignup: boolean };

const PENDING_KEY = "closeandkeep_pending_login";
const PENDING_MS = 10 * 60 * 1000;

/** Kept for this tab, because phones can reload the page while the person reads their email. */
export function savePendingLogin(pending: PendingLogin) {
  try {
    window.sessionStorage.setItem(PENDING_KEY, JSON.stringify({ ...pending, sentAt: Date.now() }));
  } catch {
    // Storage can be blocked. The code still works until the page is reloaded.
  }
}

export function loadPendingLogin(): PendingLogin | null {
  try {
    const saved = JSON.parse(window.sessionStorage.getItem(PENDING_KEY) ?? "null");
    return saved && Date.now() - saved.sentAt < PENDING_MS ? saved : null;
  } catch {
    return null;
  }
}

export function clearPendingLogin() {
  try {
    window.sessionStorage.removeItem(PENDING_KEY);
  } catch {
    // Nothing was stored.
  }
}

/** What the API answers to a login code or link. New people still owe a name and company. */
export type LoginResult = { status: "ok"; next_path: string } | { status: "details_required" };

/** The signup page asks only for the name and company when opened with this step. */
export const SIGNUP_DETAILS_PATH = "/signup?step=details";
