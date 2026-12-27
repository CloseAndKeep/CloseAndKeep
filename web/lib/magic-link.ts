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
export type PendingLogin = {
  requestId: string;
  email: string;
  isSignup: boolean;
  /** Set when the code finishes a first Microsoft sign-in. Its email has no link. */
  microsoft?: { name: string };
};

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

/** After a first Microsoft sign-in, the API puts the waiting login after "#" in the address. */
function takeMicrosoftLogin(): PendingLogin | null {
  const params = new URLSearchParams(window.location.hash.slice(1));
  const requestId = params.get("microsoft");
  const email = params.get("email");
  if (!requestId || !email) return null;
  const pending = {
    requestId,
    email,
    isSignup: false,
    microsoft: { name: params.get("name") ?? "" },
  };
  savePendingLogin(pending);
  // Hide it from the address bar and history.
  window.history.replaceState(null, "", window.location.pathname + window.location.search);
  return pending;
}

export function loadPendingLogin(): PendingLogin | null {
  const fromMicrosoft = takeMicrosoftLogin();
  if (fromMicrosoft) return fromMicrosoft;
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
