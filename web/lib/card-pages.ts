const ORDER_FORM = "/orders/new";

/**
 * Pages where someone can enter a card. They run under a Content-Security-Policy
 * that allows no outside scripts except Stripe's and, on the order form, Google's
 * address search (set in `middleware.ts`).
 *
 * The browser only applies a policy when it loads a page from scratch, so open
 * these with a plain `<a>` or `window.location`, not `next/link`. `useFullPageLoad`
 * reloads the page if it was reached any other way.
 */
export function isCardPage(pathname: string): boolean {
  return pathname === ORDER_FORM || pathname === "/profile/card" || pathname.startsWith("/review/");
}

/** https://docs.stripe.com/security/guide#content-security-policy */
export function cardPageSecurityPolicy(pathname: string, nonce: string): string {
  const isDev = process.env.NODE_ENV === "development";
  const api = process.env.NEXT_PUBLIC_API_BASE_URL || (isDev ? "http://localhost:8000" : "");
  const apiOrigin = api ? new URL(api).origin : "";
  // https://developers.google.com/maps/documentation/javascript/content-security-policy
  const [googleScript, googleApi] =
    pathname === ORDER_FORM
      ? ["https://maps.googleapis.com", "https://maps.googleapis.com https://places.googleapis.com"]
      : ["", ""];
  const stripeScripts = "https://js.stripe.com https://*.js.stripe.com";
  return [
    "default-src 'self'",
    // `next dev` evaluates code to hot reload.
    `script-src 'self' 'nonce-${nonce}' ${stripeScripts} ${googleScript}${isDev ? " 'unsafe-eval'" : ""}`,
    `frame-src ${stripeScripts} https://hooks.stripe.com`,
    // Stripe reads the font for its card form from Google Fonts.
    `connect-src 'self' https://api.stripe.com https://fonts.googleapis.com ${googleApi} ${apiOrigin}${isDev ? " ws:" : ""}`.trim(),
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob: https://*.stripe.com",
    "font-src 'self' data:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join("; ");
}
