import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { cardPageSecurityPolicy, isCardPage } from "@/lib/card-pages";

/** Must match API `SESSION_COOKIE_NAME` (default in api/app/config.py). */
const SESSION_COOKIE = "closeandkeep_session";

/**
 * Soft edge gate for protected app routes when the session cookie is first-party
 * (same-origin `/__cak_api` proxy). Skipped on localhost and when
 * `NEXT_PUBLIC_API_BASE_URL` points the browser at a cross-origin API — in those
 * setups the cookie lives on the API host and AuthGuard remains the gate.
 */
function redirectToLogin(request: NextRequest): NextResponse | null {
  const host = request.nextUrl.hostname;
  const isLocal = host === "localhost" || host === "127.0.0.1";
  const crossOriginApi = Boolean(process.env.NEXT_PUBLIC_API_BASE_URL);
  if (isLocal || crossOriginApi || request.cookies.get(SESSION_COOKIE)?.value) {
    return null;
  }

  const login = new URL("/login", request.url);
  login.searchParams.set("next", `${request.nextUrl.pathname}${request.nextUrl.search}`);
  return NextResponse.redirect(login);
}

/** Pages with a card form run no scripts but ours and Stripe's; the browser enforces it. */
function withCardPagePolicy(request: NextRequest): NextResponse {
  const nonce = btoa(crypto.randomUUID());
  const policy = cardPageSecurityPolicy(request.nextUrl.pathname, nonce);
  const headers = new Headers(request.headers);
  // Next.js reads the nonce from this request header and adds it to its own scripts.
  headers.set("Content-Security-Policy", policy);
  const response = NextResponse.next({ request: { headers } });
  response.headers.set("Content-Security-Policy", policy);
  return response;
}

export function middleware(request: NextRequest) {
  const login = redirectToLogin(request);
  if (login) {
    return login;
  }
  return isCardPage(request.nextUrl.pathname) ? withCardPagePolicy(request) : NextResponse.next();
}

export const config = {
  matcher: [
    "/dashboard",
    "/dashboard/:path*",
    "/prospects",
    "/prospects/:path*",
    "/orders",
    "/orders/:path*",
    "/follow-ups",
    "/follow-ups/:path*",
    "/api-keys",
    "/api-keys/:path*",
    "/ai-connections",
    "/ai-connections/:path*",
    "/integrations",
    "/integrations/:path*",
    "/oauth/mcp/authorize",
    "/profile",
    "/profile/:path*",
    "/review/:path*",
    "/gifts",
    "/gifts/:path*",
    "/admin",
    "/admin/:path*",
  ],
};
