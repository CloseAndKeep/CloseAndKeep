"use client";

import { Suspense, useEffect, useRef, useState } from "react";
import { Camera, UserRound } from "lucide-react";
import { ProviderAccountRow } from "@/components/auth/provider-account-row";
import { SavedCard } from "@/components/payment/saved-card";
import { PageHeader } from "@/components/ui/page-header";
import { apiFetch, fetchErrorMessage } from "@/lib/api";
import { signInProviders } from "@/lib/provider-sign-in";

type MeResponse = {
  user_id: number;
  email: string;
  name: string | null;
  company: string | null;
  role: string;
  has_avatar: boolean;
  google_connected: boolean;
  microsoft_connected: boolean;
  auto_order_enabled?: boolean;
  crm_connected?: boolean;
};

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
  const fileRef = useRef<HTMLInputElement>(null);
  const [me, setMe] = useState<MeResponse | null>(null);
  const [avatarUrl, setAvatarUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [billingError, setBillingError] = useState<string | null>(null);
  const [billingSuccess, setBillingSuccess] = useState<string | null>(null);
  const [billingLoading, setBillingLoading] = useState(false);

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
              <div>
                <p className="text-xs font-semibold uppercase tracking-wide text-stone-500">
                  Connected accounts
                </p>
                <ul className="mt-1 divide-y divide-stone-200/80">
                  <Suspense fallback={null}>
                    {signInProviders.map((provider) => (
                      <ProviderAccountRow
                        key={provider}
                        provider={provider}
                        connected={me[`${provider}_connected`]}
                        onDisconnected={() => setMe({ ...me, [`${provider}_connected`]: false })}
                      />
                    ))}
                  </Suspense>
                </ul>
              </div>
            </div>
          </div>
        )}
      </div>

      {!loading && me ? <SavedCard /> : null}

      {!loading && me && me.crm_connected ? (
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
                    void patchBilling({ auto_order_enabled: event.target.checked });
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
                    shipping; otherwise the order is ready to pay.
                  </span>
                </span>
              </label>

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
    </>
  );
}
