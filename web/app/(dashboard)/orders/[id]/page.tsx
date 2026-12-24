"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { useParams, useSearchParams } from "next/navigation";
import {
  CARD_DECLINED_MESSAGE,
  CHARGED_TO_CARD_MESSAGE,
  CHARGE_WHEN_ADDRESS_ARRIVES_MESSAGE,
  CHECKOUT_WHEN_ADDRESS_ARRIVES_MESSAGE,
  CONFIRMING_PAYMENT_MESSAGE,
  ORDER_NOT_PLACED_MESSAGE,
  PaymentStateBadge,
  type PaymentState,
} from "@/components/orders/checkout-notices";
import { PageHeader } from "@/components/ui/page-header";
import { Button } from "@/components/ui/button";
import { ApiError, apiFetch } from "@/lib/api";
import { labelForGiftId } from "@/lib/gift-catalog";
import { formatGiftPrice, useGiftPrices } from "@/lib/gifts";
import { useReloadOnPageRestore } from "@/lib/page-restore";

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
  tracking_number: string | null;
  requested_at: string;
  address_requested?: boolean;
  address_link_open_count?: number;
  address_link_first_opened_at?: string | null;
  address_link_last_opened_at?: string | null;
  address_submitted_at?: string | null;
  address_declined_at?: string | null;
  payment_state: PaymentState;
};

// How often the page checks whether Stripe has confirmed a saved-card charge: every 5 seconds,
// then every 30 after 2 minutes, since an unsent charge can stay confirming for about 10 minutes.
const CONFIRMING_POLL_MS = 5000;
const CONFIRMING_SLOW_POLL_MS = 30000;
const CONFIRMING_SLOW_AFTER_MS = 120000;

type Prospect = {
  id: number;
  name: string;
  email: string;
};

export default function OrderDetailPage() {
  const params = useParams<{ id: string }>();
  const searchParams = useSearchParams();
  // The order form sends the seller here after charging the card on file.
  const justCharged = searchParams.get("payment") === "charged";
  const [order, setOrder] = useState<GiftOrder | null>(null);
  const [prospect, setProspect] = useState<Prospect | null>(null);
  const [loading, setLoading] = useState(true);
  const [payLoading, setPayLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Which line the waiting panel shows; /auth/me reads it without calling Stripe.
  const [hasSavedCard, setHasSavedCard] = useState<boolean | null>(null);
  const { byId: priceById } = useGiftPrices();
  useReloadOnPageRestore();

  useEffect(() => {
    let active = true;
    apiFetch<{ has_saved_card: boolean }>("/auth/me", { errorMessage: "Unable to load your profile." })
      .then((me) => {
        if (active) setHasSavedCard(me.has_saved_card);
      })
      .catch(() => {
        // Without it the waiting panel leaves out the line about payment.
      });
    return () => {
      active = false;
    };
  }, []);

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

  const orderId = order?.id;
  const paymentState = order?.payment_state;
  useEffect(() => {
    if (paymentState !== "confirming") return;
    const startedAt = Date.now();
    let timer: number | undefined;
    let active = true;
    // Checks only while the tab is visible; showing it again resumes them.
    function scheduleCheck() {
      window.clearTimeout(timer);
      if (document.hidden) return;
      const delay =
        Date.now() - startedAt < CONFIRMING_SLOW_AFTER_MS
          ? CONFIRMING_POLL_MS
          : CONFIRMING_SLOW_POLL_MS;
      timer = window.setTimeout(async () => {
        try {
          const next = await apiFetch<GiftOrder>(`/gift-orders/${orderId}`, {
            errorMessage: "Unable to load order.",
          });
          if (!active) return;
          setOrder(next);
          // The state moved on, so an earlier "we're confirming" error no longer applies.
          if (next.payment_state !== paymentState) setError(null);
        } catch {
          // Keep showing the last state; the next check tries again.
        }
        if (active) scheduleCheck();
      }, delay);
    }
    scheduleCheck();
    document.addEventListener("visibilitychange", scheduleCheck);
    return () => {
      active = false;
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", scheduleCheck);
    };
  }, [orderId, paymentState]);

  async function completePayment() {
    if (!order) return;
    setPayLoading(true);
    setError(null);
    try {
      const data = await apiFetch<{ checkout_url: string | null }>(
        `/gift-orders/${order.id}/checkout`,
        { method: "POST", errorMessage: "Unable to start checkout." },
      );
      if (data.checkout_url) {
        window.location.href = data.checkout_url;
        return;
      }
      // Charged to the card on file, or the recipient was emailed for an address.
      setPayLoading(false);
      await loadOrder();
    } catch (payError) {
      const message =
        payError instanceof Error ? payError.message : "Unable to start checkout.";
      setPayLoading(false);
      if (payError instanceof ApiError && (payError.status === 400 || payError.status === 409)) {
        // Already paid, or a charge is being confirmed: show the order's current state too.
        await loadOrder();
      }
      setError(message);
    }
  }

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

  const priceLabel = formatGiftPrice(priceById.get(order.gift_id));
  const needsCheckout =
    order.payment_state === "needs_checkout" || order.payment_state === "declined";

  return (
    <>
      <PageHeader
        title={`Order #${order.id}`}
        description={`Submitted ${new Date(order.requested_at).toLocaleString()}`}
      />

      {justCharged && order.payment_state === "paid" ? (
        <p className="mb-4 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800">
          {CHARGED_TO_CARD_MESSAGE}
        </p>
      ) : null}
      {order.payment_state === "confirming" ? (
        <p className="mb-4 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          {CONFIRMING_PAYMENT_MESSAGE}
        </p>
      ) : null}
      {error ? (
        <p className="mb-4 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {error}
        </p>
      ) : null}

      {needsCheckout ? (
        <div className="mb-6 rounded-2xl border border-amber-200/90 bg-amber-50/60 p-6">
          <h2 className="font-medium text-espresso">Payment required</h2>
          <p className="mt-2 text-sm text-stone-600">
            {order.payment_state === "declined" ? CARD_DECLINED_MESSAGE : ORDER_NOT_PLACED_MESSAGE}
          </p>
          {order.status === "no_address" ? (
            <p className="mt-2 text-sm text-stone-600">
              {order.recipient_email
                ? "After checkout, we will email the recipient for their address."
                : "After checkout, you will get a redeem code to share with the recipient."}
            </p>
          ) : null}
          <Button
            type="button"
            variant="primary"
            className="mt-4"
            disabled={payLoading}
            onClick={completePayment}
          >
            {payLoading ? "Submitting..." : "Complete checkout"}
          </Button>
        </div>
      ) : null}

      {order.payment_state === "awaiting_address" ? (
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
          {hasSavedCard !== null ? (
            <p className="mt-2 text-sm text-stone-600">
              {hasSavedCard
                ? CHARGE_WHEN_ADDRESS_ARRIVES_MESSAGE
                : CHECKOUT_WHEN_ADDRESS_ARRIVES_MESSAGE}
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
            <span className="rounded-full bg-stone-100 px-2.5 py-0.5 text-xs font-medium text-stone-700 capitalize">
              {order.status.replace("_", " ")}
            </span>
            <PaymentStateBadge state={order.payment_state} />
          </p>
          <p className="mt-4 text-sm text-stone-600">Cookies: {labelForGiftId(order.gift_id)}</p>
          {priceLabel ? (
            <p className="mt-1 text-xs text-stone-500">Order total: {priceLabel}</p>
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
