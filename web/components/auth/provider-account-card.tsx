"use client";

import { useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ProviderSignInButton } from "@/components/auth/provider-sign-in-buttons";
import { Button } from "@/components/ui/button";
import { ApiError, apiFetch, fetchErrorMessage } from "@/lib/api";
import { signInErrorMessage, signInProviders, type SignInProvider } from "@/lib/provider-sign-in";

/** The API asks for a fresh login before changing how someone logs in. */
function isLoginRequired(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.detail as { code?: string } | null)?.code === "login_required"
  );
}

/** Profile section for connecting Google or Microsoft to an existing account. */
export function ProviderAccountCard({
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
  const justConnected = connected && searchParams.get(provider) === "connected";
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
    <div className="mt-6 rounded-2xl border border-stone-200/90 bg-white/90 p-8 shadow-sm">
      <h2 className="font-display text-xl text-espresso">{label} sign-in</h2>
      <p className="mt-1 text-sm text-stone-600">
        {connected
          ? `Connected. You can log in with your ${label} account.`
          : `Connect your ${label} account to log in with one click.`}
      </p>
      {needsReconnect ? (
        <p className="mt-4 rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">
          Your email is verified. Connect {label} once more to keep using it.
        </p>
      ) : null}
      {justConnected ? (
        <p className="mt-4 rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">
          {label} connected.
        </p>
      ) : null}
      {error ? (
        <p className="mt-4 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}{" "}
          {needsLogin ? (
            <Link className="font-medium underline" href="/login?next=%2Fprofile">
              Log in
            </Link>
          ) : null}
        </p>
      ) : null}
      <div className="mt-5">
        {connected ? (
          <Button variant="secondary" disabled={loading} onClick={() => void disconnect()}>
            Disconnect {label}
          </Button>
        ) : (
          <ProviderSignInButton
            provider={provider}
            onClick={() => void connect()}
            disabled={loading}
          />
        )}
      </div>
    </div>
  );
}
