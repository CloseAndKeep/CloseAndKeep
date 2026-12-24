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
  const [resendingId, setResendingId] = useState<number | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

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

  async function resend(orderId: number) {
    setResendingId(orderId);
    setNotice(null);
    setError(null);
    try {
      const result = await apiFetch<ExpiredAddressRequest>(
        `/gift-orders/${orderId}/resend-address`,
        {
          method: "POST",
          errorMessage: "Unable to resend the address request.",
        },
      );
      setNotice(`New shipping link sent to ${result.recipient_name}.`);
      await loadOrders();
    } catch (resendError) {
      const message =
        resendError instanceof Error
          ? resendError.message
          : "Unable to resend the address request.";
      setError(message);
    } finally {
      setResendingId(null);
    }
  }

  if (loading && orders.length === 0 && !error) {
    return null;
  }
  if (!loading && orders.length === 0 && !error && !notice) {
    return null;
  }

  return (
    <section className="mt-8 rounded-2xl border border-amber-200/80 bg-amber-50/70 p-6 shadow-sm">
      <h2 className="font-display text-xl text-espresso">Expired address links</h2>
      <p className="mt-2 text-sm text-stone-600">
        These gifts never got a shipping address before the link expired. Resend
        sends a new link — you do not need to rebuild the order.
      </p>

      {error ? (
        <div className="mt-4 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}
        </div>
      ) : null}
      {notice ? (
        <div className="mt-4 rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">
          {notice}
        </div>
      ) : null}

      {orders.length > 0 ? (
        <ul className="mt-4 divide-y divide-amber-200/80">
          {orders.map((order) => (
            <li
              key={order.id}
              className="flex flex-wrap items-center justify-between gap-3 py-3 first:pt-0 last:pb-0"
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
              <button
                type="button"
                onClick={() => void resend(order.id)}
                disabled={resendingId === order.id}
                className="inline-flex items-center rounded-full bg-wood px-4 py-1.5 text-sm font-medium text-white shadow-sm hover:bg-wood-dark disabled:opacity-60"
              >
                {resendingId === order.id ? "Resending…" : "Resend"}
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
