import Image from "next/image";

/**
 * Google's own button artwork. Do not restyle, crop, or recolor it:
 * https://developers.google.com/identity/branding-guidelines
 */
export function GoogleSignInButton({
  onClick,
  disabled,
}: {
  onClick: () => void;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className="rounded-full transition-opacity disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-wood/40 focus-visible:ring-offset-2 focus-visible:ring-offset-cream"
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

/** Google button above the email form, with an "or" divider. */
export function GoogleSignInSection(props: { onClick: () => void; disabled?: boolean }) {
  return (
    <div className="mt-6">
      <div className="flex justify-center">
        <GoogleSignInButton {...props} />
      </div>
      <div className="mt-5 flex items-center gap-3">
        <div className="h-px flex-1 bg-stone-200" />
        <span className="text-xs uppercase tracking-wide text-stone-400">or</span>
        <div className="h-px flex-1 bg-stone-200" />
      </div>
    </div>
  );
}
