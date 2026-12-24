"use client";

import { FormEvent, Suspense, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { AccountDetailsFields } from "@/components/auth/account-details-fields";
import { BrandLogo } from "@/components/brand-logo";
import { Button } from "@/components/ui/button";
import { ApiError, apiFetch, fetchErrorMessage } from "@/lib/api";
import { safeInternalPath } from "@/lib/utils";

type ConfirmResponse = { status: "ok"; next_path: string } | { status: "details_required" };

export default function LoginLinkPage() {
  return (
    <Suspense fallback={<main className="bg-cream px-4 py-16" />}>
      <LoginLinkContent />
    </Suspense>
  );
}

/**
 * Where the emailed link opens. The link is used only when the button is clicked, because
 * email scanners open links and would otherwise use it up first.
 */
function LoginLinkContent() {
  const router = useRouter();
  const token = useSearchParams().get("token")?.trim() ?? "";
  const [name, setName] = useState("");
  const [company, setCompany] = useState("");
  const [needsDetails, setNeedsDetails] = useState(false);
  const [expired, setExpired] = useState(!token);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const result = await apiFetch<ConfirmResponse>("/auth/magic-link/confirm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(needsDetails ? { token, name, company } : { token }),
        errorMessage: "Could not log in.",
      });
      if (result.status === "ok") {
        router.replace(safeInternalPath(result.next_path));
        return;
      }
      if (needsDetails) {
        setError("Enter your name and company.");
      }
      setNeedsDetails(true);
      setLoading(false);
    } catch (submitError) {
      if (submitError instanceof ApiError && submitError.status === 400) {
        setExpired(true);
      } else {
        setError(fetchErrorMessage(submitError, "Could not log in."));
      }
      setLoading(false);
    }
  }

  return (
    <main className="bg-cream px-4 py-16">
      <div className="mx-auto w-full max-w-md rounded-2xl border border-stone-200 bg-white/90 p-8 shadow-sm">
        <div className="mb-6 flex justify-center">
          <BrandLogo priority />
        </div>
        <h1 className="font-display text-3xl text-espresso">
          {expired ? "Link expired" : needsDetails ? "Finish your account" : "Log in"}
        </h1>
        <p className="mt-2 text-sm text-stone-600">
          {expired
            ? "This login link has expired or was already used."
            : needsDetails
              ? "Your email is confirmed. Tell us who you are to create your account."
              : "Click below to finish logging in to CloseAndKeep."}
        </p>

        {expired ? (
          <Link
            href="/login"
            className="mt-6 inline-flex w-full items-center justify-center rounded-full bg-wood px-5 py-2.5 text-sm font-medium text-white shadow-sm transition-colors hover:bg-wood-dark"
          >
            Get a new link
          </Link>
        ) : (
          <form className="mt-6 space-y-4" onSubmit={onSubmit}>
            {needsDetails ? (
              <AccountDetailsFields
                name={name}
                company={company}
                onNameChange={setName}
                onCompanyChange={setCompany}
              />
            ) : null}
            {error ? (
              <p className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
                {error}
              </p>
            ) : null}
            <Button type="submit" className="w-full" disabled={loading}>
              {loading ? "Logging in..." : needsDetails ? "Create account" : "Log in"}
            </Button>
          </form>
        )}
      </div>
    </main>
  );
}
