"use client";

import { Suspense, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { GoogleSignInSection } from "@/components/auth/google-sign-in-button";
import { MagicLinkForm } from "@/components/auth/magic-link-form";
import { BrandLogo } from "@/components/brand-logo";
import { googleErrorMessage, googleSignInEnabled, startGoogleSignIn } from "@/lib/google-sign-in";
import { safeInternalPath } from "@/lib/utils";

export default function LoginPage() {
  return (
    <Suspense fallback={<main className="bg-cream px-4 py-16" />}>
      <LoginForm />
    </Suspense>
  );
}

function LoginForm() {
  const searchParams = useSearchParams();
  const [error, setError] = useState<string | null>(
    googleErrorMessage(searchParams.get("error")),
  );
  const nextPath = safeInternalPath(searchParams.get("next"));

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
