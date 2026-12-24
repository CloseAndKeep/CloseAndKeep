"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "next/navigation";
import { ExpiredAddressRequests } from "@/components/dashboard/expired-address-requests";
import {
  CheckoutCanceledNotice,
  ORDERS_CONFIRMING_MESSAGE,
  PaymentStateBadge,
  type PaymentState,
} from "@/components/orders/checkout-notices";
import { PageHeader } from "@/components/ui/page-header";
import { apiFetch } from "@/lib/api";
import { fulfillReturningCheckout } from "@/lib/checkout-return";
import { labelForGiftId } from "@/lib/gift-catalog";

type GiftOrder = {
  id: number;
  prospect_id: number;
  gift_id: string;
  recipient_name: string;
  shipping_address: string;
  note: string;
  status: string;
  payment_state: PaymentState;
  requested_at: string;
};

type Prospect = {
  id: number;
  name: string;
  email: string;
};

export default function OrdersPage() {
  const searchParams = useSearchParams();
  const paymentNotice = searchParams.get("payment");
  const checkoutSessionId = searchParams.get("session_id");
  // Whether the Checkout the seller returned from charged for orders or only saved the card.
  const [checkoutCharged, setCheckoutCharged] = useState<boolean | null>(null);
  const [orders, setOrders] = useState<GiftOrder[]>([]);
  const [prospects, setProspects] = useState<Prospect[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<string>("all");

  useEffect(() => {
    let active = true;

    async function loadData() {
      setLoading(true);
      setError(null);
      try {
        if (paymentNotice === "success" && checkoutSessionId) {
          const charged = await fulfillReturningCheckout(checkoutSessionId);
          if (!active) return;
          setCheckoutCharged(charged);
        }
        const [ordersData, prospectsData] = await Promise.all([
          apiFetch<GiftOrder[]>("/gift-orders", { errorMessage: "Unable to load orders." }),
          apiFetch<Prospect[]>("/prospects", { errorMessage: "Unable to load prospects." }),
        ]);
        if (!active) return;
        setOrders(ordersData);
        setProspects(prospectsData);
      } catch (loadError) {
        if (!active) return;
        setError(loadError instanceof Error ? loadError.message : "Unable to load orders.");
      }
      setLoading(false);
    }

    void loadData();
    return () => {
      active = false;
    };
  }, [paymentNotice, checkoutSessionId]);

  const prospectMap = useMemo(
    () => new Map(prospects.map((prospect) => [prospect.id, prospect])),
    [prospects],
  );
  const statuses = useMemo(
    () => Array.from(new Set(orders.map((order) => order.status))),
    [orders],
  );
  const filteredOrders = useMemo(
    () =>
      statusFilter === "all"
        ? orders
        : orders.filter((order) => order.status === statusFilter),
    [orders, statusFilter],
  );

  return (
    <>
      <PageHeader
        title="Gift orders"
        description="Orders you've submitted — payment, shipping, and status in one place."
        action={
          <div className="flex flex-wrap gap-2">
            <Link
              href="/orders/import"
              className="rounded-full border border-stone-200 bg-white px-4 py-2 text-sm font-medium text-espresso shadow-sm hover:bg-stone-50"
            >
              Import CSV
            </Link>
            <Link
              href="/orders/new"
              className="rounded-full bg-wood px-4 py-2 text-sm font-medium text-white shadow-sm hover:bg-wood-dark"
            >
              New cookie order
            </Link>
          </div>
        }
      />

      {paymentNotice === "success" && !loading ? (
        <p className="mb-4 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800">
          {checkoutCharged === false
            ? "Card saved. We will charge it when each recipient sends their address."
            : "Payment received."}
        </p>
      ) : null}
      {paymentNotice === "cancel" ? <CheckoutCanceledNotice /> : null}
      {paymentNotice === "confirming" ? (
        <p className="mb-4 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          {ORDERS_CONFIRMING_MESSAGE}
        </p>
      ) : null}
      {error ? (
        <div className="mb-4 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}
        </div>
      ) : null}

      <div className="mb-6">
        <ExpiredAddressRequests />
      </div>

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => setStatusFilter("all")}
          className={`rounded-full px-3 py-1 text-xs font-medium ${
            statusFilter === "all"
              ? "bg-wood/20 text-wood-dark"
              : "bg-stone-100 text-stone-700 hover:bg-stone-200"
          }`}
        >
          All ({orders.length})
        </button>
        {statuses.map((status) => {
          const count = orders.filter((order) => order.status === status).length;
          return (
            <button
              key={status}
              type="button"
              onClick={() => setStatusFilter(status)}
              className={`rounded-full px-3 py-1 text-xs font-medium capitalize ${
                statusFilter === status
                  ? "bg-wood/20 text-wood-dark"
                  : "bg-stone-100 text-stone-700 hover:bg-stone-200"
              }`}
            >
              {status} ({count})
            </button>
          );
        })}
      </div>

      <div className="overflow-x-auto rounded-2xl border border-stone-200/90 bg-white/90 shadow-sm">
        <table className="w-full min-w-[36rem] text-left text-sm">
          <thead className="border-b border-stone-200 bg-stone-50/80 text-xs font-semibold uppercase tracking-wide text-stone-500">
            <tr>
              <th className="px-4 py-3">Requested</th>
              <th className="px-4 py-3">Prospect</th>
              <th className="px-4 py-3 hidden sm:table-cell">Cookies</th>
              <th className="px-4 py-3 hidden md:table-cell">Recipient</th>
              <th className="px-4 py-3">Payment</th>
              <th className="px-4 py-3">Status</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-stone-100">
            {loading ? (
              <tr>
                <td colSpan={6} className="px-4 py-3 text-stone-500">
                  Loading orders...
                </td>
              </tr>
            ) : null}
            {!loading && filteredOrders.length === 0 ? (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center">
                  {orders.length === 0 ? (
                    <>
                      <p className="font-medium text-espresso">No orders yet</p>
                      <p className="mt-1 text-sm text-stone-500">
                        Send cookies after a pitch. Your first checkout saves your card for
                        later orders.
                      </p>
                      <Link
                        href="/orders/new"
                        className="mt-4 inline-flex rounded-full bg-wood px-4 py-2 text-sm font-medium text-white shadow-sm hover:bg-wood-dark"
                      >
                        Create your first order
                      </Link>
                    </>
                  ) : (
                    <p className="text-stone-500">No orders match this status filter.</p>
                  )}
                </td>
              </tr>
            ) : null}
            {filteredOrders.map((order) => {
              const prospect = prospectMap.get(order.prospect_id);
              return (
                <tr key={order.id} className="hover:bg-cream/40">
                  <td className="px-4 py-3 text-stone-600">
                    <Link href={`/orders/${order.id}`} className="hover:underline">
                      {new Date(order.requested_at).toLocaleDateString()}
                    </Link>
                  </td>
                  <td className="px-4 py-3">
                    <div className="font-medium text-espresso">
                      <Link href={`/orders/${order.id}`} className="hover:underline">
                        {prospect?.name ?? "Unknown prospect"}
                      </Link>
                    </div>
                    <div className="text-xs text-stone-500">{prospect?.email ?? ""}</div>
                  </td>
                  <td className="px-4 py-3 text-stone-600 hidden sm:table-cell">
                    {labelForGiftId(order.gift_id)}
                  </td>
                  <td className="px-4 py-3 text-stone-600 hidden md:table-cell">{order.recipient_name}</td>
                  <td className="px-4 py-3">
                    <PaymentStateBadge state={order.payment_state} />
                  </td>
                  <td className="px-4 py-3">
                    <span className="rounded-full bg-stone-100 px-2.5 py-0.5 text-xs font-medium text-stone-700 capitalize">
                      {order.status.replace("_", " ")}
                    </span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}
