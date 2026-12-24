"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Camera, UserRound } from "lucide-react";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/ui/page-header";
import { apiFetch, fetchErrorMessage } from "@/lib/api";
import { fulfillReturningCheckout } from "@/lib/checkout-return";
import { useReloadOnPageRestore } from "@/lib/page-restore";

type MeResponse = {
  user_id: number;
  email: string;
  name: string | null;
  company: string | null;
  role: string;
  is_guest: boolean;
  has_avatar: boolean;
  auto_order_enabled?: boolean;
  auto_order_gift_id?: string | null;
  crm_connected?: boolean;
};

/** GET /auth/me/payment-method: the card on file, or null. */
type SavedCard = {
  brand: string | null;
  last4: string | null;
};

const CARD_BRAND_LABELS: Record<string, string> = {
  amex: "American Express",
  diners: "Diners Club",
  discover: "Discover",
  jcb: "JCB",
  mastercard: "Mastercard",
  unionpay: "UnionPay",
  visa: "Visa",
};

function savedCardLabel(card: SavedCard): string {
  const brand = card.brand ? (CARD_BRAND_LABELS[card.brand] ?? card.brand) : "Card";
  return card.last4 ? `${brand} ending in ${card.last4}` : brand;
}

function initialsFor(name: string | null, email: string): string {
  const trimmed = (name || "").trim();
  if (trimmed) {
    const parts = trimmed.split(/\s+/).filter(Boolean);
    if (parts.length >= 2) {
      return `${parts[0]![0]!}${parts[1]![0]!}`.toUpperCase();
    }
    return trimmed.slice(0, 2).toUpperCase();
  }
  return (email || "?").slice(0, 2).toUpperCase();
}

export default function ProfilePage() {
  const router = useRouter();
  const searchParams = useSearchParams();
  // Stripe Checkout returns here after saving a card (success) or backing out (cancel).
  const checkoutReturn = searchParams.get("payment");
  const checkoutSessionId = searchParams.get("session_id");
  const fileRef = useRef<HTMLInputElement>(null);
  const [me, setMe] = useState<MeResponse | null>(null);
  const [avatarUrl, setAvatarUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [passwordSuccess, setPasswordSuccess] = useState<string | null>(null);
  const [passwordLoading, setPasswordLoading] = useState(false);

  const [billingError, setBillingError] = useState<string | null>(null);
  const [billingSuccess, setBillingSuccess] = useState<string | null>(null);
  const [billingLoading, setBillingLoading] = useState(false);

  const [savedCard, setSavedCard] = useState<SavedCard | null>(null);
  const [cardLoading, setCardLoading] = useState(true);
  const [cardLoadError, setCardLoadError] = useState<string | null>(null);
  const [cardReloads, setCardReloads] = useState(0);
  const [cardSaved, setCardSaved] = useState(false);
  const [cardBusy, setCardBusy] = useState(false);
  const [cardError, setCardError] = useState<string | null>(null);
  useReloadOnPageRestore();

  useEffect(() => {
    return () => {
      if (avatarUrl) URL.revokeObjectURL(avatarUrl);
    };
  }, [avatarUrl]);

  useEffect(() => {
    let active = true;

    async function load() {
      setLoading(true);
      setError(null);
      try {
        const data = await apiFetch<MeResponse>("/auth/me", {
          errorMessage: "Unable to load your profile.",
        });
        if (!active) return;
        setMe(data);

        if (data.has_avatar) {
          const blob = await apiFetch<Blob>("/auth/me/avatar", {
            responseType: "blob",
            errorMessage: "Unable to load your profile photo.",
          });
          if (!active) return;
          setAvatarUrl(URL.createObjectURL(blob));
        } else {
          setAvatarUrl(null);
        }
      } catch (loadError) {
        if (!active) return;
        setError(
          loadError instanceof Error ? loadError.message : "Unable to load your profile.",
        );
      } finally {
        if (active) setLoading(false);
      }
    }

    void load();
    return () => {
      active = false;
    };
  }, []);

  // Handle the Checkout return first, then clean the URL; the card loads once it is clean.
  useEffect(() => {
    if (!checkoutReturn) return;
    let active = true;

    async function handleCheckoutReturn() {
      if (checkoutReturn === "success" && checkoutSessionId) {
        const charged = await fulfillReturningCheckout(checkoutSessionId);
        if (!active) return;
        setCardSaved(charged !== null);
      }
      router.replace("/profile");
    }

    void handleCheckoutReturn();
    return () => {
      active = false;
    };
  }, [checkoutReturn, checkoutSessionId, router]);

  useEffect(() => {
    if (checkoutReturn) return;
    let active = true;

    async function loadCard() {
      setCardLoading(true);
      setCardLoadError(null);
      try {
        const card = await apiFetch<SavedCard | null>("/auth/me/payment-method", {
          errorMessage: "Unable to load your card on file.",
        });
        if (!active) return;
        setSavedCard(card);
      } catch (loadError) {
        if (!active) return;
        setCardLoadError(fetchErrorMessage(loadError, "Unable to load your card on file."));
      }
      setCardLoading(false);
    }

    void loadCard();
    return () => {
      active = false;
    };
  }, [checkoutReturn, cardReloads]);

  async function refreshAvatar(hasAvatar: boolean) {
    if (!hasAvatar) {
      setAvatarUrl(null);
      return;
    }
    const blob = await apiFetch<Blob>("/auth/me/avatar", {
      responseType: "blob",
      errorMessage: "Unable to load your profile photo.",
    });
    setAvatarUrl(URL.createObjectURL(blob));
  }

  async function handleUpload(file: File | null) {
    if (!file) return;
    setUploading(true);
    setError(null);
    try {
      const body = new FormData();
      body.append("file", file);
      const updated = await apiFetch<MeResponse>("/auth/me/avatar", {
        method: "POST",
        body,
        errorMessage: "Unable to upload profile photo.",
      });
      setMe(updated);
      await refreshAvatar(updated.has_avatar);
      if (fileRef.current) fileRef.current.value = "";
    } catch (uploadError) {
      setError(
        uploadError instanceof Error
          ? uploadError.message
          : "Unable to upload profile photo.",
      );
    } finally {
      setUploading(false);
    }
  }

  async function handleRemove() {
    setUploading(true);
    setError(null);
    try {
      const updated = await apiFetch<MeResponse>("/auth/me/avatar", {
        method: "DELETE",
        errorMessage: "Unable to remove profile photo.",
      });
      setMe(updated);
      await refreshAvatar(false);
    } catch (removeError) {
      setError(
        removeError instanceof Error
          ? removeError.message
          : "Unable to remove profile photo.",
      );
    } finally {
      setUploading(false);
    }
  }

  async function addCard() {
    setCardBusy(true);
    setCardError(null);
    try {
      const data = await apiFetch<{ checkout_url: string }>("/auth/me/payment-method/setup", {
        method: "POST",
        errorMessage: "Unable to start checkout.",
      });
      window.location.href = data.checkout_url;
    } catch (setupError) {
      setCardError(fetchErrorMessage(setupError, "Unable to start checkout."));
      setCardBusy(false);
    }
  }

  async function removeCard() {
    if (!window.confirm("Remove your card on file? Your next order will ask for a card at checkout.")) {
      return;
    }
    setCardBusy(true);
    setCardError(null);
    try {
      const updated = await apiFetch<MeResponse>("/auth/me/payment-method", {
        method: "DELETE",
        errorMessage: "Unable to remove your card.",
      });
      setMe(updated);
      setSavedCard(null);
      setCardSaved(false);
    } catch (removeError) {
      setCardError(fetchErrorMessage(removeError, "Unable to remove your card."));
    } finally {
      setCardBusy(false);
    }
  }

  async function patchBilling(body: Record<string, unknown>) {
    setBillingLoading(true);
    setBillingError(null);
    setBillingSuccess(null);
    try {
      const updated = await apiFetch<MeResponse>("/auth/me/billing", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        errorMessage: "Unable to update billing preferences.",
      });
      setMe(updated);
      setBillingSuccess("Billing preferences saved.");
    } catch (err) {
      setBillingError(fetchErrorMessage(err, "Unable to update billing preferences."));
    } finally {
      setBillingLoading(false);
    }
  }

  async function onChangePassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setPasswordError(null);
    setPasswordSuccess(null);

    if (newPassword.length < 12) {
      setPasswordError("Password must be at least 12 characters.");
      return;
    }
    if (!/[A-Za-z]/.test(newPassword) || !/\d/.test(newPassword)) {
      setPasswordError("Password must include at least one letter and one number.");
      return;
    }
    if (newPassword !== confirmPassword) {
      setPasswordError("New passwords do not match.");
      return;
    }
    if (currentPassword === newPassword) {
      setPasswordError("New password must be different from the current password.");
      return;
    }

    setPasswordLoading(true);
    try {
      await apiFetch("/auth/me/password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword,
        }),
        errorMessage: "Unable to update password.",
      });
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      setPasswordSuccess("Password updated.");
    } catch (submitError) {
      setPasswordError(fetchErrorMessage(submitError, "Unable to update password."));
    } finally {
      setPasswordLoading(false);
    }
  }

  const displayName = me?.name?.trim() || "Your profile";
  const initials = me ? initialsFor(me.name, me.email) : "?";

  return (
    <>
      <PageHeader
        title="Profile"
        description="Your account details and profile photo."
      />

      {error ? (
        <p className="mb-6 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}
        </p>
      ) : null}

      <div className="rounded-2xl border border-stone-200/90 bg-white/90 p-8 shadow-sm">
        {loading || !me ? (
          <p className="text-sm text-stone-500">Loading profile…</p>
        ) : (
          <div className="flex flex-col gap-8 sm:flex-row sm:items-start">
            <div className="flex flex-col items-center gap-3 sm:items-start">
              <div className="relative h-28 w-28 overflow-hidden rounded-full border border-stone-200 bg-stone-100">
                {avatarUrl ? (
                  // Blob URLs are not supported by next/image.
                  // eslint-disable-next-line @next/next/no-img-element
                  <img
                    src={avatarUrl}
                    alt={`${displayName} profile photo`}
                    className="h-full w-full object-cover"
                  />
                ) : (
                  <div className="flex h-full w-full flex-col items-center justify-center gap-1 text-wood-dark">
                    <UserRound className="h-8 w-8 opacity-70" strokeWidth={1.5} />
                    <span className="text-sm font-semibold tracking-wide">{initials}</span>
                  </div>
                )}
              </div>
              <input
                ref={fileRef}
                type="file"
                accept="image/jpeg,image/png,image/webp"
                className="sr-only"
                onChange={(event) => {
                  const file = event.target.files?.[0] ?? null;
                  void handleUpload(file);
                }}
              />
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  disabled={uploading}
                  onClick={() => fileRef.current?.click()}
                  className="inline-flex items-center gap-1.5 rounded-full bg-wood px-4 py-2 text-sm font-medium text-white hover:bg-wood-dark disabled:opacity-60"
                >
                  <Camera className="h-4 w-4" strokeWidth={1.75} />
                  {uploading ? "Saving…" : avatarUrl ? "Change photo" : "Upload photo"}
                </button>
                {me.has_avatar ? (
                  <button
                    type="button"
                    disabled={uploading}
                    onClick={() => void handleRemove()}
                    className="rounded-full border border-stone-300 px-4 py-2 text-sm font-medium text-stone-700 hover:bg-stone-100 disabled:opacity-60"
                  >
                    Remove
                  </button>
                ) : null}
              </div>
              <p className="max-w-[16rem] text-center text-xs text-stone-500 sm:text-left">
                JPEG, PNG, or WebP up to 2&nbsp;MB.
              </p>
            </div>

            <div className="min-w-0 flex-1 space-y-5">
              <div>
                <p className="text-xs font-semibold uppercase tracking-wide text-stone-500">
                  Name
                </p>
                <p className="mt-1 font-display text-2xl text-espresso">
                  {me.name?.trim() || ""}
                </p>
              </div>
              <div>
                <p className="text-xs font-semibold uppercase tracking-wide text-stone-500">
                  Email
                </p>
                <p className="mt-1 break-all text-base text-espresso">{me.email}</p>
              </div>
              {me.company?.trim() ? (
                <div>
                  <p className="text-xs font-semibold uppercase tracking-wide text-stone-500">
                    Company
                  </p>
                  <p className="mt-1 text-base text-espresso">{me.company.trim()}</p>
                </div>
              ) : null}
            </div>
          </div>
        )}
      </div>

      {!loading && me && !me.is_guest ? (
        <div className="mt-6 rounded-2xl border border-stone-200/90 bg-white/90 p-8 shadow-sm">
          <h2 className="font-display text-xl text-espresso">Card on file</h2>
          <p className="mt-1 text-sm text-stone-600">
            Each gift order is charged to this card. Stripe stores it; we never see the full
            number.{" "}
            <Link href="/terms#saved-card" className="text-wood-dark hover:underline">
              How we use your card
            </Link>
          </p>

          <div className="mt-6 space-y-4">
            {cardSaved ? (
              <p className="rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">
                Card saved.
              </p>
            ) : null}
            {cardError ? (
              <p className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
                {cardError}
              </p>
            ) : null}

            {cardLoading ? (
              <p className="text-sm text-stone-500">Loading card…</p>
            ) : cardLoadError ? (
              <>
                <p className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
                  {cardLoadError}
                </p>
                <Button variant="secondary" onClick={() => setCardReloads((count) => count + 1)}>
                  Retry
                </Button>
              </>
            ) : savedCard ? (
              <>
                <p className="text-base text-espresso">{savedCardLabel(savedCard)}</p>
                <div className="flex flex-wrap gap-2">
                  <Button variant="secondary" disabled={cardBusy} onClick={() => void addCard()}>
                    Replace card
                  </Button>
                  <Button variant="ghost" disabled={cardBusy} onClick={() => void removeCard()}>
                    Remove card
                  </Button>
                </div>
              </>
            ) : (
              <>
                <p className="text-sm text-stone-600">
                  No card on file. You&apos;ll add one at checkout on your next order.
                </p>
                <Button disabled={cardBusy} onClick={() => void addCard()}>
                  Add card
                </Button>
              </>
            )}
          </div>
        </div>
      ) : null}

      {!loading && me && !me.is_guest && me.crm_connected ? (
        <div className="mt-6 rounded-2xl border border-stone-200/90 bg-white/90 p-8 shadow-sm">
          <h2 className="font-display text-xl text-espresso">Auto-order</h2>
          <p className="mt-1 text-sm text-stone-600">
            Available because Salesforce or HubSpot is connected.
          </p>

          <div className="mt-6 space-y-6">
            <div>
              <label className="flex items-start gap-3">
                <input
                  type="checkbox"
                  className="mt-1 h-4 w-4 rounded border-stone-300 text-wood focus:ring-wood"
                  checked={Boolean(me.auto_order_enabled)}
                  disabled={billingLoading}
                  onChange={(event) => {
                    if (event.target.checked) {
                      const giftId =
                        me.auto_order_gift_id === "cookies-12"
                          ? "cookies-12"
                          : "cookies-4";
                      void patchBilling({
                        auto_order_gift_id: giftId,
                        auto_order_enabled: true,
                      });
                    } else {
                      void patchBilling({ auto_order_enabled: false });
                    }
                  }}
                />
                <span>
                  <span className="block text-sm font-medium text-espresso">
                    Auto-order on CRM stage
                  </span>
                  <span className="mt-1 block text-sm text-stone-600">
                    When a deal hits your trigger stage, create a cookie order
                    using Cookie Note and street / city / state / ZIP from the CRM.
                    If those address fields are blank, we email the recipient for
                    shipping; otherwise we charge your card on file, or email you a
                    checkout link if there is none.
                  </span>
                </span>
              </label>

              <fieldset className="mt-3 ml-7 space-y-2" disabled={billingLoading}>
                <legend className="sr-only">Auto-order pack size</legend>
                {(
                  [
                    ["cookies-4", "4 cookies"],
                    ["cookies-12", "12 cookies"],
                  ] as const
                ).map(([id, label]) => (
                  <label key={id} className="flex items-center gap-2 text-sm text-stone-700">
                    <input
                      type="radio"
                      name="auto_order_gift_id"
                      checked={(me.auto_order_gift_id || "cookies-4") === id}
                      onChange={() => {
                        void patchBilling({
                          auto_order_gift_id: id,
                          ...(me.auto_order_enabled
                            ? {}
                            : { auto_order_enabled: false }),
                        });
                      }}
                    />
                    {label}
                  </label>
                ))}
              </fieldset>
            </div>

            {billingError ? (
              <p className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
                {billingError}
              </p>
            ) : null}
            {billingSuccess ? (
              <p className="rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">
                {billingSuccess}
              </p>
            ) : null}
          </div>
        </div>
      ) : null}

      {!loading && me && !me.is_guest ? (
        <div className="mt-6 rounded-2xl border border-stone-200/90 bg-white/90 p-8 shadow-sm">
          <h2 className="font-display text-xl text-espresso">Change password</h2>
          <p className="mt-1 text-sm text-stone-600">
            Use at least 12 characters with one letter and one number.
          </p>

          <form className="mt-6 max-w-md space-y-4" onSubmit={onChangePassword}>
            <div>
              <label
                className="mb-1 block text-sm font-medium text-stone-700"
                htmlFor="currentPassword"
              >
                Current password
              </label>
              <input
                id="currentPassword"
                type="password"
                autoComplete="current-password"
                className="w-full rounded-xl border border-stone-300 bg-white px-3 py-2 text-sm text-espresso outline-none focus:border-wood"
                value={currentPassword}
                onChange={(event) => setCurrentPassword(event.target.value)}
                required
              />
            </div>

            <div>
              <label
                className="mb-1 block text-sm font-medium text-stone-700"
                htmlFor="newPassword"
              >
                New password
              </label>
              <input
                id="newPassword"
                type="password"
                autoComplete="new-password"
                className="w-full rounded-xl border border-stone-300 bg-white px-3 py-2 text-sm text-espresso outline-none focus:border-wood"
                value={newPassword}
                onChange={(event) => setNewPassword(event.target.value)}
                required
                minLength={12}
              />
            </div>

            <div>
              <label
                className="mb-1 block text-sm font-medium text-stone-700"
                htmlFor="confirmNewPassword"
              >
                Confirm new password
              </label>
              <input
                id="confirmNewPassword"
                type="password"
                autoComplete="new-password"
                className="w-full rounded-xl border border-stone-300 bg-white px-3 py-2 text-sm text-espresso outline-none focus:border-wood"
                value={confirmPassword}
                onChange={(event) => setConfirmPassword(event.target.value)}
                required
                minLength={12}
              />
            </div>

            {passwordError ? (
              <p className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
                {passwordError}
              </p>
            ) : null}

            {passwordSuccess ? (
              <p className="rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">
                {passwordSuccess}
              </p>
            ) : null}

            <button
              type="submit"
              className="rounded-xl bg-wood px-4 py-2 text-sm font-semibold text-white transition hover:bg-wood-dark disabled:opacity-70"
              disabled={passwordLoading}
            >
              {passwordLoading ? "Updating…" : "Update password"}
            </button>
          </form>
        </div>
      ) : null}
    </>
  );
}
