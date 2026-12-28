"use client";

import { useSearchParams } from "next/navigation";

/** Where to send the seller for these gifts: the order's page, or the list if there are several. */
export function ordersPath(orderIds: number[], { justPlaced }: { justPlaced: boolean }): string {
  const path = orderIds.length === 1 ? `/orders/${orderIds[0]}` : "/orders";
  return justPlaced ? `${path}?placed=1` : path;
}

/** Shown on the page the seller lands on right after placing an order. */
export function OrderPlacedNotice() {
  if (useSearchParams().get("placed") !== "1") return null;
  return (
    <p
      role="status"
      className="mb-6 rounded-2xl border border-emerald-200/80 bg-emerald-50/60 p-5 text-sm font-medium text-espresso"
    >
      Order placed successfully
    </p>
  );
}
