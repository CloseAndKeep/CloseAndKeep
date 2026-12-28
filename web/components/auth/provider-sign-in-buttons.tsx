import Image from "next/image";
import { signInProviders, startSignIn, type SignInProvider } from "@/lib/provider-sign-in";
import { cn } from "@/lib/utils";

const focusRing =
  "transition-opacity disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-wood/40 focus-visible:ring-offset-2 focus-visible:ring-offset-cream";

function MicrosoftLogo() {
  return (
    <svg aria-hidden="true" className="shrink-0" width="21" height="21" viewBox="0 0 21 21">
      <rect x="1" y="1" width="9" height="9" fill="#F25022" />
      <rect x="11" y="1" width="9" height="9" fill="#7FBA00" />
      <rect x="1" y="11" width="9" height="9" fill="#00A4EF" />
      <rect x="11" y="11" width="9" height="9" fill="#FFB900" />
    </svg>
  );
}

/** The provider's logo, for use next to its name. The Google "G" is cut from its button artwork. */
export function ProviderLogo({ provider }: { provider: SignInProvider }) {
  return provider === "google" ? (
    <Image src="/brand/google-g.png" alt="" width={20} height={20} unoptimized />
  ) : (
    <MicrosoftLogo />
  );
}

type ButtonProps = { onClick: () => void; disabled?: boolean };

/**
 * Google's own button artwork. Do not restyle, crop, or recolor it:
 * https://developers.google.com/identity/branding-guidelines
 */
function GoogleSignInButton({ onClick, disabled }: ButtonProps) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={cn("rounded-full", focusRing)}
    >
      <Image
        src="/brand/sign-in-with-google.png"
        alt="Sign in with Google"
        width={180}
        height={40}
        unoptimized
        priority
      />
    </button>
  );
}

/**
 * Sized and colored to match Google's button above. Never change the Microsoft logo or wording:
 * https://learn.microsoft.com/en-us/entra/identity-platform/howto-add-branding-in-apps
 */
function MicrosoftSignInButton({ onClick, disabled }: ButtonProps) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={cn(
        "inline-flex h-10 w-[180px] items-center gap-2 whitespace-nowrap rounded-full border border-[#747775] bg-white pl-[11px] text-[13px] font-medium tracking-[-0.02em] text-[#1F1F1F]",
        focusRing,
      )}
    >
      <MicrosoftLogo />
      Sign in with Microsoft
    </button>
  );
}

function ProviderSignInButton({
  provider,
  ...props
}: ButtonProps & { provider: SignInProvider }) {
  return provider === "google" ? (
    <GoogleSignInButton {...props} />
  ) : (
    <MicrosoftSignInButton {...props} />
  );
}

/** Google and Microsoft buttons below the email form: side by side, or stacked on a phone. */
export function ProviderSignInSection({ getNextPath }: { getNextPath: () => string }) {
  const enabled = (Object.keys(signInProviders) as SignInProvider[]).filter(
    (provider) => signInProviders[provider].enabled,
  );
  if (enabled.length === 0) return null;
  return (
    <div className="mt-4 flex flex-wrap justify-center gap-3">
      {enabled.map((provider) => (
        <ProviderSignInButton
          key={provider}
          provider={provider}
          onClick={() => startSignIn(provider, getNextPath())}
        />
      ))}
    </div>
  );
}
