"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Button } from "@/components/ui/button";
import { cookiePacks, labelForGiftId } from "@/lib/gift-catalog";
import { GIFT_NOTE_MAX_LENGTH } from "@/lib/gift-notes";
import { formatGiftPrice, useGiftPrices } from "@/lib/gifts";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { ApiError, apiFetch } from "@/lib/api";
import { useReloadOnPageRestore } from "@/lib/page-restore";
import { type PaymentState } from "@/components/orders/checkout-notices";
import { NoteTemplates } from "@/components/orders/note-templates";
import {
  formatShippingAddress,
  isCompleteShippingAddress,
  shippingAddressPayload,
  ShippingAddressFields,
  type ShippingAddressValue,
} from "@/components/orders/shipping-address-fields";
import { parseOrderPrefill, type AddressMode } from "@/lib/order-prefill";

const steps = ["Prospect & cookies", "Shipping & note", "Review"];

// Shown briefly before Checkout opens when the card on file was declined at placement.
const DECLINED_OPENING_CHECKOUT_MESSAGE =
  "Your card on file was declined. Opening checkout to pay with another card.";
const DECLINED_NOTICE_MS = 1500;

type Prospect = {
  id: number;
  name: string;
  email: string;
  deal_status: "open" | "won" | "lost";
};

export function GiftOrderWizard() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const linkPrefill = useMemo(() => parseOrderPrefill(searchParams), [searchParams]);
  const prefillProspectId = searchParams.get("prospect_id");
  const fromParam = searchParams.get("from");
  const fromCrmReminder =
    fromParam === "sf_reminder" || fromParam === "hs_reminder" || fromParam === "crm_reminder";
  const reminderCrmLabel =
    fromParam === "hs_reminder" ? "HubSpot" : fromParam === "sf_reminder" ? "Salesforce" : "CRM";
  const [step, setStep] = useState(0);
  const [prospects, setProspects] = useState<Prospect[]>([]);
  const [prospectId, setProspectId] = useState("");
  const [giftId, setGiftId] = useState(linkPrefill.giftId);
  const [recipientName, setRecipientName] = useState(linkPrefill.name);
  const [recipientEmail, setRecipientEmail] = useState(linkPrefill.email);
  const [addressMode, setAddressMode] = useState<AddressMode>(
    linkPrefill.name || linkPrefill.email ? linkPrefill.addressMode : "known",
  );
  const [address, setAddress] = useState<ShippingAddressValue>(linkPrefill.address);
  const [note, setNote] = useState(linkPrefill.note);
  const [isGuest, setIsGuest] = useState(false);
  const [hasSavedCard, setHasSavedCard] = useState(false);
  const [loadingProspects, setLoadingProspects] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [creatingProspect, setCreatingProspect] = useState(false);
  const [newProspectName, setNewProspectName] = useState(linkPrefill.name);
  const [newProspectEmail, setNewProspectEmail] = useState(linkPrefill.email);
  const [error, setError] = useState<string | null>(null);
  // The decline notice's redirect to Checkout, if one is pending.
  const [declinedCheckoutUrl, setDeclinedCheckoutUrl] = useState<string | null>(null);
  useReloadOnPageRestore();

  useEffect(() => {
    if (!declinedCheckoutUrl) return;
    const timer = window.setTimeout(() => {
      window.location.href = declinedCheckoutUrl;
    }, DECLINED_NOTICE_MS);
    return () => window.clearTimeout(timer);
  }, [declinedCheckoutUrl]);
  const { byId: priceById } = useGiftPrices();

  useEffect(() => {
    async function loadProspects() {
      setLoadingProspects(true);
      setError(null);
      try {
        const [data, me] = await Promise.all([
          apiFetch<Prospect[]>("/prospects", { errorMessage: "Unable to load prospects." }),
          apiFetch<{ role?: string; is_guest?: boolean; has_saved_card: boolean }>("/auth/me", {
            errorMessage: "Unable to load session.",
          }).catch(() => null),
        ]);
        setProspects(data);

        const guest = me ? me.role === "guest" || me.is_guest === true : false;
        if (me) {
          setIsGuest(guest);
          setHasSavedCard(me.has_saved_card);
          if (guest) {
            setAddressMode("known");
          }
        }

        const fromProspectId =
          prefillProspectId && data.some((p) => String(p.id) === prefillProspectId)
            ? prefillProspectId
            : null;
        const emailKey = linkPrefill.email.trim().toLowerCase();
        const fromEmail =
          emailKey && data.find((p) => p.email.trim().toLowerCase() === emailKey);

        if (fromProspectId) {
          setProspectId(fromProspectId);
          if (linkPrefill.readyForReview && !guest) {
            setStep(2);
          } else {
            setStep(1);
          }
        } else if (fromEmail) {
          setProspectId(String(fromEmail.id));
          if (linkPrefill.readyForReview && !(guest && linkPrefill.addressMode === "request")) {
            setStep(guest ? (isCompleteShippingAddress(linkPrefill.address) ? 2 : 1) : 2);
          } else if (linkPrefill.name || linkPrefill.note) {
            setStep(1);
          }
        } else if (linkPrefill.readyForReview && linkPrefill.email && !guest) {
          // No matching prospect yet — Review still works; we create on submit.
          setProspectId("");
          setStep(2);
        } else if (linkPrefill.name || linkPrefill.email) {
          setProspectId("");
          setNewProspectName(linkPrefill.name);
          setNewProspectEmail(linkPrefill.email);
          setStep(0);
        } else if (data.length > 0) {
          setProspectId(String(data[0].id));
        }
      } catch (loadError) {
        const message =
          loadError instanceof Error ? loadError.message : "Unable to load prospects.";
        setError(message);
      } finally {
        setLoadingProspects(false);
      }
    }
    void loadProspects();
  }, [prefillProspectId, linkPrefill]);

  const selectedProspect = useMemo(
    () => prospects.find((p) => String(p.id) === prospectId),
    [prospectId, prospects],
  );

  useEffect(() => {
    if (!selectedProspect) return;
    // Keep AI Helper / query prefills; only fill blanks from the prospect record.
    setRecipientName((prev) => prev.trim() || selectedProspect.name);
    setRecipientEmail((prev) => prev.trim() || selectedProspect.email);
  }, [selectedProspect]);

  const selectedPack = useMemo(() => cookiePacks.find((p) => p.id === giftId), [giftId]);
  const selectedPriceLabel = formatGiftPrice(priceById.get(giftId));
  const requestAddress = !isGuest && addressMode === "request";
  const canSubmitWithoutProspect = Boolean(
    !prospectId && recipientName.trim() && recipientEmail.trim(),
  );

  const canNext =
    step === 0
      ? Boolean((prospectId || canSubmitWithoutProspect) && giftId)
      : step === 1
        ? Boolean(
            recipientName.trim() &&
              note.trim() &&
              (requestAddress ? true : isCompleteShippingAddress(address)),
          )
        : Boolean(
            giftId &&
              recipientName.trim() &&
              note.trim() &&
              (prospectId || canSubmitWithoutProspect) &&
              (requestAddress ? true : isCompleteShippingAddress(address)),
          );

  function next() {
    if (step < steps.length - 1 && canNext) setStep((s) => s + 1);
  }

  function back() {
    if (step > 0) setStep((s) => s - 1);
  }

  async function createProspectInline() {
    if (!newProspectName.trim() || !newProspectEmail.trim()) {
      setError("Name and email are required to add a prospect.");
      return;
    }
    setCreatingProspect(true);
    setError(null);
    try {
      const created = await apiFetch<Prospect>("/prospects", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: newProspectName.trim(),
          email: newProspectEmail.trim(),
          deal_status: "open",
        }),
        errorMessage: "Unable to create prospect.",
      });
      setProspects((prev) => [...prev, created]);
      setProspectId(String(created.id));
      setNewProspectName("");
      setNewProspectEmail("");
    } catch (createError) {
      const message =
        createError instanceof Error ? createError.message : "Unable to create prospect.";
      setError(message);
    } finally {
      setCreatingProspect(false);
    }
  }

  async function submitOrder() {
    if (!selectedPack) {
      return;
    }
    if (!selectedProspect && !(recipientName.trim() && recipientEmail.trim())) {
      setError("Add a prospect or include recipient name and email.");
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      let prospect = selectedProspect;
      if (!prospect) {
        prospect = await apiFetch<Prospect>("/prospects", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: recipientName.trim(),
            email: recipientEmail.trim(),
            deal_status: "open",
          }),
          errorMessage: "Unable to create prospect.",
        });
        setProspects((prev) => [...prev, prospect!]);
        setProspectId(String(prospect.id));
      }

      const body: Record<string, unknown> = {
        prospect_id: prospect.id,
        gift_id: selectedPack.id,
        recipient_name: recipientName.trim(),
        note: note.trim(),
      };
      if (requestAddress) {
        body.request_recipient_address = true;
        const emailForRequest = recipientEmail.trim() || prospect.email;
        if (emailForRequest) {
          body.recipient_email = emailForRequest;
        }
      } else {
        Object.assign(body, shippingAddressPayload(address));
      }

      const data = await apiFetch<{
        id: number;
        payment_state: PaymentState;
        checkout_url: string | null;
      }>("/gift-orders", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify(body),
        errorMessage: "Unable to submit order.",
      });
      // Every branch below leaves the form with the order placed, so the button stays disabled.
      if (data.checkout_url) {
        if (data.payment_state === "declined") {
          setError(DECLINED_OPENING_CHECKOUT_MESSAGE);
          setDeclinedCheckoutUrl(data.checkout_url);
        } else {
          window.location.href = data.checkout_url;
        }
        return;
      }
      // No Checkout needed; the order's page shows its payment_state.
      router.push(
        data.payment_state === "paid" ? `/orders/${data.id}?payment=charged` : `/orders/${data.id}`,
      );
    } catch (submitError) {
      const keptOrderId =
        submitError instanceof ApiError ? submitError.detailField("order_id") : undefined;
      if (typeof keptOrderId === "number") {
        // The order exists (its charge is being confirmed); its page explains the state.
        router.push(`/orders/${keptOrderId}`);
        return;
      }
      // Nothing was placed, so the seller can fix the form and submit again.
      setError(submitError instanceof Error ? submitError.message : "Unable to submit order.");
      setSubmitting(false);
    }
  }

  return (
    <div className="rounded-2xl border border-stone-200/90 bg-white/90 shadow-sm">
      <div className="border-b border-stone-100 px-6 py-4">
        <ol className="flex flex-wrap gap-2 text-xs font-medium sm:gap-4">
          {steps.map((label, i) => (
            <li
              key={label}
              className={
                i === step
                  ? "rounded-full bg-wood/20 px-3 py-1 text-wood-dark"
                  : i < step
                    ? "rounded-full px-3 py-1 text-stone-500"
                    : "rounded-full px-3 py-1 text-stone-400"
              }
            >
              {i + 1}. {label}
            </li>
          ))}
        </ol>
      </div>

      <div className="p-6 sm:p-8">
        {error ? (
          <div className="mb-4 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
            {error}
          </div>
        ) : null}

        {step === 0 && (
          <div className="space-y-6 max-w-lg">
            <div>
              <label className="block text-sm font-medium text-espresso">Prospect</label>
              <select
                className="mt-2 field-input"
                value={prospectId}
                onChange={(e) => setProspectId(e.target.value)}
                disabled={loadingProspects || prospects.length === 0}
              >
                {prospects.length === 0 ? (
                  <option value="">
                    {loadingProspects ? "Loading prospects..." : "No prospects available"}
                  </option>
                ) : null}
                {prospects.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name} {p.email}
                  </option>
                ))}
              </select>
              <p className="mt-2 text-xs text-stone-500">
                {prefillProspectId && prospectId === prefillProspectId
                  ? "Selected from the prospect record. Recipient name and email are filled on the next step."
                  : "Order will be tied to this prospect. Follow-ups and outcomes stay on the prospect record."}
              </p>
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
              {requestAddress ? null : (
                <p className="mt-2 text-xs text-stone-500">
                  {hasSavedCard
                    ? "We charge your card on file when you submit."
                    : "You pay at Stripe checkout when you submit, and Stripe saves your card for later orders. Have a code? Enter it on the Stripe checkout page."}
                </p>
              )}
              {selectedPack ? (
                <p className="mt-2 text-sm font-medium text-espresso">
                  Order total: {selectedPriceLabel ?? "shown at checkout"}
                </p>
              ) : null}
            </div>

            {prospects.length === 0 && !loadingProspects ? (
              <div className="rounded-xl border border-dashed border-stone-300 bg-cream/60 p-4">
                <p className="text-sm font-medium text-espresso">Add a prospect to continue</p>
                <p className="mt-1 text-xs text-stone-500">
                  Orders are tied to a prospect so you can track outcomes later.
                </p>
                <div className="mt-4 space-y-3">
                  <div>
                    <label className="block text-sm font-medium text-espresso" htmlFor="wizard-prospect-name">
                      Name
                    </label>
                    <input
                      id="wizard-prospect-name"
                      className="mt-1.5 field-input"
                      value={newProspectName}
                      onChange={(e) => setNewProspectName(e.target.value)}
                      placeholder="Alex Rivera"
                      autoComplete="name"
                    />
                  </div>
                  <div>
                    <label className="block text-sm font-medium text-espresso" htmlFor="wizard-prospect-email">
                      Email
                    </label>
                    <input
                      id="wizard-prospect-email"
                      type="email"
                      className="mt-1.5 field-input"
                      value={newProspectEmail}
                      onChange={(e) => setNewProspectEmail(e.target.value)}
                      placeholder="alex@company.com"
                      autoComplete="email"
                    />
                  </div>
                  <Button
                    type="button"
                    disabled={creatingProspect || !newProspectName.trim() || !newProspectEmail.trim()}
                    onClick={() => void createProspectInline()}
                  >
                    {creatingProspect ? "Adding..." : "Add prospect"}
                  </Button>
                </div>
              </div>
            ) : null}
          </div>
        )}

        {step === 1 && (
          <div className="space-y-4 max-w-xl">
            {prefillProspectId && selectedProspect && String(selectedProspect.id) === prefillProspectId ? (
              <p className="rounded-xl bg-wood/10 px-3 py-2 text-sm text-wood-dark">
                Sending to {selectedProspect.name} ({selectedProspect.email}). Change pack or prospect on the previous step.
              </p>
            ) : null}
            <div>
              <label className="block text-sm font-medium text-espresso">
                Recipient name (for delivery)
              </label>
              <input
                className="mt-2 field-input"
                value={recipientName}
                onChange={(e) => setRecipientName(e.target.value)}
                placeholder={selectedProspect?.name ?? "Full name"}
              />
            </div>

            {!isGuest ? (
              <fieldset>
                <legend className="block text-sm font-medium text-espresso">Shipping address</legend>
                <div className="mt-2 space-y-2">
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
                        Enter company (if needed), street, city, state, and ZIP now.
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
                        Email them a link, or share a redeem code.
                      </span>
                    </span>
                  </label>
                </div>
              </fieldset>
            ) : null}

            {requestAddress ? (
              <div>
                <label className="block text-sm font-medium text-espresso">
                  Recipient email <span className="font-normal text-stone-500">(optional)</span>
                </label>
                <input
                  type="email"
                  className="mt-2 field-input"
                  value={recipientEmail}
                  onChange={(e) => setRecipientEmail(e.target.value)}
                  placeholder={selectedProspect?.email ?? "recipient@company.com"}
                />
                <p className="mt-1 text-xs text-stone-500">
                  If you leave this blank, you&apos;ll get a redeem code
                  {hasSavedCard ? "" : " after checkout"} to share yourself. With an email, we send
                  them a link and include the code as a backup.
                </p>
              </div>
            ) : (
              <ShippingAddressFields
                idPrefix="wizard-shipping"
                value={address}
                onChange={setAddress}
              />
            )}

            <div>
              <label className="block text-sm font-medium text-espresso">
                Note on the gift (card or enclosure)
              </label>
              {fromCrmReminder ? (
                <p className="mt-1 text-xs text-wood-dark">
                  {reminderCrmLabel} demo completed — add a short note they&apos;ll remember.
                </p>
              ) : null}
              <textarea
                className="mt-2 field-input min-h-[88px]"
                value={note}
                onChange={(e) => setNote(e.target.value.slice(0, GIFT_NOTE_MAX_LENGTH))}
                maxLength={GIFT_NOTE_MAX_LENGTH}
                placeholder="Short personal message required before fulfillment."
              />
              <p className="mt-1 text-xs text-stone-500">
                {note.length}/{GIFT_NOTE_MAX_LENGTH} characters (Crumbl gift-note limit)
              </p>
              <NoteTemplates note={note} onApply={setNote} />
            </div>
          </div>
        )}

        {step === 2 && (
          <div className="space-y-4 text-sm">
            {linkPrefill.readyForReview ? (
              <p className="rounded-xl bg-wood/10 px-3 py-2 text-sm text-wood-dark">
                Prefill from your AI Helper link. Confirm below to place the order.
              </p>
            ) : null}
            <div className="rounded-xl bg-cream/80 p-4">
              <p className="text-xs font-semibold uppercase text-stone-500">Prospect</p>
              <p className="mt-1 font-medium text-espresso">
                {selectedProspect?.name ?? recipientName}
              </p>
              <p className="text-stone-600">
                {selectedProspect?.email ?? recipientEmail}
              </p>
              {!selectedProspect && recipientEmail ? (
                <p className="mt-2 text-xs text-stone-500">
                  We&apos;ll add this prospect when you submit.
                </p>
              ) : null}
            </div>
            <div className="rounded-xl bg-cream/80 p-4">
              <p className="text-xs font-semibold uppercase text-stone-500">Cookies</p>
              <p className="mt-1 font-medium text-espresso">{labelForGiftId(giftId)}</p>
              {selectedPack ? (
                <p className="mt-2 text-stone-600">
                  Total: {selectedPriceLabel ?? "shown at checkout"}
                </p>
              ) : null}
            </div>
            <div className="rounded-xl bg-cream/80 p-4">
              <p className="text-xs font-semibold uppercase text-stone-500">Ship to</p>
              <p className="mt-1 font-medium text-espresso">{recipientName}</p>
              {requestAddress ? (
                <>
                  <p className="text-stone-600">{recipientEmail}</p>
                  <p className="mt-2 text-xs text-stone-500">
                    Address will be collected from the recipient by email.
                  </p>
                </>
              ) : (
                <p className="text-stone-600 whitespace-pre-line">{formatShippingAddress(address)}</p>
              )}
            </div>
            <div className="rounded-xl bg-cream/80 p-4">
              <p className="text-xs font-semibold uppercase text-stone-500">Note</p>
              <p className="text-stone-700 whitespace-pre-line">{note}</p>
            </div>
            <p className="text-stone-500">
              {requestAddress
                ? hasSavedCard
                  ? "We will email the recipient and charge your card on file when they send their address."
                  : "Submitting opens Stripe to save your card. After checkout, we will email the recipient for their address."
                : hasSavedCard
                  ? "Submitting charges your card on file. Fulfillment starts after payment."
                  : "Submitting saves your order and opens Stripe to pay. Stripe saves your card for later orders. Have a code? Enter it on the Stripe checkout page."}
            </p>
          </div>
        )}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-4 border-t border-stone-100 px-6 py-4">
        <Link href="/orders" className="text-sm text-stone-600 hover:text-espresso">
          Cancel
        </Link>
        <div className="flex gap-2">
          {step > 0 ? (
            <Button type="button" variant="secondary" onClick={back}>
              <ChevronLeft className="h-4 w-4" />
              Back
            </Button>
          ) : null}
          {step < steps.length - 1 ? (
            <Button type="button" disabled={!canNext} onClick={next}>
              Next
              <ChevronRight className="h-4 w-4" />
            </Button>
          ) : (
            <Button type="button" variant="primary" disabled={!canNext || submitting} onClick={submitOrder}>
              {submitting
                ? "Submitting..."
                : requestAddress
                  ? "Request address"
                  : "Pay & submit order"}
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}
