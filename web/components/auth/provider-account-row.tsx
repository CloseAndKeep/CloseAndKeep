"use client";

import { useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ProviderLogo } from "@/components/auth/provider-sign-in-buttons";
import { ApiError, apiFetch, fetchErrorMessage } from "@/lib/api";
import { signInErrorMessage, signInProviders, type SignInProvider } from "@/lib/provider-sign-in";

/** The API asks for a fresh login before changing how someone logs in. */
function isLoginRequired(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.detail as { code?: string } | null)?.code === "login_required"
  );
}

/** Profile row for connecting Google or Microsoft to an existing account. */
export function ProviderAccountRow({
  provider,
  connected,
  onDisconnected,
}: {
  provider: SignInProvider;
  connected: boolean;
  onDisconnected: () => void;
}) {
  const { label } = signInProviders[provider];
  const searchParams = useSearchParams();
  const [error, setError] = useState<string | null>(
    signInErrorMessage(searchParams.get("error"), provider),
  );
  const [needsLogin, setNeedsLogin] = useState(false);
  const [loading, setLoading] = useState(false);
  const needsReconnect = !connected && searchParams.get(provider) === "reconnect";

  async function connect() {
    setError(null);
    setNeedsLogin(false);
    setLoading(true);
    try {
      const { url } = await apiFetch<{ url: string }>(`/auth/${provider}/link`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ origin: window.location.origin }),
        errorMessage: `Unable to connect ${label}.`,
      });
      window.location.assign(url);
    } catch (connectError) {
      setError(fetchErrorMessage(connectError, `Unable to connect ${label}.`));
      setNeedsLogin(isLoginRequired(connectError));
      setLoading(false);
    }
  }

  async function disconnect() {
    setError(null);
    setNeedsLogin(false);
    setLoading(true);
    try {
      await apiFetch(`/auth/${provider}/disconnect`, {
        method: "POST",
        errorMessage: `Unable to disconnect ${label}.`,
      });
      onDisconnected();
    } catch (disconnectError) {
      setError(fetchErrorMessage(disconnectError, `Unable to disconnect ${label}.`));
      setNeedsLogin(isLoginRequired(disconnectError));
    } finally {
      setLoading(false);
    }
  }

  return (
    <li className="py-2.5">
      <div className="flex items-center gap-3">
        <span className="flex w-[21px] shrink-0 justify-center">
          <ProviderLogo provider={provider} />
        </span>
        <span className="text-base text-espresso">{label}</span>
        {connected ? <span className="text-sm text-stone-500">Connected</span> : null}
        <button
          type="button"
          className="ml-auto rounded text-sm font-medium text-wood-dark hover:underline disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-wood/40 focus-visible:ring-offset-2"
          aria-label={`${connected ? "Disconnect" : "Connect"} ${label}`}
          disabled={loading}
          onClick={() => void (connected ? disconnect() : connect())}
        >
          {connected ? "Disconnect" : "Connect"}
        </button>
      </div>
      {needsReconnect ? (
        <p className="mt-1 text-sm text-amber-800">
          Your email is verified. Connect {label} once more to keep using it.
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="mt-1 text-sm text-rose-700">
          {error}{" "}
          {needsLogin ? (
            <Link className="font-medium underline" href="/login?next=%2Fprofile">
              Log in
            </Link>
          ) : null}
        </p>
      ) : null}
    </li>
  );
}
