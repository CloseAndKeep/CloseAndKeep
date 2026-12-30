"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { Badge } from "@/components/admin/badge";
import { EditOrderForm } from "@/components/admin/edit-order-form";
import { NextStep } from "@/components/admin/next-step";
import { OrderStatusForm } from "@/components/admin/order-status-form";
import { PageHeader } from "@/components/ui/page-header";
import { deliveryBadge, paymentBadge, type AdminOrder } from "@/lib/admin-orders";
import { apiFetch } from "@/lib/api";
import { labelForGiftId } from "@/lib/gift-catalog";
import { formatMoney } from "@/lib/gifts";

const CARD = "rounded-2xl border border-stone-200/90 bg-white/90 p-6 shadow-sm";
const HEADING = "text-sm font-semibold uppercase tracking-wide text-stone-500";

function when(date: string): string {
  return new Date(date).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

export default function AdminOrderPage() {
  const { id } = useParams<{ id: string }>();
  const [order, setOrder] = useState<AdminOrder | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiFetch<AdminOrder>(`/admin/gift-orders/${id}`, { errorMessage: "Unable to load order." })
      .then(setOrder)
      .catch((loadError: Error) => setError(loadError.message));
  }, [id]);

  if (error) {
    return (
      <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
        {error}
      </div>
    );
  }
  if (!order) return <p className="text-sm text-stone-500">Loading order...</p>;

  return (
    <>
      <p className="mb-4 text-sm">
        <Link href="/admin" className="text-wood-dark hover:underline">
          ← Back to orders
        </Link>
      </p>
      <PageHeader
        title={`Order #${order.id}`}
        description={
          order.placed_at ? `Placed ${when(order.placed_at)}` : `Created ${when(order.requested_at)}`
        }
        action={
          <div className="flex gap-2">
            <Badge {...paymentBadge(order)} />
            <Badge {...deliveryBadge(order.status)} />
          </div>
        }
      />

      <NextStep order={order} onChange={setOrder} />

      <div className="grid gap-6 md:grid-cols-2">
        <SendTo order={order} />
        <div className="space-y-6">
          <section className={CARD}>
            <h2 className={HEADING}>Ordered by</h2>
            <p className="mt-2 font-medium text-espresso">
              {order.owner_name?.trim() || order.owner_email}
            </p>
            {order.owner_name?.trim() ? (
              <p className="text-sm text-stone-600">{order.owner_email}</p>
            ) : null}
            <p className="text-sm text-stone-600">{order.owner_company}</p>
          </section>
          <Payment order={order} />
          {order.address_requested ? <AddressLink order={order} /> : null}
        </div>
      </div>

      <OrderStatusForm order={order} onChange={setOrder} />
      <EditOrderForm order={order} onChange={setOrder} />
    </>
  );
}

/** What to type into the bakery order. */
function SendTo({ order }: { order: AdminOrder }) {
  const isSamePerson =
    order.prospect_name === order.recipient_name &&
    (!order.recipient_email || order.prospect_email === order.recipient_email);
  return (
    <section className={CARD}>
      <h2 className={HEADING}>Send to</h2>
      <p className="mt-2 font-medium text-espresso">{order.recipient_name}</p>
      <p className="whitespace-pre-line text-sm text-stone-700">
        {order.shipping_address ?? "No address yet"}
      </p>
      <p className="mt-2 text-sm text-stone-600">{order.recipient_email}</p>
      {isSamePerson ? null : (
        <p className="mt-2 text-sm text-stone-600">
          Prospect: {order.prospect_name} ({order.prospect_email})
        </p>
      )}
      <h3 className={`${HEADING} mt-5`}>Gift</h3>
      <p className="mt-2 text-sm text-stone-700">{labelForGiftId(order.gift_id)}</p>
      <h3 className={`${HEADING} mt-5`}>Note on gift</h3>
      <p className="mt-2 whitespace-pre-line text-sm text-stone-700">{order.note}</p>
      {order.tracking_number ? (
        <>
          <h3 className={`${HEADING} mt-5`}>Tracking number</h3>
          <p className="mt-2 text-sm text-stone-700">{order.tracking_number}</p>
        </>
      ) : null}
    </section>
  );
}

function Payment({ order }: { order: AdminOrder }) {
  return (
    <section className={CARD}>
      <h2 className={HEADING}>Payment</h2>
      <p className="mt-2 font-medium text-espresso">
        {order.price_cents != null ? formatMoney(order.price_cents) : "No price yet"}
      </p>
      {order.promo_code ? (
        <p className="text-sm text-stone-600">
          {order.discount_percentage}% off with promo code {order.promo_code}
        </p>
      ) : null}
      <p className="text-sm text-stone-600">
        {paymentBadge(order).label}
        {order.paid_at ? ` ${when(order.paid_at)}` : ""}
        {order.refunded ? ", then refunded" : ""}
      </p>
      <p className="text-sm text-stone-600">{order.card_label}</p>
    </section>
  );
}

function AddressLink({ order }: { order: AdminOrder }) {
  const facts = [
    ["First opened", order.address_link_first_opened_at],
    ["Last opened", order.address_link_last_opened_at],
    ["Address sent", order.address_submitted_at],
    ["Gift declined", order.address_declined_at],
  ];
  return (
    <section className={CARD}>
      <h2 className={HEADING}>Address link</h2>
      <p className="mt-2 text-sm text-stone-700">
        Opened {order.address_link_open_count} time{order.address_link_open_count === 1 ? "" : "s"}
      </p>
      {facts.map(([label, date]) =>
        date ? (
          <p key={label} className="text-sm text-stone-600">
            {label} {when(date)}
          </p>
        ) : null,
      )}
    </section>
  );
}
