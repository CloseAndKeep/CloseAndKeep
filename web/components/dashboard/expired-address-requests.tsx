"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { labelForGiftId } from "@/lib/gift-catalog";

type ExpiredAddressRequest = {
  id: number;
  gift_id: string;
  recipient_name: string;
  recipient_email: string | null;
  status: string;
  payment_status: string;
  requested_at: string;
};

export function ExpiredAddressRequests() {
  const [orders, setOrders] = useState<ExpiredAddressRequest[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadOrders = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await apiFetch<ExpiredAddressRequest[]>(
        "/gift-orders/expired-address-requests",
        { errorMessage: "Unable to load expired address links." },
      );
      setOrders(data);
    } catch (loadError) {
      const message =
        loadError instanceof Error
          ? loadError.message
          : "Unable to load expired address links.";
      setError(message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadOrders();
  }, [loadOrders]);

  if (loading && orders.length === 0 && !error) {
    return null;
  }
  if (!loading && orders.length === 0 && !error) {
    return null;
  }

  return (
    <section className="mt-8 rounded-2xl border border-amber-200/80 bg-amber-50/70 p-6 shadow-sm">
      <h2 className="font-display text-xl text-espresso">Expired address links</h2>
      <p className="mt-2 text-sm text-stone-600">
        These links expired before we got a shipping address. The gifts were canceled and you
        weren&apos;t charged.
      </p>

      {error ? (
        <div className="mt-4 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}
        </div>
      ) : null}
      {orders.length > 0 ? (
        <ul className="mt-4 divide-y divide-amber-200/80">
          {orders.map((order) => (
            <li
              key={order.id}
              className="py-3 first:pt-0 last:pb-0"
            >
              <div>
                <Link
                  href={`/orders/${order.id}`}
                  className="font-medium text-espresso hover:underline"
                >
                  {order.recipient_name}
                </Link>
                <p className="text-xs text-stone-500">
                  {labelForGiftId(order.gift_id)}
                  {order.recipient_email ? ` · ${order.recipient_email}` : ""}
                  {` · ${new Date(order.requested_at).toLocaleDateString()}`}
                </p>
              </div>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
