import { safeInternalPath } from "@/lib/utils";

/** The login email this browser is waiting for. `requestId` ties the code to this browser. */
export type PendingLogin = { requestId: string; email: string; nextPath: string };

const STORAGE_KEY = "closeandkeep_pending_login";
/** How long the emailed code and link work. */
const PENDING_MS = 10 * 60 * 1000;

function readPendingLogin(): (PendingLogin & { sentAt: number }) | null {
  try {
    return JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? "null");
  } catch {
    return null;
  }
}

/**
 * Kept in the browser because phones can reload the page while the person reads their email,
 * and the emailed link opens in a new tab.
 */
export function savePendingLogin(pending: PendingLogin) {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...pending, sentAt: Date.now() }));
  } catch {
    // Storage can be blocked. The code still works until the page is reloaded.
  }
}

/** The login to finish on this page, unless it has expired or was for opening another page. */
export function loadPendingLogin(nextPath: string): PendingLogin | null {
  const saved = readPendingLogin();
  return saved && saved.nextPath === nextPath && Date.now() - saved.sentAt < PENDING_MS
    ? saved
    : null;
}

/**
 * Which email asked for a login, so opening the link in the same browser does not ask again.
 * Opened anywhere else, the person must enter the email. See
 * https://firebase.google.com/docs/auth/web/email-link-auth#security_concerns
 */
export function pendingLoginEmail(): string {
  return readPendingLogin()?.email ?? "";
}

export function clearPendingLogin() {
  try {
    window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    // Nothing was stored.
  }
}

/** What the API answers to a login code or link. New people still owe a name and company. */
export type LoginResult = { status: "ok"; next_path: string } | { status: "details_required" };

/** Forgets the finished login and returns the page to open. */
export function finishLogin(result: LoginResult): string {
  clearPendingLogin();
  return result.status === "ok" ? safeInternalPath(result.next_path) : "/signup";
}
