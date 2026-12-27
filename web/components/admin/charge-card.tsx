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
  currency: string | null;
  paid_at: string | null;
  charged_card: string | null;
  card_problem: string | null;
  owner_is_guest: boolean;
};

const PROBLEMS: Record<string, string> = {
  declined: "The card was declined. The seller has been asked for another one.",
  approval: "The seller's bank wants them to approve the charge. They've been asked to.",
  removed: "The seller's card was removed. They've been asked for another one.",
};

/** Charges the seller for this gift, right before the team orders it. Nothing else charges. */
export function ChargeCard<Gift extends ChargeableGift>({
  gift,
  onCharged,
}: {
  gift: Gift;
  onCharged: (gift: Gift) => void;
}) {
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const amount = gift.price_cents != null ? formatMoney(gift.price_cents, gift.currency) : null;
  const isCharging = gift.payment_status === "charging";
  const isPaid = gift.payment_status === "paid";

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
    <section className="mb-6 rounded-2xl border border-stone-200/90 bg-white/90 p-6 shadow-sm">
      <h2 className="font-display text-xl text-espresso">
        {isCharging ? "Checking the charge" : teamStatusLabel(gift.status)}
      </h2>
      <p className="mt-2 text-sm text-stone-600">{explanation(gift, amount)}</p>
      {error ? <p className="mt-3 text-sm text-rose-700">{error}</p> : null}
      {gift.status === "ready" && !isPaid ? (
        <Button className="mt-4" disabled={working} onClick={charge}>
          {working ? "Working…" : isCharging ? "Check again" : `Charge card ${amount}`}
        </Button>
      ) : null}
    </section>
  );
}

function explanation(gift: ChargeableGift, amount: string | null): string {
  if (gift.payment_status === "charging") {
    return "Stripe hasn't confirmed this charge yet. Don't order the gift until it does.";
  }
  if (gift.payment_status === "paid") {
    if (!gift.paid_at) return "Paid.";
    const paidOn = new Date(gift.paid_at).toLocaleString();
    return `Charged ${amount} to ${gift.charged_card ?? "their card"} on ${paidOn}.`;
  }
  switch (gift.status) {
    case "ready":
      return "Not charged yet. Charge the card right before you place the bakery order.";
    case "needs_card":
      if (gift.owner_is_guest) {
        return "Don't order this gift. The card didn't work, and we can't email a guest. The gift is canceled in 7 days.";
      }
      return `Don't order this gift. ${PROBLEMS[gift.card_problem ?? "declined"]} If they don't fix it within 7 days, the gift is canceled.`;
    case "no_address":
      return "Not charged. We're waiting for the shipping address.";
    default:
      return "Not charged.";
  }
}
