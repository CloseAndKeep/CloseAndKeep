"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import {
  CardError,
  CardFields,
  CardForm,
  useConfirmCard,
  useFullPageLoad,
} from "@/components/payment/card-form";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/ui/page-header";
import { ApiError, apiFetch } from "@/lib/api";
import { labelForGiftId } from "@/lib/gift-catalog";
import { formatMoney } from "@/lib/gifts";
import { orderStatusLabel } from "@/lib/order-status";
import { ApproveCharge } from "./approve-charge";

type ReviewGift = {
  id: number;
  gift_id: string;
  recipient_name: string;
  recipient_email: string | null;
  shipping_address: string | null;
  note: string;
  status: string;
  price_cents: number;
  needs_approval: boolean;
};

type Review = {
  state: "draft" | "needs_card" | "placed" | "canceled";
  gifts: ReviewGift[];
  total_cents: number;
  currency: string;
  can_use_promo_code: boolean;
  promo_code: string | null;
  discount_cents: number;
  promo_problem: string | null;
  card_label: string | null;
  can_save_card: boolean;
  saved_card_agreement: string | null;
  new_card_agreement: string | null;
};

type CardChoice = { agreement: string | null; setup_intent_id?: string; save_card?: boolean };

const TITLES: Record<Review["state"], string> = {
  draft: "Review your order",
  needs_card: "Your order needs a card",
  placed: "Order placed",
  canceled: "This order was canceled",
};

/** True when no card failed: the bank only wants the seller's approval. */
function onlyNeedsApproval(review: Review): boolean {
  const stopped = review.gifts.filter((gift) => gift.status === "needs_card");
  return stopped.length > 0 && stopped.every((gift) => gift.needs_approval);
}

function pageTitle(review: Review): string {
  return onlyNeedsApproval(review) ? "Your bank needs your approval" : TITLES[review.state];
}

export function ReviewOrder({ token }: { token: string }) {
  const pageReady = useFullPageLoad();
  const [review, setReview] = useState<Review | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setReview(
        await apiFetch<Review>(`/reviews/${token}`, {
          errorMessage: "Unable to load this order.",
        }),
      );
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : "Unable to load this order.");
    }
  }, [token]);

  useEffect(() => {
    if (pageReady) void load();
  }, [pageReady, load]);

  /** Place the order or, if it's already placed, change its card. Neither charges anything. */
  async function submitCard(card: CardChoice) {
    if (!review) return;
    const isDraft = review.state === "draft";
    try {
      setReview(
        await apiFetch<Review>(`/reviews/${token}/${isDraft ? "place" : "card"}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(isDraft ? { total_cents: review.total_cents, ...card } : card),
          errorMessage: "That didn't work. Please try again.",
        }),
      );
      window.scrollTo(0, 0);
    } catch (submitError) {
      // The order changed since it was shown (its price, for example), so show it as it is now.
      if (submitError instanceof ApiError && submitError.status === 409) await load();
      throw submitError;
    }
  }

  if (error) return <CardError message={error} />;
  if (!review) return <p className="text-sm text-stone-500">Loading order…</p>;

  return (
    <div className="max-w-2xl">
      <PageHeader title={pageTitle(review)} />
      {review.state === "placed" ? <PlacedNotice review={review} /> : null}
      {review.state === "needs_card" ? (
        <NeedsCardNotice token={token} review={review} onApproved={setReview} />
      ) : null}

      <GiftList review={review}>
        {review.can_use_promo_code ? (
          <PromoCode token={token} review={review} onChange={setReview} />
        ) : null}
      </GiftList>

      {review.state === "draft" || review.state === "needs_card" ? (
        <Payment token={token} review={review} submitCard={submitCard} />
      ) : (
        // A full page load, so this page's security policy doesn't follow the seller.
        // eslint-disable-next-line @next/next/no-html-link-for-pages
        <a
          href="/orders"
          className="mt-6 inline-flex rounded-full bg-wood px-5 py-2.5 text-sm font-medium text-white shadow-sm hover:bg-wood-dark"
        >
          View orders
        </a>
      )}
    </div>
  );
}

const UNPAID = ["no_address", "ready", "needs_card"];

function PlacedNotice({ review }: { review: Review }) {
  const unpaid = review.gifts.filter((gift) => UNPAID.includes(gift.status));
  if (unpaid.length === 0) return null;
  const card = review.card_label;
  if (!card) {
    return (
      <p className="mb-6 rounded-2xl border border-amber-200/90 bg-amber-50/60 p-5 text-sm text-stone-700">
        You removed the card for this order, so we can&apos;t charge it. We&apos;ll email you to add
        another when a gift is ready to send.
      </p>
    );
  }
  return (
    <p className="mb-6 rounded-2xl border border-emerald-200/80 bg-emerald-50/60 p-5 text-sm text-stone-700">
      {unpaid.length === review.gifts.length ? (
        <>
          <span className="font-medium text-espresso">You haven&apos;t been charged yet.</span>{" "}
          We&apos;ll charge {card} for each gift when we send it.
        </>
      ) : (
        <>We&apos;ll charge {card} for each remaining gift when we send it.</>
      )}
    </p>
  );
}

function NeedsCardNotice({
  token,
  review,
  onApproved,
}: {
  token: string;
  review: Review;
  onApproved: (review: Review) => void;
}) {
  const waiting = review.gifts.filter((gift) => gift.needs_approval);
  return (
    <div className="mb-6 rounded-2xl border border-amber-200/90 bg-amber-50/60 p-5 text-sm text-stone-700">
      {waiting.length > 0 ? (
        <p>
          Your bank wants you to approve a charge before we can send{" "}
          {waiting.length === 1 ? "a gift" : "some gifts"}. Approve it, or use another card below.
        </p>
      ) : (
        <p>
          We couldn&apos;t charge your card, so we haven&apos;t sent the gifts marked “
          {orderStatusLabel("needs_card")}”. Use another card and we&apos;ll carry on.
        </p>
      )}
      {waiting.map((gift) => (
        <ApproveCharge<Review>
          key={gift.id}
          approvalPath={`/reviews/${token}/gifts/${gift.id}/approval`}
          label={`Approve ${formatMoney(gift.price_cents, review.currency)} for ${gift.recipient_name}`}
          onApproved={onApproved}
        />
      ))}
    </div>
  );
}

function GiftList({ review, children }: { review: Review; children?: React.ReactNode }) {
  return (
    <section className="rounded-2xl border border-stone-200/90 bg-white/90 shadow-sm">
      <ul className="max-h-[32rem] divide-y divide-stone-100 overflow-y-auto">
        {review.gifts.map((gift) => (
          <li key={gift.id} className="flex justify-between gap-4 px-6 py-4 text-sm">
            <div className="min-w-0">
              <p className="font-medium text-espresso">
                {labelForGiftId(gift.gift_id)} for {gift.recipient_name}
              </p>
              <p className="mt-1 text-stone-600">{destination(gift)}</p>
              <p className="mt-1 text-stone-500">“{gift.note}”</p>
              {review.state !== "draft" ? (
                <p className="mt-1 text-xs font-medium text-stone-500">
                  {gift.needs_approval
                    ? "Waiting for your approval"
                    : orderStatusLabel(gift.status)}
                </p>
              ) : null}
            </div>
            <p className="font-medium text-espresso">
              {formatMoney(gift.price_cents, review.currency)}
            </p>
          </li>
        ))}
      </ul>
      {children}
      <p className="flex justify-between border-t border-stone-200 px-6 py-4 font-medium text-espresso">
        <span>Total</span>
        <span>{formatMoney(review.total_cents, review.currency)}</span>
      </p>
    </section>
  );
}

function PromoCode({
  token,
  review,
  onChange,
}: {
  token: string;
  review: Review;
  onChange: (review: Review) => void;
}) {
  const [code, setCode] = useState("");
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(review.promo_problem);

  async function apply(newCode: string) {
    setChecking(true);
    setError(null);
    try {
      onChange(
        await apiFetch<Review>(`/reviews/${token}/promo-code`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code: newCode }),
          errorMessage: "We couldn't check that code. Please try again.",
        }),
      );
      setCode("");
    } catch (applyError) {
      setError(applyError instanceof Error ? applyError.message : "Please try again.");
    } finally {
      setChecking(false);
    }
  }

  if (review.promo_code) {
    return (
      <p className="flex justify-between border-t border-stone-100 px-6 py-4 text-sm text-stone-600">
        <span>
          Code {review.promo_code}
          <button
            type="button"
            className="ml-3 font-medium text-wood-dark hover:underline"
            disabled={checking}
            onClick={() => apply("")}
          >
            Remove
          </button>
        </span>
        <span>−{formatMoney(review.discount_cents, review.currency)}</span>
      </p>
    );
  }
  return (
    <form
      className="border-t border-stone-100 px-6 py-4"
      onSubmit={(event) => {
        event.preventDefault();
        void apply(code);
      }}
    >
      <div className="flex gap-2">
        <input
          aria-label="Promo code"
          placeholder="Promo code"
          maxLength={64}
          className="w-48 rounded-xl border border-stone-300 bg-white px-3 py-2 text-sm text-espresso outline-none focus:border-wood"
          value={code}
          onChange={(event) => setCode(event.target.value)}
        />
        <Button type="submit" variant="secondary" disabled={checking || !code.trim()}>
          {checking ? "Checking…" : "Apply"}
        </Button>
      </div>
      {error ? <CardError message={error} /> : null}
    </form>
  );
}

function destination(gift: ReviewGift): string {
  if (gift.shipping_address) return `Ship to ${gift.shipping_address.replace(/\n/g, ", ")}`;
  if (gift.recipient_email) return `We'll ask ${gift.recipient_email} for the address`;
  return "You'll get a code to share so they can enter their address";
}

type SubmitCard = (card: CardChoice) => Promise<void>;

function Payment({
  token,
  review,
  submitCard,
}: {
  token: string;
  review: Review;
  submitCard: SubmitCard;
}) {
  const [useOtherCard, setUseOtherCard] = useState(false);
  const useSavedCard = Boolean(review.card_label) && !useOtherCard;

  return (
    <section className="mt-6 rounded-2xl border border-stone-200/90 bg-white/90 p-6 shadow-sm">
      <h2 className="mb-4 font-display text-xl text-espresso">Card</h2>
      {useSavedCard ? (
        <>
          <p className="text-sm">
            <span className="font-medium text-espresso">{review.card_label}</span>{" "}
            <button
              type="button"
              className="ml-2 font-medium text-wood-dark hover:underline"
              onClick={() => setUseOtherCard(true)}
            >
              Use a different card
            </button>
          </p>
          <SubmitForm
            action={review.state === "draft" ? PLACE_ORDER : USE_CARD}
            agreement={review.saved_card_agreement}
            onSubmitCard={() => submitCard({ agreement: review.saved_card_agreement })}
          />
        </>
      ) : (
        <CardForm setupPath={`/reviews/${token}/card-setup`}>
          {(saveCardAgreement) => (
            <NewCard
              review={review}
              saveCardAgreement={saveCardAgreement}
              submitCard={submitCard}
            />
          )}
        </CardForm>
      )}
    </section>
  );
}

function NewCard({
  review,
  saveCardAgreement,
  submitCard,
}: {
  review: Review;
  saveCardAgreement: string;
  submitCard: SubmitCard;
}) {
  const { accepted, confirmCard } = useConfirmCard();
  const [saveCard, setSaveCard] = useState(false);

  return (
    <SubmitForm
      action={review.state === "draft" ? PLACE_ORDER : USE_CARD}
      agreement={review.new_card_agreement}
      onSubmitCard={async () =>
        submitCard({
          agreement: review.new_card_agreement,
          setup_intent_id: await confirmCard(),
          save_card: saveCard,
        })
      }
    >
      <CardFields accepted={accepted} />
      {review.can_save_card ? (
        <label className="mt-5 flex items-start gap-3 text-sm text-stone-700">
          <input
            type="checkbox"
            className="mt-0.5 h-4 w-4 rounded border-stone-300 text-wood focus:ring-wood"
            checked={saveCard}
            onChange={(event) => setSaveCard(event.target.checked)}
          />
          <span>{saveCardAgreement}</span>
        </label>
      ) : null}
    </SubmitForm>
  );
}

type Action = { label: string; working: string };
const PLACE_ORDER: Action = { label: "Place order", working: "Placing order…" };
const USE_CARD: Action = { label: "Use this card", working: "Saving…" };

function SubmitForm({
  action,
  agreement,
  onSubmitCard,
  children,
}: {
  action: Action;
  agreement: string | null;
  onSubmitCard: () => Promise<void>;
  children?: React.ReactNode;
}) {
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      await onSubmitCard();
    } catch (submitError) {
      setError(submitError instanceof Error ? submitError.message : "Please try again.");
      setSubmitting(false);
    }
  }

  return (
    <form onSubmit={onSubmit}>
      {children}
      <p className="mt-5 text-sm text-stone-600">{agreement}</p>
      {error ? <CardError message={error} /> : null}
      <Button type="submit" className="mt-5" disabled={submitting}>
        {submitting ? action.working : action.label}
      </Button>
    </form>
  );
}
