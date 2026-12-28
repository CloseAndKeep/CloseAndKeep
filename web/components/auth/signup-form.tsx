"use client";

import { useState } from "react";
import Link from "next/link";
import { MagicLinkForm } from "@/components/auth/magic-link-form";
import { ProviderSignInSection } from "@/components/auth/provider-sign-in-buttons";

/** The full signup form: name, company, and email, or Google or Microsoft. */
export function SignupForm({ nextPath }: { nextPath: string }) {
  const [error, setError] = useState<string | null>(null);
  const getNextPath = () => nextPath;

  return (
    <>
      <p className="mt-2 text-sm text-stone-600">
        Start tracking prospects and gift follow-ups in one place.
      </p>

      <MagicLinkForm isSignup getNextPath={getNextPath} error={error} onError={setError} />

      <ProviderSignInSection getNextPath={getNextPath} />

      <p className="mt-4 text-sm text-stone-600">
        Already have an account?{" "}
        <Link className="font-medium text-wood-dark hover:underline" href="/login">
          Sign in
        </Link>
      </p>
    </>
  );
}
