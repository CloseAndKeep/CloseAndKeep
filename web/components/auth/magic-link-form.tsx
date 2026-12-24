"use client";

import { FormEvent, useState } from "react";
import { AccountDetailsFields } from "@/components/auth/account-details-fields";
import { Button } from "@/components/ui/button";
import { apiFetch, fetchErrorMessage } from "@/lib/api";
import { rememberLoginEmail } from "@/lib/magic-link";

/** Asks for an email and sends a one-time login link to it. */
export function MagicLinkForm({
  isSignup = false,
  getNextPath,
  error,
  onError,
  disabled,
}: {
  /** Also ask for the name and company a new account needs. */
  isSignup?: boolean;
  /** Page to open after the link is used. */
  getNextPath: () => string;
  /** Owned by the page, so its other sign-in options can show errors here too. */
  error: string | null;
  onError: (message: string | null) => void;
  disabled?: boolean;
}) {
  const [name, setName] = useState("");
  const [company, setCompany] = useState("");
  const [email, setEmail] = useState("");
  const [sentTo, setSentTo] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onError(null);
    setLoading(true);
    try {
      await apiFetch("/auth/magic-link", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email,
          next: getNextPath(),
          origin: window.location.origin,
          ...(isSignup ? { name, company } : {}),
        }),
        errorMessage: "Could not send the email.",
      });
      rememberLoginEmail(email.trim());
      setSentTo(email.trim());
    } catch (submitError) {
      onError(fetchErrorMessage(submitError, "Could not send the email."));
    } finally {
      setLoading(false);
    }
  }

  if (sentTo) {
    return (
      <div className="mt-6 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-900">
        <p className="font-medium">Check your email</p>
        <p className="mt-1 break-words">
          We sent a link to {sentTo}. It works once and expires in 10 minutes.
        </p>
        <button
          type="button"
          className="mt-3 font-medium underline"
          onClick={() => setSentTo(null)}
        >
          Send it again or change the email
        </button>
      </div>
    );
  }

  return (
    <form className="mt-6 space-y-4" onSubmit={onSubmit}>
      {isSignup ? (
        <AccountDetailsFields
          name={name}
          company={company}
          onNameChange={setName}
          onCompanyChange={setCompany}
        />
      ) : null}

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

      <Button type="submit" className="w-full" disabled={disabled || loading}>
        {loading ? "Sending..." : isSignup ? "Email me a signup link" : "Email me a login link"}
      </Button>
    </form>
  );
}
