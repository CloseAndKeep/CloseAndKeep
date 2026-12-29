"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import { formatMoney } from "@/lib/gifts";
import { teamStatusLabel } from "@/lib/order-status";

type ChargeableGift = {
  id: number;
  status: string;
  payment_status: string;
  price_cents: number | null;
  paid_at: string | null;
  card_label: string | null;
  card_problem: string | null;
  promo_code: string | null;
  discount_percentage: number | null;
};

const PROBLEMS: Record<string, string> = {
  declined: "The card was declined. The seller needs to add another one.",
  approval: "The seller's bank wants them to approve the charge.",
  removed: "The seller's card was removed. They need to add another one.",
};

/** What the order page says about charging this gift, and the button that does it. */
export function ChargeCard<Gift extends ChargeableGift>({
  gift,
  onCharged,
}: {
  gift: Gift;
  onCharged: (gift: Gift) => void;
}) {
  const amount = gift.price_cents != null ? formatMoney(gift.price_cents) : null;

  return (
    <section className="mb-6 rounded-2xl border border-stone-200/90 bg-white/90 p-6 shadow-sm">
      <h2 className="font-display text-xl text-espresso">
        {gift.payment_status === "charging" ? "Checking the charge" : teamStatusLabel(gift.status)}
      </h2>
      <p className="mt-2 text-sm text-stone-600">{explanation(gift, amount)}</p>
      {gift.promo_code ? (
        <p className="mt-1 text-sm text-stone-600">
          {gift.discount_percentage}% off with promo code {gift.promo_code}.
        </p>
      ) : null}
      {canCharge(gift) ? (
        <div className="mt-4">
          <ChargeButton
            gift={gift}
            label={amount ? `Charge card ${amount}` : "Charge card"}
            onCharged={onCharged}
          />
        </div>
      ) : null}
    </section>
  );
}

export function canCharge(gift: Pick<ChargeableGift, "status" | "payment_status">): boolean {
  return gift.status === "ready" && gift.payment_status !== "paid";
}

/** Charges the seller for this gift, right before the team orders it. Nothing else charges. */
export function ChargeButton<
  Gift extends Pick<ChargeableGift, "id" | "payment_status">,
>({
  gift,
  label,
  onCharged,
  className,
}: {
  gift: Gift;
  label: string;
  onCharged: (gift: Gift) => void;
  className?: string;
}) {
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const isCharging = gift.payment_status === "charging";

  async function charge() {
    setWorking(true);
    setError(null);
    try {
      onCharged(
        await apiFetch<Gift>(`/admin/gift-orders/${gift.id}/charge`, {
          method: "POST",
          errorMessage: "Unable to charge the card.",
        }),
      );
    } catch (chargeError) {
      setError(chargeError instanceof Error ? chargeError.message : "Unable to charge the card.");
    } finally {
      setWorking(false);
    }
  }

  return (
    <>
      <Button className={className} disabled={working} onClick={charge}>
        {isCharging ? "Check again" : label}
      </Button>
      {error ? <p className="mt-2 text-sm text-rose-700">{error}</p> : null}
    </>
  );
}

function explanation(gift: ChargeableGift, amount: string | null): string {
  if (gift.payment_status === "charging") {
    return "Stripe hasn't confirmed this charge yet. Don't order the gift until it does.";
  }
  if (gift.payment_status === "paid") {
    if (!gift.paid_at) return "Paid.";
    const paidOn = new Date(gift.paid_at).toLocaleString();
    return `Charged ${amount} to ${gift.card_label ?? "their card"} on ${paidOn}.`;
  }
  switch (gift.status) {
    case "ready":
      return "Not charged yet. Charge the card right before you place the bakery order.";
    case "needs_card":
      return `Don't order this gift. ${PROBLEMS[gift.card_problem ?? "declined"]}`;
    case "no_address":
      return "Not charged. We're waiting for the shipping address.";
    default:
      return "Not charged.";
  }
}
