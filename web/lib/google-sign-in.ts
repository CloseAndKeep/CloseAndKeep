import { getApiBaseUrl } from "@/lib/api";

/** Turned on per deployment, once the API has its Google OAuth client keys. */
export const googleSignInEnabled = process.env.NEXT_PUBLIC_GOOGLE_SIGN_IN === "true";

/** Go to Google. The API brings the user back to `nextPath` on this same host. */
export function startGoogleSignIn(nextPath: string) {
  const params = new URLSearchParams({ origin: window.location.origin, next: nextPath });
  window.location.assign(`${getApiBaseUrl()}/auth/google/start?${params}`);
}

const errorMessages: Record<string, string> = {
  google_cancelled: "Google sign-in was cancelled.",
  google_expired: "Google sign-in timed out or was opened in another tab. Try again.",
  google_failed: "Google sign-in did not work. Try again.",
  google_rate_limited: "Too many sign-in attempts. Wait a minute and try again.",
  google_unavailable: "Google sign-in is not available right now. Use your email and password.",
  google_use_password:
    "You already have an account with this email. Log in with your password, then connect Google from your Profile.",
  google_other_account:
    "This email's account is connected to a different Google account. Log in with that Google account or your password.",
  google_in_use: "That Google account is already connected to another CloseAndKeep account.",
  google_already_connected: "Your account is already connected to a different Google account.",
};

/** Message for the `?error=` code the API adds when it sends the user back. */
export function googleErrorMessage(code: string | null): string | null {
  return (code && errorMessages[code]) || null;
}
