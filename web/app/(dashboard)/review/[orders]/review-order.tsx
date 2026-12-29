"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ordersPath } from "@/components/orders/order-placed";
import { ORDER_LAYOUT, ORDER_PANEL, OrderSummary } from "@/components/orders/order-summary";
import { PlacingNote } from "@/components/orders/placing-note";
import { PromoCode, type AppliedPromo } from "@/components/orders/promo-code";
import { CardError, useFullPageLoad } from "@/components/payment/card-form";
import {
  Payment,
  PLACE_ORDER,
  USE_CARD,
  type CardChoice,
  type SavedCard,
} from "@/components/payment/payment";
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
  /** Set when we ask the recipient for their address. */
  recipient_email: string | null;
  prospect_email: string | null;
  shipping_address: string | null;
  note: string;
  status: string;
  price_cents: number;
  needs_approval: boolean;
};

type Review = SavedCard & AppliedPromo & {
  state: "draft" | "needs_card" | "placed" | "canceled";
  gifts: ReviewGift[];
  total_cents: number;
};

const TITLES = {
  draft: "Review your order",
  needs_card: "Your order needs a card",
  canceled: "This order was canceled",
};

type ShownReview = Review & { state: keyof typeof TITLES };

/** True when no card failed: the bank only wants the seller's approval. */
function onlyNeedsApproval(review: Review): boolean {
  const stopped = review.gifts.filter((gift) => gift.status === "needs_card");
  return stopped.length > 0 && stopped.every((gift) => gift.needs_approval);
}

export function ReviewOrder({ orders }: { orders: string }) {
  const pageReady = useFullPageLoad();
  const [review, setReview] = useState<ShownReview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const appliedCode = useRef<string | null>(null);

  /** Show the order, or open its own page once there's nothing left to do here. */
  const show = useCallback((next: Review, { justPlaced = false } = {}) => {
    if (next.state === "placed") {
      // A full page load, so this page's security policy doesn't follow the seller.
      window.location.replace(
        ordersPath(
          next.gifts.map((gift) => gift.id),
          { justPlaced },
        ),
      );
      return;
    }
    appliedCode.current = next.promo_code;
    setReview({ ...next, state: next.state });
  }, []);

  const loadWithCode = useCallback(
    async (code: string | null) => {
      const query = code ? `?${new URLSearchParams({ promo_code: code })}` : "";
      show(
        await apiFetch<Review>(`/reviews/${orders}${query}`, {
          errorMessage: "Unable to load this order.",
        }),
      );
    },
    [orders, show],
  );

  const load = useCallback(async () => {
    try {
      await loadWithCode(appliedCode.current);
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : "Unable to load this order.");
    }
  }, [loadWithCode]);

  useEffect(() => {
    if (pageReady) void load();
  }, [pageReady, load]);

  /** Place the order or, if its card didn't work, use another. Neither charges anything. */
  async function submitCard(card: CardChoice) {
    if (!review) return;
    const isDraft = review.state === "draft";
    try {
      show(
        await apiFetch<Review>(`/reviews/${orders}/${isDraft ? "place" : "card"}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            total_cents: review.total_cents,
            card_label: review.card_label,
            promo_code: review.promo_code,
            ...card,
          }),
          errorMessage: "That didn't work. Please try again.",
        }),
        { justPlaced: isDraft },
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
    <>
      <PageHeader
        title={onlyNeedsApproval(review) ? "Your bank needs your approval" : TITLES[review.state]}
      />
      {review.state === "needs_card" ? (
        <NeedsCardNotice review={review} onApproved={load} />
      ) : null}

      <div className={ORDER_LAYOUT}>
        <ul className={`divide-y divide-stone-100 ${ORDER_PANEL}`}>
          {review.gifts.map((gift) => (
            <GiftDetails key={gift.id} gift={gift} />
          ))}
        </ul>

        <OrderSummary
          totalCents={review.total_cents}
          discountCents={review.discount_cents}
          promo={
            review.state === "draft" ? <PromoCode applied={review} onChange={loadWithCode} /> : null
          }
        >
          {review.state === "canceled" ? (
            // A full page load, so this page's security policy doesn't follow the seller.
            // eslint-disable-next-line @next/next/no-html-link-for-pages
            <a
              href="/orders"
              className="flex justify-center rounded-full bg-wood px-5 py-3 text-sm font-medium text-white shadow-sm hover:bg-wood-dark"
            >
              View orders
            </a>
          ) : (
            <Payment
              saved={review}
              action={review.state === "draft" ? PLACE_ORDER : USE_CARD}
              submitCard={submitCard}
            />
          )}
          {review.state === "draft" ? <PlacingNote /> : null}
          {review.state === "needs_card" ? <NoChargeNote /> : null}
        </OrderSummary>
      </div>
    </>
  );
}

function NeedsCardNotice({
  review,
  onApproved,
}: {
  review: Review;
  onApproved: () => Promise<void>;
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
          {orderStatusLabel("needs_card")}”. The card you choose is used for every gift below.
        </p>
      )}
      {waiting.map((gift) => (
        <ApproveCharge
          key={gift.id}
          orderId={gift.id}
          label={`Approve ${formatMoney(gift.price_cents)} for ${gift.recipient_name}`}
          onApproved={onApproved}
        />
      ))}
    </div>
  );
}

function GiftDetails({ gift }: { gift: ReviewGift }) {
  return (
    <li className="p-6">
      <h2 className="break-words text-sm font-medium text-espresso">{gift.recipient_name}</h2>
      <dl className="mt-3 space-y-2 pl-4 text-sm">
        <Row label="Gift">{labelForGiftId(gift.gift_id)}</Row>
        <Row label="Price">{formatMoney(gift.price_cents)}</Row>
        <Row label="Email">{gift.recipient_email ?? gift.prospect_email ?? "—"}</Row>
        <Row label="Ship to">{gift.shipping_address?.replace(/\s*\n\s*/g, ", ") || "—"}</Row>
        <Row label="Note">{gift.note}</Row>
        {gift.status !== "draft" ? (
          <Row label="Status">
            {gift.needs_approval ? "Waiting for your approval" : orderStatusLabel(gift.status)}
          </Row>
        ) : null}
      </dl>
    </li>
  );
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[4.5rem_minmax(0,1fr)] gap-4">
      <dt className="text-stone-500">{label}</dt>
      <dd className="whitespace-pre-line break-words text-espresso">{children}</dd>
    </div>
  );
}

function NoChargeNote() {
  return (
    <p className="mt-3 text-xs leading-relaxed text-stone-500">
      You will not be charged now. Each gift is charged when we send it.
    </p>
  );
}
