import Image from "next/image";
import { signInProviders, startSignIn, type SignInProvider } from "@/lib/provider-sign-in";
import { cn } from "@/lib/utils";

const focusRing =
  "transition-opacity disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-wood/40 focus-visible:ring-offset-2 focus-visible:ring-offset-cream";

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
 * Microsoft's light button. Keep the logo and wording as they are:
 * https://learn.microsoft.com/en-us/entra/identity-platform/howto-add-branding-in-apps
 */
function MicrosoftSignInButton({ onClick, disabled }: ButtonProps) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={cn(
        "inline-flex h-[41px] items-center gap-3 border border-[#8C8C8C] bg-white px-3 text-[15px] font-semibold text-[#5E5E5E]",
        focusRing,
      )}
      style={{ fontFamily: '"Segoe UI", system-ui, sans-serif' }}
    >
      <svg aria-hidden="true" width="21" height="21" viewBox="0 0 21 21">
        <rect x="1" y="1" width="9" height="9" fill="#F25022" />
        <rect x="11" y="1" width="9" height="9" fill="#7FBA00" />
        <rect x="1" y="11" width="9" height="9" fill="#00A4EF" />
        <rect x="11" y="11" width="9" height="9" fill="#FFB900" />
      </svg>
      Sign in with Microsoft
    </button>
  );
}

export function ProviderSignInButton({
  provider,
  ...props
}: ButtonProps & { provider: SignInProvider }) {
  return provider === "google" ? (
    <GoogleSignInButton {...props} />
  ) : (
    <MicrosoftSignInButton {...props} />
  );
}

/** Google and Microsoft buttons above the email form, with an "or" divider. */
export function ProviderSignInSection({ getNextPath }: { getNextPath: () => string }) {
  const enabled = (Object.keys(signInProviders) as SignInProvider[]).filter(
    (provider) => signInProviders[provider].enabled,
  );
  if (enabled.length === 0) return null;
  return (
    <div className="mt-6">
      <div className="flex flex-col items-center gap-3">
        {enabled.map((provider) => (
          <ProviderSignInButton
            key={provider}
            provider={provider}
            onClick={() => startSignIn(provider, getNextPath())}
          />
        ))}
      </div>
      <div className="mt-5 flex items-center gap-3">
        <div className="h-px flex-1 bg-stone-200" />
        <span className="text-xs uppercase tracking-wide text-stone-400">or</span>
        <div className="h-px flex-1 bg-stone-200" />
      </div>
    </div>
  );
}
