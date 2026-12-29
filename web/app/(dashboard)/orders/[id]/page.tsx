"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { useParams } from "next/navigation";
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
  shipping_address: string | null;
  recipient_email?: string | null;
  redeem_code?: string | null;
  note: string;
  status: string;
  payment_status: string;
  tracking_number: string | null;
  requested_at: string;
  address_requested?: boolean;
  address_link_open_count?: number;
  address_link_first_opened_at?: string | null;
  address_link_last_opened_at?: string | null;
  address_submitted_at?: string | null;
  address_declined_at?: string | null;
  price_cents: number | null;
  card_label: string | null;
  paid_at: string | null;
  review_url: string | null;
};

type Prospect = {
  id: number;
  name: string;
  email: string;
};

export default function OrderDetailPage() {
  const params = useParams<{ id: string }>();
  const [order, setOrder] = useState<GiftOrder | null>(null);
  const [prospect, setProspect] = useState<Prospect | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const { byId: priceById } = useGiftPrices();

  const loadOrder = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const orderData = await apiFetch<GiftOrder>(`/gift-orders/${params.id}`, {
        errorMessage: "Unable to load order.",
      });
      setOrder(orderData);

      try {
        const prospectData = await apiFetch<Prospect>(`/prospects/${orderData.prospect_id}`, {
          errorMessage: "Unable to load prospect.",
        });
        setProspect(prospectData);
      } catch {
        // Prospect details are optional on the order page.
      }
    } catch (loadError) {
      const message =
        loadError instanceof Error ? loadError.message : "Unable to load order.";
      setError(message);
    } finally {
      setLoading(false);
    }
  }, [params.id]);

  useEffect(() => {
    if (params.id) {
      void loadOrder();
    }
  }, [params.id, loadOrder]);

  if (loading) {
    return <p className="text-sm text-stone-500">Loading order...</p>;
  }

  if (error && !order) {
    return (
      <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
        {error}
      </div>
    );
  }

  if (!order) {
    return (
      <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
        Order not found.
      </div>
    );
  }

  // The price is locked when the order is placed; until then it's today's price.
  const priceLabel =
    order.price_cents != null
      ? formatMoney(order.price_cents)
      : formatGiftPrice(priceById.get(order.gift_id));
  const awaitingAddress = order.status === "no_address";

  return (
    <>
      <PageHeader
        title={`Order #${order.id}`}
        description={`Created ${new Date(order.requested_at).toLocaleString()}`}
      />

      <OrderPlacedNotice />

      {error ? (
        <p className="mb-4 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {error}
        </p>
      ) : null}

      {order.review_url ? (
        <div className="mb-6 rounded-2xl border border-amber-200/90 bg-amber-50/60 p-6">
          <h2 className="font-medium text-espresso">
            {order.status === "draft" ? "This order isn't placed yet" : "This order needs a card"}
          </h2>
          <p className="mt-2 text-sm text-stone-600">
            {order.status === "draft"
              ? "Check the gift and the total, then place the order."
              : "We couldn't charge your card, so we haven't sent the gift."}
          </p>
          <a
            href={order.review_url}
            className="mt-4 inline-flex rounded-full bg-wood px-5 py-2.5 text-sm font-medium text-white shadow-sm hover:bg-wood-dark"
          >
            {order.status === "draft" ? "Review order" : "Fix it"}
          </a>
        </div>
      ) : null}

      {awaitingAddress ? (
        <div className="mb-6 rounded-2xl border border-orange-200/90 bg-orange-50/60 p-6">
          <h2 className="font-medium text-espresso">Waiting for shipping address</h2>
          <p className="mt-2 text-sm text-stone-600">
            {order.recipient_email
              ? "We emailed the recipient to enter their address."
              : "Share the code below with the recipient so they can enter their address."}
          </p>
          {order.recipient_email ? (
            <p className="mt-2 text-sm text-stone-600">
              Sent to: <span className="font-medium text-espresso">{order.recipient_email}</span>
            </p>
          ) : null}
          {order.redeem_code ? (
            <p className="mt-2 text-sm text-stone-600">
              {order.recipient_email ? "Didn’t get the email? Go to " : "They can go to "}
              <Link href="/redeem" className="font-medium text-wood-dark hover:underline">
                CloseAndKeep.com/redeem
              </Link>{" "}
              and enter code{" "}
              <span className="font-mono font-semibold text-espresso">{order.redeem_code}</span>.
            </p>
          ) : null}
        </div>
      ) : null}

      <div className="grid gap-6 md:grid-cols-2">
        <section className="rounded-2xl border border-stone-200/90 bg-white/90 p-6 shadow-sm">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-stone-500">
            Prospect
          </h2>
          <p className="mt-2 font-medium text-espresso">{prospect?.name ?? "Unknown prospect"}</p>
          <p className="text-stone-600">{prospect?.email ?? ""}</p>
        </section>

        <section className="rounded-2xl border border-stone-200/90 bg-white/90 p-6 shadow-sm">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-stone-500">
            Status
          </h2>
          <p className="mt-2 flex flex-wrap gap-2">
            <span className="rounded-full bg-stone-100 px-2.5 py-0.5 text-xs font-medium text-stone-700">
              {orderStatusLabel(order.status)}
            </span>
            <span
              className={`rounded-full px-2.5 py-0.5 text-xs font-medium capitalize ${
                order.payment_status === "paid"
                  ? "bg-emerald-100 text-emerald-800"
                  : "bg-amber-100 text-amber-900"
              }`}
            >
              Payment: {order.payment_status}
            </span>
          </p>
          <p className="mt-4 text-sm text-stone-600">Cookies: {labelForGiftId(order.gift_id)}</p>
          {priceLabel ? (
            <p className="mt-1 text-sm text-stone-600">
              {order.paid_at && order.price_cents != null
                ? `Charged ${priceLabel} to ${order.card_label ?? "your card"} on ${new Date(order.paid_at).toLocaleDateString()}. Your statement shows ORDER ${order.id}.`
                : `Price: ${priceLabel}`}
            </p>
          ) : null}
          {order.card_label && !order.paid_at ? (
            <p className="mt-1 text-sm text-stone-600">Card: {order.card_label}</p>
          ) : null}
          <p className="mt-1 text-sm text-stone-600">Recipient: {order.recipient_name}</p>
          {order.tracking_number ? (
            <p className="mt-1 text-sm text-stone-600">
              Tracking: <span className="font-medium text-espresso">{order.tracking_number}</span>
            </p>
          ) : null}
        </section>
      </div>

      {order.address_requested ? (
        <section className="mt-6 rounded-2xl border border-stone-200/90 bg-white/90 p-6 shadow-sm">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-stone-500">
            Address link
          </h2>
          <p className="mt-2 text-sm text-stone-700">
            Opened {order.address_link_open_count ?? 0} time
            {(order.address_link_open_count ?? 0) === 1 ? "" : "s"}.
          </p>
          {order.address_link_first_opened_at ? (
            <p className="mt-1 text-sm text-stone-600">
              First opened {new Date(order.address_link_first_opened_at).toLocaleString()}
            </p>
          ) : (
            <p className="mt-1 text-sm text-stone-500">The address page has not been opened yet.</p>
          )}
          {order.address_link_last_opened_at &&
          order.address_link_last_opened_at !== order.address_link_first_opened_at ? (
            <p className="mt-1 text-sm text-stone-600">
              Last opened {new Date(order.address_link_last_opened_at).toLocaleString()}
            </p>
          ) : null}
          {order.address_submitted_at ? (
            <p className="mt-1 text-sm text-stone-600">
              Address submitted {new Date(order.address_submitted_at).toLocaleString()}
            </p>
          ) : null}
          {order.address_declined_at ? (
            <p className="mt-1 text-sm text-stone-600">
              Gift declined {new Date(order.address_declined_at).toLocaleString()}
            </p>
          ) : null}
        </section>
      ) : null}

      <section className="mt-6 rounded-2xl border border-stone-200/90 bg-white/90 p-6 shadow-sm">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-stone-500">
          Shipping address
        </h2>
        {order.shipping_address ? (
          <p className="mt-2 whitespace-pre-line text-sm text-stone-700">{order.shipping_address}</p>
        ) : (
          <p className="mt-2 text-sm text-stone-500">Not submitted yet.</p>
        )}
      </section>

      <section className="mt-6 rounded-2xl border border-stone-200/90 bg-white/90 p-6 shadow-sm">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-stone-500">
          Note on gift
        </h2>
        <p className="mt-2 whitespace-pre-line text-sm text-stone-700">{order.note}</p>
      </section>

      <p className="mt-8 text-sm text-stone-500">
        <Link href="/orders" className="text-wood-dark hover:underline">
          ← Back to orders
        </Link>
      </p>
    </>
  );
}
