/**
 * Pages where someone can enter a card. They run under a Content-Security-Policy
 * that allows no outside scripts except Stripe's (set in `middleware.ts`).
 *
 * The browser only applies a policy when it loads a page from scratch, so open
 * these with a plain `<a>` or `window.location`, not `next/link`. `useFullPageLoad`
 * reloads the page if it was reached any other way.
 */
export function isCardPage(pathname: string): boolean {
  return pathname === "/profile/card" || pathname.startsWith("/review/");
}

/**
 * True when the browser last loaded a card page from scratch and got here by `next/link`.
 * That page's policy still applies, so outside scripts such as Google's are blocked.
 */
export function hasCardPagePolicy(): boolean {
  const [load] = performance.getEntriesByType("navigation") as PerformanceNavigationTiming[];
  return Boolean(load) && isCardPage(new URL(load.name).pathname);
}

/** https://docs.stripe.com/security/guide#content-security-policy */
export function cardPageSecurityPolicy(nonce: string): string {
  const isDev = process.env.NODE_ENV === "development";
  const api = process.env.NEXT_PUBLIC_API_BASE_URL || (isDev ? "http://localhost:8000" : "");
  const apiOrigin = api ? new URL(api).origin : "";
  const stripeScripts = "https://js.stripe.com https://*.js.stripe.com";
  return [
    "default-src 'self'",
    // `next dev` evaluates code to hot reload.
    `script-src 'self' 'nonce-${nonce}' ${stripeScripts}${isDev ? " 'unsafe-eval'" : ""}`,
    `frame-src ${stripeScripts} https://hooks.stripe.com`,
    `connect-src 'self' https://api.stripe.com ${apiOrigin}${isDev ? " ws:" : ""}`.trim(),
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob: https://*.stripe.com",
    "font-src 'self' data:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join("; ");
}
