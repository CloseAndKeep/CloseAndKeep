"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Badge } from "@/components/admin/badge";
import { useOrderActions } from "@/components/admin/use-order-actions";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/ui/page-header";
import { deliveryBadge, ORDER_TABS, paymentBadge, type AdminOrder } from "@/lib/admin-orders";
import { apiFetch } from "@/lib/api";

type Counts = Record<string, number>;

function countFor(statuses: string[], counts: Counts): number {
  const wanted = statuses.length ? statuses : Object.keys(counts);
  return wanted.reduce((total, status) => total + (counts[status] ?? 0), 0);
}

export default function AdminOrdersPage() {
  const [tab, setTab] = useState(ORDER_TABS[0]);
  const [search, setSearch] = useState("");
  const [orders, setOrders] = useState<AdminOrder[] | null>(null);
  const [counts, setCounts] = useState<Counts | null>(null);
  const [error, setError] = useState<string | null>(null);
  const searched = search.trim();

  const loadCounts = useCallback(() => {
    // The page still works without the numbers.
    apiFetch<Counts>("/admin/gift-orders/counts").then(setCounts, () => {});
  }, []);
  useEffect(loadCounts, [loadCounts]);

  useEffect(() => {
    let isCurrent = true;
    const query = new URLSearchParams(
      // A search looks at every order, whichever tab is open.
      searched ? { search: searched } : { status: tab.statuses.join(",") || "all" },
    );
    const timer = setTimeout(
      () => {
        apiFetch<AdminOrder[]>(`/admin/gift-orders?${query}`, {
          errorMessage: "Unable to load orders.",
        })
          .then((found) => {
            if (!isCurrent) return;
            setOrders(found);
            setError(null);
          })
          .catch((loadError: Error) => {
            if (isCurrent) setError(loadError.message);
          });
      },
      searched ? 250 : 0,
    );
    return () => {
      isCurrent = false;
      clearTimeout(timer);
    };
  }, [tab, searched]);

  /** Keep a changed order in the list, so the team sees what happened to it. */
  function showChanged(changed: AdminOrder) {
    setOrders(
      (current) => current?.map((order) => (order.id === changed.id ? changed : order)) ?? null,
    );
    loadCounts();
  }

  return (
    <>
      <PageHeader
        title="Orders"
        description="Charge the card, place the bakery order, then mark it ordered."
        action={
          <input
            type="search"
            aria-label="Search orders"
            placeholder="Search name, email, order #"
            className="field-input sm:w-72"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        }
      />

      <div className="mb-4 flex flex-wrap items-center gap-2">
        {ORDER_TABS.map((option) => (
          <button
            key={option.label}
            type="button"
            aria-pressed={!searched && option === tab}
            onClick={() => {
              setSearch("");
              if (option !== tab) setOrders(null);
              setTab(option);
            }}
            className={`rounded-full px-3 py-1 text-xs font-medium ${
              !searched && option === tab
                ? "bg-wood/20 text-wood-dark"
                : "bg-stone-100 text-stone-700 hover:bg-stone-200"
            }`}
          >
            {option.label}
            {counts ? ` (${countFor(option.statuses, counts)})` : ""}
          </button>
        ))}
      </div>

      {error ? (
        <div className="mb-4 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}
        </div>
      ) : null}

      <div className="overflow-x-auto rounded-2xl border border-stone-200/90 bg-white/90 shadow-sm">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-stone-200 bg-stone-50/80 text-xs font-semibold uppercase tracking-wide text-stone-500">
            <tr>
              <th className="px-2 py-3 sm:px-4">Order</th>
              <th className="px-2 py-3 sm:px-4">Recipient</th>
              <th className="hidden px-4 py-3 md:table-cell">Ordered by</th>
              <th className="hidden px-4 py-3 sm:table-cell">Payment</th>
              <th className="hidden px-4 py-3 sm:table-cell">Delivery</th>
              <th className="px-2 py-3 sm:px-4">Next step</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-stone-100">
            {orders?.length ? (
              orders.map((order) => (
                <OrderRow key={order.id} order={order} onChange={showChanged} />
              ))
            ) : (
              <tr>
                <td colSpan={6} className="px-2 py-3 text-stone-500 sm:px-4">
                  {orders ? "No orders here." : error ? "—" : "Loading orders..."}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </>
  );
}

function OrderRow({
  order,
  onChange,
}: {
  order: AdminOrder;
  onChange: (order: AdminOrder) => void;
}) {
  const actions = useOrderActions(order.id, onChange);
  return (
    <tr className="hover:bg-cream/40">
      <td className="px-2 py-3 sm:px-4">
        <Link
          href={`/admin/orders/${order.id}`}
          className="font-medium text-wood-dark hover:underline"
        >
          #{order.id}
        </Link>
        <div className="text-xs text-stone-500">
          {new Date(order.placed_at ?? order.requested_at).toLocaleDateString()}
        </div>
      </td>
      <td className="px-2 py-3 sm:px-4">
        <div className="text-espresso">{order.recipient_name}</div>
        <div className="text-xs text-stone-500">{order.shipping_company}</div>
        <div className="mt-1 flex flex-wrap gap-1 sm:hidden">
          <Badge {...paymentBadge(order)} />
          <Badge {...deliveryBadge(order.status)} />
        </div>
      </td>
      <td className="hidden px-4 py-3 md:table-cell">
        <div className="text-espresso">{order.owner_name?.trim() || order.owner_email}</div>
        <div className="text-xs text-stone-500">{order.owner_company}</div>
      </td>
      <td className="hidden px-4 py-3 sm:table-cell">
        <Badge {...paymentBadge(order)} />
      </td>
      <td className="hidden px-4 py-3 sm:table-cell">
        <Badge {...deliveryBadge(order.status)} />
      </td>
      <td className="px-2 py-3 text-stone-500 sm:px-4">
        {order.status === "ready" ? (
          <Button
            className="whitespace-nowrap px-3 py-1 sm:px-4"
            disabled={actions.working}
            onClick={actions.charge}
          >
            {order.payment_status === "charging" ? "Check again" : "Charge card"}
          </Button>
        ) : order.status === "queued" ? (
          <Button
            variant="secondary"
            className="whitespace-nowrap px-3 py-1 sm:px-4"
            disabled={actions.working}
            onClick={() => actions.setStatus("ordered")}
          >
            Mark ordered
          </Button>
        ) : (
          "—"
        )}
        {actions.error ? <p className="mt-1 text-xs text-rose-700">{actions.error}</p> : null}
      </td>
    </tr>
  );
}
