import { useState } from "react";
import type { AdminOrder } from "@/lib/admin-orders";
import { apiFetch } from "@/lib/api";

function send(orderId: number, method: string, path: string, body?: object): Promise<AdminOrder> {
  return apiFetch<AdminOrder>(`/admin/gift-orders/${orderId}${path}`, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
    errorMessage: "Unable to update order.",
  });
}

/** Everything an admin can do to an order. Only `edit` and `setStatus` have no other effects. */
export function useOrderActions(orderId: number, onChange: (order: AdminOrder) => void) {
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  /** Run one change at a time. True if it worked. */
  async function run(change: () => Promise<AdminOrder>): Promise<boolean> {
    setWorking(true);
    setError(null);
    try {
      onChange(await change());
      return true;
    } catch (changeError) {
      setError(changeError instanceof Error ? changeError.message : "Unable to update order.");
      // Part of it may have worked, or someone else changed the order first.
      await apiFetch<AdminOrder>(`/admin/gift-orders/${orderId}`).then(onChange, () => {});
      return false;
    } finally {
      setWorking(false);
    }
  }

  return {
    working,
    error,
    edit: (changes: object) => run(() => send(orderId, "PATCH", "", changes)),
    setStatus: (status: string) => run(() => send(orderId, "PATCH", "", { status })),
    charge: () => run(() => send(orderId, "POST", "/charge")),
    cancel: () => run(() => send(orderId, "POST", "/cancel")),
    /** Mark the gift shipped or delivered and email the seller. */
    tellSeller: (news: "shipped" | "delivered", trackingNumber?: string) =>
      run(async () => {
        if (trackingNumber !== undefined) {
          await send(orderId, "PATCH", "", { tracking_number: trackingNumber });
        }
        return send(orderId, "POST", "/tell-seller", { news });
      }),
  };
}
