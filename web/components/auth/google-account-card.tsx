"use client";

import { useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { GoogleSignInButton } from "@/components/auth/google-sign-in-button";
import { Button } from "@/components/ui/button";
import { ApiError, apiFetch, fetchErrorMessage } from "@/lib/api";
import { googleErrorMessage } from "@/lib/google-sign-in";

/** The API asks for a fresh login before changing how someone logs in. */
function isLoginRequired(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.detail as { code?: string } | null)?.code === "login_required"
  );
}

/** Profile section for connecting Google to an existing account. */
export function GoogleAccountCard({
  connected,
  onDisconnected,
}: {
  connected: boolean;
  onDisconnected: () => void;
}) {
  const searchParams = useSearchParams();
  const [error, setError] = useState<string | null>(
    googleErrorMessage(searchParams.get("error")),
  );
  const [needsLogin, setNeedsLogin] = useState(false);
  const [loading, setLoading] = useState(false);
  const justConnected = connected && searchParams.get("google") === "connected";

  const needsReconnect = !connected && searchParams.get("google") === "reconnect";

  async function connect() {
    setError(null);
    setNeedsLogin(false);
    setLoading(true);
    try {
      const { url } = await apiFetch<{ url: string }>("/auth/google/link", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ origin: window.location.origin }),
        errorMessage: "Unable to connect Google.",
      });
      window.location.assign(url);
    } catch (connectError) {
      setError(fetchErrorMessage(connectError, "Unable to connect Google."));
      setNeedsLogin(isLoginRequired(connectError));
      setLoading(false);
    }
  }

  async function disconnect() {
    setError(null);
    setNeedsLogin(false);
    setLoading(true);
    try {
      await apiFetch("/auth/google/disconnect", {
        method: "POST",
        errorMessage: "Unable to disconnect Google.",
      });
      onDisconnected();
    } catch (disconnectError) {
      setError(fetchErrorMessage(disconnectError, "Unable to disconnect Google."));
      setNeedsLogin(isLoginRequired(disconnectError));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="mt-6 rounded-2xl border border-stone-200/90 bg-white/90 p-8 shadow-sm">
      <h2 className="font-display text-xl text-espresso">Google sign-in</h2>
      <p className="mt-1 text-sm text-stone-600">
        {connected
          ? "Connected. You can log in with your Google account."
          : "Connect your Google account to log in with one click."}
      </p>
      {needsReconnect ? (
        <p className="mt-4 rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">
          Your email is verified. Connect Google once more to keep using it.
        </p>
      ) : null}
      {justConnected ? (
        <p className="mt-4 rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">
          Google connected.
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
            Disconnect Google
          </Button>
        ) : (
          <GoogleSignInButton onClick={() => void connect()} disabled={loading} />
        )}
      </div>
    </div>
  );
}
