import { getApiBaseUrl } from "@/lib/api";

export type SignInProvider = "google" | "microsoft";

/** Each is turned on per deployment, once the API has that provider's keys. */
export const signInProviders: Record<SignInProvider, { label: string; enabled: boolean }> = {
  google: { label: "Google", enabled: process.env.NEXT_PUBLIC_GOOGLE_SIGN_IN === "true" },
  microsoft: { label: "Microsoft", enabled: process.env.NEXT_PUBLIC_MICROSOFT_SIGN_IN === "true" },
};

/** Go to the provider. The API brings the user back to `nextPath` on this same host. */
export function startSignIn(provider: SignInProvider, nextPath: string) {
  const params = new URLSearchParams({ origin: window.location.origin, next: nextPath });
  window.location.assign(`${getApiBaseUrl()}/auth/${provider}/start?${params}`);
}

const errorMessages: Record<string, (label: string) => string> = {
  cancelled: (label) => `${label} sign-in was cancelled.`,
  expired: (label) => `${label} sign-in timed out or was opened in another tab. Try again.`,
  failed: (label) => `${label} sign-in did not work. Try again.`,
  rate_limited: () => "Too many sign-in attempts. Wait a minute and try again.",
  unavailable: (label) =>
    `${label} sign-in is not available right now. Use your email instead.`,
  use_email: (label) =>
    `You already have an account with this email. Log in with your email, then connect ${label} from your Profile.`,
  other_account: (label) =>
    `This email's account is connected to a different ${label} account. Log in with that ${label} account or your email.`,
  in_use: (label) => `That ${label} account is already connected to another CloseAndKeep account.`,
  already_connected: (label) =>
    `Your account is already connected to a different ${label} account.`,
  no_email: (label) =>
    `Your ${label} account has no email address we can use. Use your email instead.`,
  unverified_email: (label) =>
    `${label} could not confirm your email. Log in with Google or your email instead. You can then connect ${label} from your Profile.`,
};

/** Message for the `?error=` code, such as `google_failed`, that the API sends the user back with. */
export function signInErrorMessage(
  code: string | null,
  only?: SignInProvider,
): string | null {
  for (const provider of Object.keys(signInProviders) as SignInProvider[]) {
    if ((!only || only === provider) && code?.startsWith(`${provider}_`)) {
      const message = errorMessages[code.slice(provider.length + 1)];
      return message ? message(signInProviders[provider].label) : null;
    }
  }
  return null;
}
