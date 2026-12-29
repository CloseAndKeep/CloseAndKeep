"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { ordersPath } from "@/components/orders/order-placed";
import { ORDER_LAYOUT, ORDER_PANEL, OrderSummary } from "@/components/orders/order-summary";
import { PlacingNote } from "@/components/orders/placing-note";
import { PromoCode, type AppliedPromo } from "@/components/orders/promo-code";
import { CardError, useFullPageLoad } from "@/components/payment/card-form";
import {
  Payment,
  PLACE_ORDER,
  type CardChoice,
  type SavedCard,
} from "@/components/payment/payment";
import { GIFT_NOTE_MAX_LENGTH } from "@/lib/gift-notes";
import { ApiError, apiFetch } from "@/lib/api";
import { NoteTemplates } from "@/components/orders/note-templates";
import {
  isCompleteShippingAddress,
  shippingAddressPayload,
  type ShippingAddressValue,
} from "@/components/orders/shipping-address-fields";
import { ShippingAddressSearch } from "@/components/orders/shipping-address-search";
import {
  prospectEmail,
  RecipientSearch,
  type Prospect,
  type Recipient,
} from "@/components/orders/recipient-search";
import { parseOrderPrefill, type AddressMode } from "@/lib/order-prefill";

/** What the gift costs now, with any promo code, and the seller's saved card. */
type Quote = SavedCard & AppliedPromo & { total_cents: number };

export function GiftOrderForm() {
  const searchParams = useSearchParams();
  const linkPrefill = useMemo(() => parseOrderPrefill(searchParams), [searchParams]);
  const prefillProspectId = searchParams.get("prospect_id");
  const [recipient, setRecipient] = useState<Recipient>({
    name: linkPrefill.name,
    email: linkPrefill.email,
  });
  const recipientTouched = useRef(false);
  const [addressMode, setAddressMode] = useState<AddressMode>(
    linkPrefill.name || linkPrefill.email ? linkPrefill.addressMode : "known",
  );
  const [address, setAddress] = useState<ShippingAddressValue>(linkPrefill.address);
  const [note, setNote] = useState(linkPrefill.note);
  const [addressError, setAddressError] = useState<string | null>(null);
  const [quote, setQuote] = useState<Quote | null>(null);
  const [quoteError, setQuoteError] = useState<string | null>(null);
  const pageReady = useFullPageLoad();
  const detailsForm = useRef<HTMLFormElement>(null);
  const addressSection = useRef<HTMLDivElement>(null);

  // Coming back to a sent form with the Back button starts a new order.
  useEffect(() => {
    const reloadIfRestored = (event: PageTransitionEvent) => {
      if (event.persisted) window.location.reload();
    };
    window.addEventListener("pageshow", reloadIfRestored);
    return () => window.removeEventListener("pageshow", reloadIfRestored);
  }, []);

  useEffect(() => {
    let active = true;
    async function load() {
      if (!prefillProspectId) return;
      const prospect = await apiFetch<Prospect>(
        `/prospects/${encodeURIComponent(prefillProspectId)}`,
        { errorMessage: "Unable to load prospect." },
      ).catch(() => null);
      // Only fill an untouched form; a slow load must not replace what the seller chose.
      if (active && prospect && !recipientTouched.current) {
        setRecipient({ name: prospect.name, email: prospectEmail(prospect) });
      }
    }
    void load();
    return () => {
      active = false;
    };
  }, [prefillProspectId]);

  const recipientName = recipient.name.trim();
  const recipientEmail = recipient.email.trim();
  const requestAddress = addressMode === "request";

  const newestQuote = useRef(0);
  const appliedCode = useRef<string | null>(null);
  const fetchQuote = useCallback(async (code: string | null) => {
    const request = ++newestQuote.current;
    const query = code ? `?${new URLSearchParams({ promo_code: code })}` : "";
    try {
      const terms = await apiFetch<Quote>(`/order-quote${query}`, {
        // The Back button would otherwise reuse an old answer, without a card saved since.
        cache: "no-store",
        errorMessage: "We couldn't get the price. Please reload the page.",
      });
      if (newestQuote.current !== request) return;
      appliedCode.current = terms.promo_code;
      setQuote(terms);
      setQuoteError(null);
    } catch (loadError) {
      if (newestQuote.current === request) throw loadError;
    }
  }, []);

  const loadQuote = useCallback(async () => {
    try {
      await fetchQuote(appliedCode.current);
    } catch (loadError) {
      setQuoteError(loadError instanceof Error ? loadError.message : "Please reload the page.");
    }
  }, [fetchQuote]);

  useEffect(() => {
    if (pageReady) void loadQuote();
  }, [pageReady, loadQuote]);

  /** Checked before the card goes to Stripe, so the seller fixes the gift first. */
  function detailsAreComplete(): boolean {
    if (!detailsForm.current?.reportValidity()) return false;
    // Before an address is picked, only the search box shows, so native `required` can't catch it.
    if (!requestAddress && !isCompleteShippingAddress(address)) {
      setAddressError("Enter the shipping address.");
      addressSection.current?.scrollIntoView({ block: "center" });
      return false;
    }
    setAddressError(null);
    return true;
  }

  /** Create and place the order. This never charges the card. */
  async function placeOrder(card: CardChoice) {
    if (!quote) return;
    // The form only supplies the name and email. The API reuses the seller's prospect with the
    // same name and email, or adds a new one.
    const prospect = await apiFetch<Prospect>("/prospects", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: recipientName, email: recipientEmail, deal_status: "open" }),
      errorMessage: "Unable to add the recipient.",
    });
    try {
      const { order_id } = await apiFetch<{ order_id: number }>("/gift-orders/place", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ...card,
          card_label: quote.card_label,
          total_cents: quote.total_cents,
          promo_code: quote.promo_code,
          gift: {
            prospect_id: prospect.id,
            recipient_name: recipientName,
            note: note.trim(),
            ...(requestAddress
              ? { request_recipient_address: true, recipient_email: recipientEmail }
              : shippingAddressPayload(address)),
          },
        }),
        errorMessage: "We couldn't place this order. Please try again.",
      });
      window.location.assign(ordersPath([order_id], { justPlaced: true }));
    } catch (placeError) {
      // The price or card changed since it was shown, so show it as it is now.
      if (placeError instanceof ApiError && placeError.status === 409) await loadQuote();
      throw placeError;
    }
  }

  if (!pageReady) return <p className="text-sm text-stone-500">Loading order form…</p>;

  return (
    <div className={ORDER_LAYOUT}>
      <form
        ref={detailsForm}
        onSubmit={(event) => event.preventDefault()}
        className={`space-y-6 p-6 sm:p-8 ${ORDER_PANEL}`}
      >
        {linkPrefill.email ? (
          <p className="rounded-xl bg-wood/10 px-3 py-2 text-sm text-wood-dark">
            Filled in from your link. Check the details, then place the order.
          </p>
        ) : null}

        <RecipientSearch
          idPrefix="order-recipient"
          value={recipient}
          onChange={(next) => {
            recipientTouched.current = true;
            setRecipient(next);
          }}
        />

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
                  Enter it now.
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
                  We email them a link.
                </span>
              </span>
            </label>
          </div>
        </fieldset>

        {requestAddress ? null : (
          <div ref={addressSection}>
            <ShippingAddressSearch
              idPrefix="order-shipping"
              value={address}
              onChange={(next) => {
                setAddress(next);
                setAddressError(null);
              }}
            />
            {addressError ? <CardError message={addressError} /> : null}
          </div>
        )}

        <div>
          <label className="block text-sm font-medium text-espresso" htmlFor="order-note">
            Note on the gift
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
            {note.length}/{GIFT_NOTE_MAX_LENGTH} characters
          </p>
          <NoteTemplates onApply={setNote} />
        </div>
      </form>

      <OrderSummary
        totalCents={quote?.total_cents ?? null}
        discountCents={quote?.discount_cents}
        promo={
          quote ? <PromoCode applied={quote} onChange={fetchQuote} /> : null
        }
      >
        {quoteError ? <CardError message={quoteError} /> : null}
        {quote ? (
          <>
            <Payment
              saved={quote}
              action={PLACE_ORDER}
              submitCard={placeOrder}
              isReady={detailsAreComplete}
            />
            <PlacingNote />
          </>
        ) : null}
      </OrderSummary>
    </div>
  );
}
