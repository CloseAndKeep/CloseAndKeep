"use client";

import { FormEvent, useEffect, useState } from "react";
import { LoginCodeForm } from "@/components/auth/login-code-form";
import { Button } from "@/components/ui/button";
import { apiFetch, fetchErrorMessage } from "@/lib/api";
import {
  clearPendingLogin,
  loadPendingLogin,
  rememberLoginEmail,
  savePendingLogin,
  type PendingLogin,
} from "@/lib/magic-link";

/** Asks for an email, sends a one-time code and link to it, then takes the code. */
export function MagicLinkForm({
  getNextPath,
  error,
  onError,
}: {
  /** Page to open after logging in. */
  getNextPath: () => string;
  /** Owned by the page, so its other sign-in options can show errors here too. */
  error: string | null;
  onError: (message: string | null) => void;
}) {
  const [email, setEmail] = useState("");
  const [pending, setPending] = useState<PendingLogin | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    const saved = loadPendingLogin();
    if (saved) {
      setPending(saved);
      setEmail(saved.email);
    }
  }, []);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onError(null);
    setLoading(true);
    try {
      const result = await apiFetch<{ request_id: string }>("/auth/magic-link", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email,
          next: getNextPath(),
          origin: window.location.origin,
        }),
        errorMessage: "Could not send the email.",
      });
      rememberLoginEmail(email.trim());
      const sent = { requestId: result.request_id, email: email.trim() };
      savePendingLogin(sent);
      setPending(sent);
    } catch (submitError) {
      onError(fetchErrorMessage(submitError, "Could not send the email."));
    } finally {
      setLoading(false);
    }
  }

  if (pending) {
    return (
      <LoginCodeForm
        pending={pending}
        error={error}
        onError={onError}
        onRestart={() => {
          clearPendingLogin();
          onError(null);
          setPending(null);
        }}
      />
    );
  }

  return (
    <form className="mt-6 space-y-4" onSubmit={onSubmit}>
      <div>
        <label className="mb-1 block text-sm font-medium text-stone-700" htmlFor="email">
          Email
        </label>
        <input
          id="email"
          type="email"
          autoComplete="email"
          className="field-input"
          value={email}
          onChange={(event) => setEmail(event.target.value)}
          required
        />
      </div>

      {error ? (
        <p className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}
        </p>
      ) : null}

      <Button type="submit" className="w-full" disabled={loading}>
        {loading ? "Sending..." : "Continue with email"}
      </Button>
    </form>
  );
}
