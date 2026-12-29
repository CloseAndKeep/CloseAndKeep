import { SignupDetailsForm } from "@/components/auth/signup-details-form";
import { BrandLogo } from "@/components/brand-logo";

/** The login page sends someone new here once their email is confirmed. */
export default function SignupPage() {
  return (
    <main className="bg-cream px-4 py-16">
      <div className="mx-auto w-full max-w-md rounded-2xl border border-stone-200 bg-white/90 p-8 shadow-sm">
        <div className="mb-6 flex justify-center">
          <BrandLogo priority />
        </div>
        <h1 className="font-display text-3xl text-espresso">Create account</h1>
        <SignupDetailsForm />
      </div>
    </main>
  );
}
