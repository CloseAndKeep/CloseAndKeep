"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import { labelForGiftId } from "@/lib/gift-catalog";
import {
  EMPTY_SHIPPING_ADDRESS,
  isCompleteShippingAddress,
  shippingAddressPayload,
  ShippingAddressFields,
  type ShippingAddressValue,
} from "@/components/orders/shipping-address-fields";

type GiftRequest = {
  recipient_name: string;
  gift_id: string;
  note: string;
  already_submitted: boolean;
};

/**
 * The recipient's side of an address request: the gift, the address form, decline, and the
 * thank-you / declined states. Shared by the address link (/ship/[token]) and /redeem.
 * `requestPath` is the public API path for this gift, e.g. `/public/redeem/CK-48291`.
 */
export function RecipientGift({
  requestPath,
  idPrefix,
  invalidMessage,
}: {
  requestPath: string;
  idPrefix: string;
  invalidMessage: string;
}) {
  const [request, setRequest] = useState<GiftRequest | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [declining, setDeclining] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [declined, setDeclined] = useState(false);

  const [recipientName, setRecipientName] = useState("");
  const [address, setAddress] = useState<ShippingAddressValue>(EMPTY_SHIPPING_ADDRESS);

  const loadRequest = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await apiFetch<GiftRequest>(requestPath, {
        credentials: "omit",
        errorMessage: invalidMessage,
      });
      setRequest(data);
      setRecipientName(data.recipient_name);
      setDone(data.already_submitted);
      void apiFetch(`${requestPath}/opened`, {
        method: "POST",
        credentials: "omit",
        errorMessage: "Unable to record this visit.",
      }).catch(() => {
        // Counting an open must never block the address form.
      });
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : invalidMessage);
    } finally {
      setLoading(false);
    }
  }, [requestPath, invalidMessage]);

  useEffect(() => {
    void loadRequest();
  }, [loadRequest]);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!isCompleteShippingAddress(address)) return;
    setSubmitting(true);
    setError(null);
    try {
      const data = await apiFetch<GiftRequest>(requestPath, {
        method: "POST",
        credentials: "omit",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ...shippingAddressPayload(address),
          recipient_name: recipientName.trim() || undefined,
        }),
        errorMessage: "Unable to save address.",
      });
      setRequest(data);
      setDone(true);
    } catch (submitError) {
      setError(submitError instanceof Error ? submitError.message : "Unable to save address.");
    } finally {
      setSubmitting(false);
    }
  }

  async function onDecline() {
    if (!window.confirm("Are you sure you want to decline this gift? It cannot be undone.")) return;
    setDeclining(true);
    setError(null);
    try {
      await apiFetch(`${requestPath}/decline`, {
        method: "POST",
        credentials: "omit",
        errorMessage: "Unable to decline this gift.",
      });
      setDeclined(true);
      setDone(true);
      setRequest(null);
    } catch (declineError) {
      setError(
        declineError instanceof Error ? declineError.message : "Unable to decline this gift.",
      );
    } finally {
      setDeclining(false);
    }
  }

  if (loading) return <p className="mt-8 text-sm text-stone-500">Loading…</p>;

  if (declined) {
    return (
      <div className="mt-8 rounded-2xl border border-stone-200 bg-stone-50 p-6">
        <p className="font-medium text-espresso">Gift declined</p>
      </div>
    );
  }

  if (!request) {
    return (
      <div className="mt-8 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
        {error}
      </div>
    );
  }

  if (done) {
    return (
      <div className="mt-8 rounded-2xl border border-emerald-200 bg-emerald-50/80 p-6">
        <p className="font-medium text-emerald-900">Thank you, address received.</p>
      </div>
    );
  }

  return (
    <form onSubmit={onSubmit} className="mt-8 space-y-4">
      {error ? (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}
        </div>
      ) : null}

      <div className="rounded-xl bg-cream/80 p-4 text-sm">
        <p className="text-xs font-semibold uppercase text-stone-500">Gift</p>
        <p className="mt-1 font-medium text-espresso">{labelForGiftId(request.gift_id)}</p>
        {request.note ? (
          <p className="mt-3 whitespace-pre-line text-stone-600">
            <span className="font-medium text-espresso">Note: </span>
            {request.note}
          </p>
        ) : null}
      </div>

      <div>
        <label className="block text-sm font-medium text-espresso" htmlFor={`${idPrefix}-name`}>
          Your name
        </label>
        <input
          id={`${idPrefix}-name`}
          className="mt-2 w-full rounded-xl border border-stone-200 bg-white px-4 py-3 text-sm"
          value={recipientName}
          onChange={(e) => setRecipientName(e.target.value)}
          required
        />
      </div>

      <ShippingAddressFields idPrefix={idPrefix} value={address} onChange={setAddress} />

      <div className="flex flex-wrap items-center gap-3">
        <Button
          type="submit"
          variant="primary"
          disabled={submitting || !isCompleteShippingAddress(address)}
        >
          {submitting ? "Saving…" : "Submit address"}
        </Button>
        <Button
          type="button"
          variant="secondary"
          disabled={declining}
          onClick={() => void onDecline()}
        >
          {declining ? "Declining…" : "Decline gift"}
        </Button>
      </div>
      <p className="text-xs text-stone-500">
        Questions? Contact{" "}
        <a className="text-wood-dark hover:underline" href="mailto:Agent@closeandkeep.com">
          Agent@closeandkeep.com
        </a>
        .
      </p>
    </form>
  );
}
