"use client";

import { FormEvent, Suspense, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { ApiError, apiFetch, fetchErrorMessage } from "@/lib/api";
import { BrandLogo } from "@/components/brand-logo";
import { Button } from "@/components/ui/button";
import { safeInternalPath } from "@/lib/utils";

type VerifyResponse = { status: "ok"; next_path: string } | { status: "password_required" };

export default function VerifyEmailPage() {
  return (
    <Suspense fallback={<main className="bg-cream px-4 py-16" />}>
      <VerifyEmailContent />
    </Suspense>
  );
}

function VerifyEmailContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const token = searchParams.get("token")?.trim() ?? "";
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<"pending" | "password" | "ok" | "error">(
    token ? "pending" : "error",
  );
  const [password, setPassword] = useState("");
  const [saving, setSaving] = useState(false);

  const verify = useCallback(
    async (choice: { password?: string; remove_password?: boolean } = {}) => {
      const result = await apiFetch<VerifyResponse>("/auth/verify-email", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token, ...choice }),
        errorMessage: "Could not verify email.",
      });
      if (result.status === "password_required") {
        setStatus("password");
        return;
      }
      setStatus("ok");
      router.replace(safeInternalPath(result.next_path));
    },
    [router, token],
  );

  useEffect(() => {
    if (!token) {
      setError("The verification link is malformed. Please resend it and try again.");
      setStatus("error");
      return;
    }

    verify().catch((verifyError) => {
      setError(fetchErrorMessage(verifyError, "Could not verify email."));
      setStatus("error");
    });
  }, [token, verify]);

  async function finish(choice: { password?: string; remove_password?: boolean }) {
    setError(null);
    setSaving(true);
    try {
      await verify(choice);
    } catch (verifyError) {
      setError(fetchErrorMessage(verifyError, "Could not verify email."));
      if (verifyError instanceof ApiError && verifyError.status === 400) {
        setStatus("error");
      }
      setSaving(false);
    }
  }

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void finish({ password });
  }

  return (
    <main className="bg-cream px-4 py-16">
      <div className="mx-auto w-full max-w-md rounded-2xl border border-stone-200 bg-white/90 p-8 shadow-sm">
        <div className="mb-6 flex justify-center">
          <BrandLogo priority />
        </div>
        <h1 className="font-display text-3xl text-espresso">Verify email</h1>

        {status === "pending" ? (
          <p className="mt-2 text-sm text-stone-600">Confirming your email address…</p>
        ) : null}

        {status === "password" ? (
          <form className="mt-2 space-y-4" onSubmit={onSubmit}>
            <p className="text-sm text-stone-600">
              This account was created with a password. Enter it to finish.
            </p>
            <div>
              <label className="mb-1 block text-sm font-medium text-stone-700" htmlFor="password">
                Password
              </label>
              <input
                id="password"
                type="password"
                autoComplete="current-password"
                className="field-input"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                required
              />
            </div>
            {error ? (
              <p className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
                {error}
              </p>
            ) : null}
            <Button type="submit" className="w-full" disabled={saving}>
              Verify email
            </Button>
            <button
              type="button"
              className="w-full text-sm font-medium text-wood-dark hover:underline"
              disabled={saving}
              onClick={() => void finish({ remove_password: true })}
            >
              I did not set this password. Remove it.
            </button>
          </form>
        ) : null}

        {status === "ok" ? (
          <p className="mt-2 text-sm text-stone-600">Email verified. Redirecting…</p>
        ) : null}

        {status === "error" ? (
          <>
            <p className="mt-2 text-sm text-stone-600">
              {error || "This link is invalid. Please resend and try again."}
            </p>
            <div className="mt-6 flex flex-col gap-3">
              <Link
                href="/check-email"
                className="inline-flex w-full items-center justify-center gap-2 rounded-full border border-transparent bg-wood px-5 py-2.5 text-sm font-medium text-white shadow-sm transition-colors hover:bg-wood-dark"
              >
                Resend verification email
              </Link>
              <p className="text-sm text-stone-600">
                Or{" "}
                <Link className="font-medium text-wood-dark hover:underline" href="/login">
                  sign in
                </Link>
                .
              </p>
            </div>
          </>
        ) : null}
      </div>
    </main>
  );
}
