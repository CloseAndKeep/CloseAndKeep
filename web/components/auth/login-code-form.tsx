"use client";

import { FormEvent, useState } from "react";
import { useRouter } from "next/navigation";
import { Button } from "@/components/ui/button";
import { apiFetch, fetchErrorMessage } from "@/lib/api";
import {
  clearPendingLogin,
  forgetLoginEmail,
  SIGNUP_DETAILS_PATH,
  type LoginResult,
  type PendingLogin,
} from "@/lib/magic-link";
import { safeInternalPath } from "@/lib/utils";

/** Takes the 6-digit code from the login email. */
export function LoginCodeForm({
  pending,
  error,
  onError,
  onRestart,
}: {
  pending: PendingLogin;
  error: string | null;
  onError: (message: string | null) => void;
  /** Go back to the email form. */
  onRestart: () => void;
}) {
  const router = useRouter();
  const [code, setCode] = useState("");
  const [loading, setLoading] = useState(false);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onError(null);
    setLoading(true);
    try {
      const result = await apiFetch<LoginResult>("/auth/magic-link/code", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ request_id: pending.requestId, code }),
        errorMessage: "Could not log in.",
      });
      clearPendingLogin();
      forgetLoginEmail();
      router.replace(
        result.status === "ok" ? safeInternalPath(result.next_path) : SIGNUP_DETAILS_PATH,
      );
    } catch (submitError) {
      onError(fetchErrorMessage(submitError, "Could not log in."));
      setLoading(false);
    }
  }

  return (
    <form className="mt-6 space-y-4" onSubmit={onSubmit}>
      <p className="break-words text-sm text-stone-600">
        We sent a code to <span className="font-medium text-stone-800">{pending.email}</span>.
        Enter it here, or click the link in the email.
      </p>
      <div>
        <label className="mb-1 block text-sm font-medium text-stone-700" htmlFor="code">
          6-digit code
        </label>
        <input
          id="code"
          type="text"
          inputMode="numeric"
          autoComplete="one-time-code"
          autoFocus
          className="field-input text-center text-lg tracking-[0.4em]"
          value={code}
          onChange={(event) => setCode(event.target.value.replace(/\D/g, "").slice(0, 6))}
          pattern="[0-9]{6}"
          title="The 6 digits from our email"
          required
        />
      </div>

      {error ? (
        <p className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}
        </p>
      ) : null}

      <Button type="submit" className="w-full" disabled={loading}>
        {loading ? "One moment..." : pending.isSignup ? "Verify email" : "Log in"}
      </Button>
      <button
        type="button"
        className="w-full text-sm font-medium text-wood-dark hover:underline"
        onClick={onRestart}
      >
        Send it again or change the email
      </button>
    </form>
  );
}
