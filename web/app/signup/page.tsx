import { SignupDetailsForm } from "@/components/auth/signup-details-form";
import { SignupForm } from "@/components/auth/signup-form";
import { BrandLogo } from "@/components/brand-logo";
import { safeInternalPath } from "@/lib/utils";

/** Reads the address on the server, so the right form shows from the start. */
export default function SignupPage({
  searchParams,
}: {
  searchParams: { step?: string | string[]; next?: string | string[] };
}) {
  const next = Array.isArray(searchParams.next) ? searchParams.next[0] : searchParams.next;

  return (
    <main className="bg-cream px-4 py-16">
      <div className="mx-auto w-full max-w-md rounded-2xl border border-stone-200 bg-white/90 p-8 shadow-sm">
        <div className="mb-6 flex justify-center">
          <BrandLogo priority />
        </div>
        <h1 className="font-display text-3xl text-espresso">Create account</h1>
        {searchParams.step === "details" ? (
          <SignupDetailsForm />
        ) : (
          <SignupForm nextPath={safeInternalPath(next)} />
        )}
      </div>
    </main>
  );
}
