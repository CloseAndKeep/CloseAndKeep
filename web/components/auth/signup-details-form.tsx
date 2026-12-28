"use client";

import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AccountDetailsFields } from "@/components/auth/account-details-fields";
import { Button } from "@/components/ui/button";
import { ApiError, apiFetch, fetchErrorMessage } from "@/lib/api";
import { safeInternalPath } from "@/lib/utils";

type SignupDetails = { name: string | null; email_verified: boolean };

/**
 * The last step for someone new who confirmed their email with a code, a link, Google, or
 * Microsoft. The API remembers who they are in a cookie. The account is created here.
 */
export function SignupDetailsForm() {
  const router = useRouter();
  const [details, setDetails] = useState<SignupDetails | null>(null);
  const [name, setName] = useState("");
  const [company, setCompany] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // There is nothing left to finish: it timed out, or the email already has an account.
  const [ended, setEnded] = useState(false);

  function showError(requestError: unknown, fallback: string) {
    setError(fetchErrorMessage(requestError, fallback));
    setEnded(requestError instanceof ApiError && [404, 409].includes(requestError.status));
  }

  useEffect(() => {
    let active = true;
    apiFetch<SignupDetails>("/auth/signup/details", { errorMessage: "Could not load this page." })
      .then((found) => {
        if (!active) return;
        setDetails(found);
        setName((typed) => typed || (found.name ?? ""));
      })
      .catch((loadError) => {
        if (active) showError(loadError, "Could not load this page.");
      });
    return () => {
      active = false;
    };
  }, []);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const result = await apiFetch<{ next_path: string }>("/auth/signup/details", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, company }),
        errorMessage: "Could not create your account.",
      });
      router.replace(safeInternalPath(result.next_path));
    } catch (submitError) {
      showError(submitError, "Could not create your account.");
      setLoading(false);
    }
  }

  const errorBox = error ? (
    <p
      role="alert"
      className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700"
    >
      {error}
    </p>
  ) : null;

  if (ended) {
    return (
      <div className="mt-6 space-y-4">
        {errorBox}
        <Link
          href="/login"
          className="inline-flex w-full items-center justify-center rounded-full bg-wood px-5 py-2.5 text-sm font-medium text-white shadow-sm transition-colors hover:bg-wood-dark"
        >
          Go to login
        </Link>
      </div>
    );
  }

  return (
    <form className="mt-6 space-y-4" onSubmit={onSubmit}>
      <p className="text-sm text-stone-600">
        {details?.email_verified ? "Your email is confirmed. " : ""}
        Tell us who you are to create your account.
      </p>
      <AccountDetailsFields
        name={name}
        company={company}
        onNameChange={setName}
        onCompanyChange={setCompany}
      />
      {errorBox}
      <Button type="submit" className="w-full" disabled={loading}>
        {loading ? "One moment..." : "Create account"}
      </Button>
    </form>
  );
}
