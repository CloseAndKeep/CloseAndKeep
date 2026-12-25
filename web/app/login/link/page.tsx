"use client";

import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AccountDetailsFields } from "@/components/auth/account-details-fields";
import { BrandLogo } from "@/components/brand-logo";
import { Button } from "@/components/ui/button";
import { ApiError, apiFetch, fetchErrorMessage } from "@/lib/api";
import { clearPendingLogin, forgetLoginEmail, rememberedLoginEmail } from "@/lib/magic-link";
import { safeInternalPath } from "@/lib/utils";

type ConfirmResponse = { status: "ok"; next_path: string } | { status: "details_required" };

/**
 * Where the emailed link opens. The link is used only when the button is clicked, because
 * email scanners open links and would otherwise use it up first.
 */
export default function LoginLinkPage() {
  const router = useRouter();
  const [token, setToken] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [askEmail, setAskEmail] = useState(false);
  const [isSignup, setIsSignup] = useState(false);
  const [name, setName] = useState("");
  const [company, setCompany] = useState("");
  const [needsDetails, setNeedsDetails] = useState(false);
  const [expired, setExpired] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    const params = new URLSearchParams(window.location.hash.slice(1));
    const linkToken = params.get("token");
    if (!linkToken) return;
    setToken(linkToken);
    setIsSignup(params.has("signup"));
    // Hide the token from the address bar and history.
    window.history.replaceState(null, "", window.location.pathname);
    const remembered = rememberedLoginEmail();
    setEmail(remembered);
    setAskEmail(!remembered);
  }, []);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const result = await apiFetch<ConfirmResponse>("/auth/magic-link/confirm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token, email, ...(needsDetails ? { name, company } : {}) }),
        errorMessage: "Could not log in.",
      });
      if (result.status === "ok") {
        forgetLoginEmail();
        clearPendingLogin();
        router.replace(safeInternalPath(result.next_path));
        return;
      }
      if (needsDetails) {
        setError("Enter your name and company.");
      }
      setNeedsDetails(true);
      setAskEmail(false);
      setLoading(false);
    } catch (submitError) {
      if (submitError instanceof ApiError && submitError.status === 400) {
        setExpired(true);
      } else {
        // 403: the link was sent to another email, so ask which one.
        if (submitError instanceof ApiError && submitError.status === 403) {
          setEmail("");
          setAskEmail(true);
        }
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
          {expired ? "Link expired" : needsDetails ? "Finish your account" : isSignup ? "Verify your email" : "Log in"}
        </h1>
        <p className="mt-2 text-sm text-stone-600">
          {expired
            ? "This link has expired or was already used."
            : needsDetails
              ? "Your email is confirmed. Tell us who you are to create your account."
              : askEmail
                ? "Enter the email this link was sent to."
                : token
                  ? isSignup
                    ? `Click below to verify ${email} and open your account.`
                    : `Click below to finish logging in as ${email}.`
                  : "Open the link in your email to log in."}
        </p>

        {expired || !token ? (
          <Link
            href="/login"
            className="mt-6 inline-flex w-full items-center justify-center rounded-full bg-wood px-5 py-2.5 text-sm font-medium text-white shadow-sm transition-colors hover:bg-wood-dark"
          >
            Get a new link
          </Link>
        ) : (
          <form className="mt-6 space-y-4" onSubmit={onSubmit}>
            {askEmail ? (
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
            ) : null}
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
              {loading ? "One moment..." : needsDetails ? "Create account" : isSignup ? "Verify email" : "Log in"}
            </Button>
          </form>
        )}
      </div>
    </main>
  );
}
