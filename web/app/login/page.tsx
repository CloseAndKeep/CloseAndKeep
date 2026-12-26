"use client";

import { Suspense, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { GoogleSignInSection } from "@/components/auth/google-sign-in-button";
import { MagicLinkForm } from "@/components/auth/magic-link-form";
import { BrandLogo } from "@/components/brand-logo";
import { Button } from "@/components/ui/button";
import { apiFetch, fetchErrorMessage } from "@/lib/api";
import { googleErrorMessage, googleSignInEnabled, startGoogleSignIn } from "@/lib/google-sign-in";
import { safeInternalPath } from "@/lib/utils";

// Only in `next dev`: signs in as the dev user that scripts/setup.sh creates, through
// POST /auth/dev-login (which only exists locally). Production builds drop this button.
const localLoginEnabled = process.env.NODE_ENV === "development";

export default function LoginPage() {
  return (
    <Suspense fallback={<main className="bg-cream px-4 py-16" />}>
      <LoginForm />
    </Suspense>
  );
}

function LoginForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const [error, setError] = useState<string | null>(
    googleErrorMessage(searchParams.get("error")),
  );
  const [localLoading, setLocalLoading] = useState(false);
  const nextPath = safeInternalPath(searchParams.get("next"));

  async function localLogin() {
    setError(null);
    setLocalLoading(true);
    try {
      await apiFetch("/auth/dev-login", {
        method: "POST",
        errorMessage: "Local login failed. Run scripts/setup.sh to create the dev user.",
      });
      router.replace(nextPath);
    } catch (loginError) {
      setError(fetchErrorMessage(loginError, "Local login failed."));
    } finally {
      setLocalLoading(false);
    }
  }

  return (
    <main className="bg-cream px-4 py-16">
      <div className="mx-auto w-full max-w-md rounded-2xl border border-stone-200 bg-white/90 p-8 shadow-sm">
        <div className="mb-6 flex justify-center">
          <BrandLogo priority />
        </div>
        <h1 className="font-display text-3xl text-espresso">Login</h1>

        {googleSignInEnabled ? (
          <GoogleSignInSection onClick={() => startGoogleSignIn(nextPath)} />
        ) : null}

        <MagicLinkForm getNextPath={() => nextPath} error={error} onError={setError} />

        {localLoginEnabled ? (
          <Button
            type="button"
            variant="secondary"
            className="mt-3 w-full"
            disabled={localLoading}
            onClick={() => void localLogin()}
          >
            {localLoading ? "Signing in..." : "Local login"}
          </Button>
        ) : null}

        <p className="mt-4 text-sm text-stone-600">
          Need an account?{" "}
          <Link
            className="font-medium text-wood-dark hover:underline"
            href={`/signup?next=${encodeURIComponent(nextPath)}`}
          >
            Create one
          </Link>
        </p>
      </div>
    </main>
  );
}
