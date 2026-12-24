"use client";

import { useState } from "react";
import { useSearchParams } from "next/navigation";
import { GoogleSignInButton } from "@/components/auth/google-sign-in-button";
import { apiFetch, fetchErrorMessage } from "@/lib/api";
import { googleErrorMessage } from "@/lib/google-sign-in";

/** Profile section for connecting Google to an existing account. */
export function GoogleAccountCard({ connected }: { connected: boolean }) {
  const searchParams = useSearchParams();
  const [error, setError] = useState<string | null>(
    googleErrorMessage(searchParams.get("error")),
  );
  const [loading, setLoading] = useState(false);
  const justConnected = connected && searchParams.get("google") === "connected";

  async function connect() {
    setError(null);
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
      setLoading(false);
    }
  }

  return (
    <div className="mt-6 rounded-2xl border border-stone-200/90 bg-white/90 p-8 shadow-sm">
      <h2 className="font-display text-xl text-espresso">Google sign-in</h2>
      <p className="mt-1 text-sm text-stone-600">
        {connected
          ? "Connected. You can log in with your Google account."
          : "Connect your Google account to log in without a password."}
      </p>
      {justConnected ? (
        <p className="mt-4 rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">
          Google connected.
        </p>
      ) : null}
      {error ? (
        <p className="mt-4 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}
        </p>
      ) : null}
      {connected ? null : (
        <div className="mt-5">
          <GoogleSignInButton onClick={() => void connect()} disabled={loading} />
        </div>
      )}
    </div>
  );
}
