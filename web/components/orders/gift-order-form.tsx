"use client";

import { FormEvent, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Button } from "@/components/ui/button";
import { cookiePacks, labelForGiftId } from "@/lib/gift-catalog";
import { GIFT_NOTE_MAX_LENGTH } from "@/lib/gift-notes";
import { formatGiftPrice, useGiftPrices } from "@/lib/gifts";
import { apiFetch } from "@/lib/api";
import { NoteTemplates } from "@/components/orders/note-templates";
import {
  formatShippingAddress,
  shippingAddressPayload,
  ShippingAddressFields,
  type ShippingAddressValue,
} from "@/components/orders/shipping-address-fields";
import { parseOrderPrefill, type AddressMode } from "@/lib/order-prefill";

type Prospect = {
  id: number;
  name: string;
  email: string;
};

function normalizeEmail(value: string): string {
  return value.trim().toLowerCase();
}

/** Exact email match among the seller's prospects (`?q=` also matches names and partial emails). */
async function findProspectByEmail(email: string): Promise<Prospect | null> {
  const key = normalizeEmail(email);
  if (!key) return null;
  const results = await apiFetch<Prospect[]>(`/prospects?q=${encodeURIComponent(key)}`, {
    errorMessage: "Unable to look up prospect.",
  });
  return results.find((p) => normalizeEmail(p.email) === key) ?? null;
}

export function GiftOrderForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const linkPrefill = useMemo(() => parseOrderPrefill(searchParams), [searchParams]);
  const prefillProspectId = searchParams.get("prospect_id");
  const [recipientEmail, setRecipientEmail] = useState(linkPrefill.email);
  const [recipientName, setRecipientName] = useState(linkPrefill.name);
  const [matchedProspect, setMatchedProspect] = useState<Prospect | null>(null);
  const [giftId, setGiftId] = useState(linkPrefill.giftId);
  const [addressMode, setAddressMode] = useState<AddressMode>(
    linkPrefill.name || linkPrefill.email ? linkPrefill.addressMode : "known",
  );
  const [address, setAddress] = useState<ShippingAddressValue>(linkPrefill.address);
  const [note, setNote] = useState(linkPrefill.note);
  const [isGuest, setIsGuest] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const { byId: priceById } = useGiftPrices();

  // Keep link / typed values; only fill blanks from the prospect record.
  function applyProspect(prospect: Prospect) {
    setMatchedProspect(prospect);
    setRecipientEmail((prev) => prev.trim() || prospect.email);
    setRecipientName((prev) => prev.trim() || prospect.name);
  }

  useEffect(() => {
    let active = true;
    async function load() {
      const [me, prospect] = await Promise.all([
        apiFetch<{ role?: string; is_guest?: boolean }>("/auth/me", {
          errorMessage: "Unable to load session.",
        }).catch(() => null),
        (prefillProspectId
          ? apiFetch<Prospect>(`/prospects/${encodeURIComponent(prefillProspectId)}`, {
              errorMessage: "Unable to load prospect.",
            })
          : findProspectByEmail(linkPrefill.email)
        ).catch(() => null),
      ]);
      if (!active) return;
      setIsGuest(me ? me.role === "guest" || me.is_guest === true : false);
      if (prospect) applyProspect(prospect);
    }
    void load();
    return () => {
      active = false;
    };
  }, [prefillProspectId, linkPrefill]);

  async function lookUpRecipient() {
    try {
      const prospect = await findProspectByEmail(recipientEmail);
      if (prospect) {
        applyProspect(prospect);
      } else {
        setMatchedProspect(null);
      }
    } catch {
      // Lookup only fills the name; submit looks up again before creating a prospect.
      setMatchedProspect(null);
    }
  }

  // A lookup for an older email must not stick once the email changes.
  const knownProspect =
    matchedProspect && normalizeEmail(matchedProspect.email) === normalizeEmail(recipientEmail)
      ? matchedProspect
      : null;
  const selectedPriceLabel = formatGiftPrice(priceById.get(giftId));
  const requestAddress = !isGuest && addressMode === "request";

  async function submitOrder(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const prospect =
        knownProspect ??
        (await findProspectByEmail(recipientEmail)) ??
        (await apiFetch<Prospect>("/prospects", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: recipientName.trim(),
            email: recipientEmail.trim(),
            deal_status: "open",
          }),
          errorMessage: "Unable to create prospect.",
        }));
      setMatchedProspect(prospect);

      const body = {
        prospect_id: prospect.id,
        gift_id: giftId,
        recipient_name: recipientName.trim(),
        note: note.trim(),
        ...(requestAddress
          ? { request_recipient_address: true, recipient_email: recipientEmail.trim() }
          : shippingAddressPayload(address)),
      };
      const data = await apiFetch<{ id: number; checkout_url?: string | null }>("/gift-orders", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        errorMessage: "Unable to submit order.",
      });
      if (data.checkout_url) {
        window.location.href = data.checkout_url;
        return;
      }
      router.push("/orders");
      router.refresh();
    } catch (submitError) {
      const message =
        submitError instanceof Error ? submitError.message : "Unable to submit order.";
      setError(message);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <form
      onSubmit={(event) => void submitOrder(event)}
      className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_20rem] lg:items-start"
    >
      <div className="space-y-6 rounded-2xl border border-stone-200/90 bg-white/90 p-6 shadow-sm sm:p-8">
        {error ? (
          <div className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
            {error}
          </div>
        ) : null}
        {linkPrefill.email ? (
          <p className="rounded-xl bg-wood/10 px-3 py-2 text-sm text-wood-dark">
            Prefilled from your link — check the details, then pay on Stripe.
          </p>
        ) : null}

        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label className="block text-sm font-medium text-espresso" htmlFor="order-recipient-email">
              Recipient email
            </label>
            <input
              id="order-recipient-email"
              type="email"
              className="mt-2 field-input"
              value={recipientEmail}
              onChange={(e) => setRecipientEmail(e.target.value)}
              onBlur={() => void lookUpRecipient()}
              placeholder="alex@company.com"
              autoComplete="email"
              required
            />
            <p className="mt-1 text-xs text-stone-500">
              {knownProspect
                ? "Already in your prospects."
                : "If they're already a prospect, we fill in their name."}
            </p>
          </div>
          <div>
            <label className="block text-sm font-medium text-espresso" htmlFor="order-recipient-name">
              Recipient name
            </label>
            <input
              id="order-recipient-name"
              className="mt-2 field-input"
              value={recipientName}
              onChange={(e) => setRecipientName(e.target.value)}
              placeholder="Alex Rivera"
              autoComplete="name"
              required
            />
          </div>
        </div>

        <div>
          <span className="block text-sm font-medium text-espresso" id="cookie-amount-label">
            Number of cookies
          </span>
          <div
            className="mt-2 flex flex-wrap gap-2"
            role="radiogroup"
            aria-labelledby="cookie-amount-label"
          >
            {cookiePacks.map((pack) => {
              const selected = giftId === pack.id;
              const packPrice = formatGiftPrice(priceById.get(pack.id));
              return (
                <button
                  key={pack.id}
                  type="button"
                  role="radio"
                  aria-checked={selected}
                  onClick={() => setGiftId(pack.id)}
                  className={`min-w-[5.5rem] flex-1 rounded-xl border px-3 py-3 text-left text-sm transition sm:min-w-0 sm:flex-none ${
                    selected
                      ? "border-wood bg-wood/10 font-medium text-wood-dark ring-2 ring-wood/30"
                      : "border-stone-200 bg-white text-espresso hover:border-stone-300"
                  }`}
                >
                  <span className="block">{pack.cookieCount === 1 ? "1 cookie" : `${pack.cookieCount} cookies`}</span>
                  <span className="mt-0.5 block text-xs font-normal text-stone-600">
                    {packPrice ?? "Price at checkout"}
                  </span>
                </button>
              );
            })}
          </div>
        </div>

        {!isGuest ? (
          <fieldset>
            <legend className="block text-sm font-medium text-espresso">Shipping address</legend>
            <div className="mt-2 grid gap-2 sm:grid-cols-2">
              <label className="flex cursor-pointer items-start gap-3 rounded-xl border border-stone-200 px-4 py-3 text-sm has-[:checked]:border-wood has-[:checked]:bg-wood/5">
                <input
                  type="radio"
                  name="address-mode"
                  className="mt-1"
                  checked={addressMode === "known"}
                  onChange={() => setAddressMode("known")}
                />
                <span>
                  <span className="font-medium text-espresso">I know the address</span>
                  <span className="mt-0.5 block text-xs text-stone-500">
                    Enter it now and pay at checkout.
                  </span>
                </span>
              </label>
              <label className="flex cursor-pointer items-start gap-3 rounded-xl border border-stone-200 px-4 py-3 text-sm has-[:checked]:border-wood has-[:checked]:bg-wood/5">
                <input
                  type="radio"
                  name="address-mode"
                  className="mt-1"
                  checked={addressMode === "request"}
                  onChange={() => setAddressMode("request")}
                />
                <span>
                  <span className="font-medium text-espresso">Ask recipient for address</span>
                  <span className="mt-0.5 block text-xs text-stone-500">
                    We email them a link. You&apos;re charged only after they submit it.
                  </span>
                </span>
              </label>
            </div>
          </fieldset>
        ) : null}

        {requestAddress ? null : (
          <ShippingAddressFields idPrefix="order-shipping" value={address} onChange={setAddress} />
        )}

        <div>
          <label className="block text-sm font-medium text-espresso" htmlFor="order-note">
            Note on the gift (card or enclosure)
          </label>
          <textarea
            id="order-note"
            className="mt-2 field-input min-h-[88px]"
            value={note}
            onChange={(e) => setNote(e.target.value.slice(0, GIFT_NOTE_MAX_LENGTH))}
            maxLength={GIFT_NOTE_MAX_LENGTH}
            placeholder="Short personal message required before fulfillment."
            required
          />
          <p className="mt-1 text-xs text-stone-500">
            {note.length}/{GIFT_NOTE_MAX_LENGTH} characters (Crumbl gift-note limit)
          </p>
          <NoteTemplates note={note} onApply={setNote} />
        </div>
      </div>

      <aside className="space-y-4 rounded-2xl border border-stone-200/90 bg-white/90 p-6 text-sm shadow-sm lg:sticky lg:top-6">
        <div>
          <p className="text-xs font-semibold uppercase text-stone-500">Cookies</p>
          <p className="mt-1 font-medium text-espresso">{labelForGiftId(giftId)}</p>
        </div>
        <div>
          <p className="text-xs font-semibold uppercase text-stone-500">Ship to</p>
          <p className="mt-1 font-medium text-espresso">{recipientName.trim() || "—"}</p>
          {requestAddress ? (
            <p className="text-stone-600">
              We&apos;ll email {recipientEmail.trim() || "them"} for their address.
            </p>
          ) : (
            <p className="whitespace-pre-line text-stone-600">{formatShippingAddress(address)}</p>
          )}
        </div>
        <div className="border-t border-stone-100 pt-4">
          <p className="flex items-baseline justify-between font-medium text-espresso">
            <span>Total</span>
            <span>{selectedPriceLabel ?? "Shown at checkout"}</span>
          </p>
          <p className="mt-2 text-xs text-stone-500">
            {requestAddress
              ? "You authorize payment at checkout. We charge only after the recipient submits their address."
              : "You pay once at Stripe checkout. Fulfillment starts after payment."}{" "}
            Have a code? Enter it on the Stripe checkout page.
          </p>
        </div>
        <Button type="submit" className="w-full" disabled={submitting}>
          {submitting
            ? "Redirecting to payment..."
            : requestAddress
              ? "Authorize & request address"
              : "Pay & submit order"}
        </Button>
        <Link href="/orders" className="block text-center text-sm text-stone-600 hover:text-espresso">
          Cancel
        </Link>
      </aside>
    </form>
  );
}
