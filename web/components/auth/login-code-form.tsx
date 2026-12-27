"use client";

import { FormEvent, useState } from "react";
import { useRouter } from "next/navigation";
import { AccountDetailsFields } from "@/components/auth/account-details-fields";
import { Button } from "@/components/ui/button";
import { apiFetch, fetchErrorMessage } from "@/lib/api";
import { clearPendingLogin, forgetLoginEmail, type PendingLogin } from "@/lib/magic-link";
import { safeInternalPath } from "@/lib/utils";

type ConfirmResponse = { status: "ok"; next_path: string } | { status: "details_required" };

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
  const [name, setName] = useState(pending.microsoft?.name ?? "");
  const [company, setCompany] = useState("");
  const [needsDetails, setNeedsDetails] = useState(false);
  const [loading, setLoading] = useState(false);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onError(null);
    setLoading(true);
    try {
      const result = await apiFetch<ConfirmResponse>("/auth/magic-link/code", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          request_id: pending.requestId,
          code,
          ...(needsDetails ? { name, company } : {}),
        }),
        errorMessage: "Could not log in.",
      });
      if (result.status === "ok") {
        clearPendingLogin();
        forgetLoginEmail();
        router.replace(safeInternalPath(result.next_path));
        return;
      }
      if (needsDetails) {
        onError("Enter your name and company.");
      }
      setNeedsDetails(true);
    } catch (submitError) {
      onError(fetchErrorMessage(submitError, "Could not log in."));
    }
    setLoading(false);
  }

  return (
    <form className="mt-6 space-y-4" onSubmit={onSubmit}>
      {needsDetails ? (
        <>
          <p className="text-sm text-stone-600">
            Your email is confirmed. Tell us who you are to create your account.
          </p>
          <AccountDetailsFields
            name={name}
            company={company}
            onNameChange={setName}
            onCompanyChange={setCompany}
          />
        </>
      ) : (
        <>
          <p className="break-words text-sm text-stone-600">
            We sent a code to <span className="font-medium text-stone-800">{pending.email}</span>.{" "}
            {pending.microsoft
              ? "Enter it here to finish signing in with Microsoft. We only ask the first time."
              : "Enter it here, or click the link in the email."}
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
        </>
      )}

      {error ? (
        <p className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}
        </p>
      ) : null}

      <Button type="submit" className="w-full" disabled={loading}>
        {loading
          ? "One moment..."
          : needsDetails
            ? "Create account"
            : pending.isSignup
              ? "Verify email"
              : "Log in"}
      </Button>
      <button
        type="button"
        className="w-full text-sm font-medium text-wood-dark hover:underline"
        onClick={onRestart}
      >
        {pending.microsoft ? "Log in another way" : "Send it again or change the email"}
      </button>
    </form>
  );
}
