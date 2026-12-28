"use client";

import Link from "next/link";
import { Suspense, useEffect, useMemo, useState } from "react";
import { ExpiredAddressRequests } from "@/components/dashboard/expired-address-requests";
import { NewOrderLink } from "@/components/orders/new-order-link";
import { OrderPlacedNotice } from "@/components/orders/order-placed";
import { PageHeader } from "@/components/ui/page-header";
import { apiFetch } from "@/lib/api";
import { labelForGiftId } from "@/lib/gift-catalog";
import { formatGiftPrice, formatMoney, useGiftPrices } from "@/lib/gifts";
import { orderStatusLabel } from "@/lib/order-status";

type GiftOrder = {
  id: number;
  prospect_id: number;
  gift_id: string;
  recipient_name: string;
  shipping_address: string;
  note: string;
  status: string;
  price_cents: number | null;
  requested_at: string;
  review_url: string | null;
};

type Prospect = {
  id: number;
  name: string;
  email: string;
};

export default function OrdersPage() {
  const [orders, setOrders] = useState<GiftOrder[]>([]);
  const [prospects, setProspects] = useState<Prospect[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const { byId: priceById } = useGiftPrices();

  // The price is locked when the order is placed; until then it's today's price.
  // Orders from before we saved prices have none.
  function amountLabel(order: GiftOrder): string {
    if (order.price_cents != null) return formatMoney(order.price_cents);
    const today = order.status === "draft" ? formatGiftPrice(priceById.get(order.gift_id)) : null;
    return today ?? "—";
  }

  useEffect(() => {
    async function loadData() {
      setLoading(true);
      setError(null);
      try {
        const [ordersData, prospectsData] = await Promise.all([
          apiFetch<GiftOrder[]>("/gift-orders", { errorMessage: "Unable to load orders." }),
          apiFetch<Prospect[]>("/prospects", { errorMessage: "Unable to load prospects." }),
        ]);
        setOrders(ordersData);
        setProspects(prospectsData);
      } catch (loadError) {
        const message =
          loadError instanceof Error ? loadError.message : "Unable to load orders.";
        setError(message);
      } finally {
        setLoading(false);
      }
    }

    void loadData();
  }, []);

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
            <NewOrderLink
              className="rounded-full bg-wood px-4 py-2 text-sm font-medium text-white shadow-sm hover:bg-wood-dark"
            >
              New cookie order
            </NewOrderLink>
          </div>
        }
      />

      {/* Reading the address bar needs a Suspense boundary on a prerendered page. */}
      <Suspense>
        <OrderPlacedNotice />
      </Suspense>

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
              className={`rounded-full px-3 py-1 text-xs font-medium ${
                statusFilter === status
                  ? "bg-wood/20 text-wood-dark"
                  : "bg-stone-100 text-stone-700 hover:bg-stone-200"
              }`}
            >
              {orderStatusLabel(status)} ({count})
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
              <th className="px-4 py-3">Amount</th>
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
                        Send cookies after a pitch.
                      </p>
                      <NewOrderLink
                        className="mt-4 inline-flex rounded-full bg-wood px-4 py-2 text-sm font-medium text-white shadow-sm hover:bg-wood-dark"
                      >
                        Create your first order
                      </NewOrderLink>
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
                  <td className="px-4 py-3 text-stone-600">{amountLabel(order)}</td>
                  <td className="px-4 py-3">
                    <span className="rounded-full bg-stone-100 px-2.5 py-0.5 text-xs font-medium text-stone-700">
                      {orderStatusLabel(order.status)}
                    </span>
                    {order.review_url ? (
                      <a
                        href={order.review_url}
                        className="ml-2 text-xs font-medium text-wood-dark hover:underline"
                      >
                        Review
                      </a>
                    ) : null}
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
