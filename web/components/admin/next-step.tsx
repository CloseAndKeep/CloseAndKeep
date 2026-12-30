"use client";

import { useState } from "react";
import { useOrderActions } from "@/components/admin/use-order-actions";
import { Button } from "@/components/ui/button";
import type { AdminOrder } from "@/lib/admin-orders";
import { formatMoney } from "@/lib/gifts";

const CARD_PROBLEMS: Record<string, string> = {
  declined: "The card was declined. The seller needs to add another one.",
  approval: "The seller's bank wants them to approve the charge.",
  removed: "The seller's card was removed. They need to add another one.",
};

/** What the team should do with this order now, and the button that does it. */
export function NextStep({
  order,
  onChange,
}: {
  order: AdminOrder;
  onChange: (order: AdminOrder) => void;
}) {
  const actions = useOrderActions(order.id, onChange);
  const [tracking, setTracking] = useState<string | null>(null);
  const { title, text } = nextStep(order);
  const price = order.price_cents != null ? ` ${formatMoney(order.price_cents)}` : "";

  return (
    <section className="mb-6 rounded-2xl border border-stone-200/90 bg-white/90 p-6 shadow-sm">
      <h2 className="font-display text-xl text-espresso">{title}</h2>
      <p className="mt-2 text-sm text-stone-600">{text}</p>
      <div className="mt-4 flex flex-wrap items-end gap-3 empty:hidden">
        {order.status === "ready" ? (
          <Button disabled={actions.working} onClick={actions.charge}>
            {order.payment_status === "charging" ? "Check again" : `Charge card${price}`}
          </Button>
        ) : null}
        {order.status === "queued" ? (
          <Button disabled={actions.working} onClick={() => actions.setStatus("ordered")}>
            Mark ordered
          </Button>
        ) : null}
        {order.status === "ordered" ? (
          <>
            <label className="block w-full text-sm font-medium text-espresso sm:w-64">
              Tracking number (optional)
              <input
                className="field-input mt-1 block"
                maxLength={255}
                value={tracking ?? order.tracking_number ?? ""}
                onChange={(event) => setTracking(event.target.value)}
              />
            </label>
            <Button
              disabled={actions.working}
              onClick={() => actions.tellSeller("shipped", tracking ?? undefined)}
            >
              Mark shipped and email seller
            </Button>
          </>
        ) : null}
        {order.status === "shipped" ? (
          <Button disabled={actions.working} onClick={() => actions.tellSeller("delivered")}>
            Mark delivered and email seller
          </Button>
        ) : null}
        {order.status === "shipped" || order.status === "delivered" ? (
          <Button
            variant="secondary"
            disabled={actions.working}
            onClick={() => actions.tellSeller(order.status as "shipped" | "delivered")}
          >
            {order.status === "shipped" ? "Send the shipped email" : "Send the delivered email"}
          </Button>
        ) : null}
      </div>
      {actions.error ? <p className="mt-3 text-sm text-rose-700">{actions.error}</p> : null}
    </section>
  );
}

function nextStep(order: AdminOrder): { title: string; text: string } {
  const isPaid = order.payment_status === "paid";
  const unpaid = isPaid
    ? ""
    : " The seller wasn't charged. To charge them, set the status back to To order.";
  if (order.payment_status === "charging") {
    return {
      title: "Check the charge",
      text: "Stripe hasn't confirmed this charge yet. Don't order the gift until it does.",
    };
  }
  switch (order.status) {
    case "draft":
      return { title: "Not placed yet", text: "The seller hasn't placed this order." };
    case "no_address":
      return {
        title: "Waiting for the address",
        text: "The recipient hasn't sent it. If you have it, add it under Edit order.",
      };
    case "ready":
      return {
        title: "Charge the card",
        text: "Do this right before you place the bakery order.",
      };
    case "needs_card":
      return {
        title: "Wait for the seller",
        text: CARD_PROBLEMS[order.card_problem ?? "declined"],
      };
    case "queued":
      return {
        title: "Place the bakery order",
        text: "The card is charged. Order the gift, then mark it ordered.",
      };
    case "ordered":
      return {
        title: "Wait for it to ship",
        text: `The bakery order is placed.${unpaid}`,
      };
    case "shipped":
      return {
        title: "Wait for it to arrive",
        text: `The gift is on its way.${unpaid}`,
      };
    case "delivered":
      return {
        title: "Done",
        text: `The gift was delivered.${unpaid}`,
      };
    default:
      return canceled(order, isPaid);
  }
}

function canceled(order: AdminOrder, isPaid: boolean): { title: string; text: string } {
  if (isPaid && order.refunded) {
    return { title: "Canceled", text: "The seller was refunded." };
  }
  if (isPaid) {
    return {
      title: "Canceled, check the refund",
      text: "The seller was charged, and canceling doesn't refund them. Do that in Stripe.",
    };
  }
  const reason =
    order.cancel_reason === "declined"
      ? "The recipient declined the gift."
      : order.cancel_reason === "link_expired"
        ? "The recipient didn't send an address before the link expired."
        : "";
  return { title: "Canceled", text: `${reason} The seller wasn't charged.`.trim() };
}
