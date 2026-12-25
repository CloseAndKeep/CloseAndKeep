"use client";

import { useState } from "react";
import Link from "next/link";
import { GoogleSignInSection } from "@/components/auth/google-sign-in-button";
import { MagicLinkForm } from "@/components/auth/magic-link-form";
import { BrandLogo } from "@/components/brand-logo";
import { googleSignInEnabled, startGoogleSignIn } from "@/lib/google-sign-in";
import { safeInternalPath } from "@/lib/utils";

/** Read on click, not while rendering, so this page can stay static for search engines. */
function getNextPath() {
  return safeInternalPath(new URLSearchParams(window.location.search).get("next"));
}

export default function SignupPage() {
  const [error, setError] = useState<string | null>(null);

  return (
    <main className="bg-cream px-4 py-16">
      <div className="mx-auto w-full max-w-md rounded-2xl border border-stone-200 bg-white/90 p-8 shadow-sm">
        <div className="mb-6 flex justify-center">
          <BrandLogo priority />
        </div>
        <h1 className="font-display text-3xl text-espresso">Create account</h1>
        <p className="mt-2 text-sm text-stone-600">
          Start tracking prospects and gift follow-ups in one place.
        </p>

        {googleSignInEnabled ? (
          <GoogleSignInSection onClick={() => startGoogleSignIn(getNextPath())} />
        ) : null}

        <MagicLinkForm isSignup getNextPath={getNextPath} error={error} onError={setError} />

        <p className="mt-4 text-sm text-stone-600">
          Already have an account?{" "}
          <Link className="font-medium text-wood-dark hover:underline" href="/login">
            Sign in
          </Link>
        </p>
      </div>
    </main>
  );
}
