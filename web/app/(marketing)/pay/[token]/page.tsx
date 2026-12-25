"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";

type PayLink = {
  checkout_url: string | null;
  payment_state: string;
};

/** Shown when there is nothing to pay, by payment_state. */
const NOTHING_TO_PAY: Record<string, string> = {
  paid: "This order is paid. There's nothing else to do.",
  canceled: "This order was canceled, so there's nothing to pay.",
  confirming: "We're confirming your payment. You don't need to pay again.",
  awaiting_address: "There's nothing to pay yet. We're waiting for the recipient's address.",
};

/** The link in emails and AI chats. Sends the seller to Stripe Checkout for their order. */
export default function PayPage() {
  const { token } = useParams<{ token: string }>();
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const openCheckout = useCallback(async () => {
    setError(null);
    try {
      const link = await apiFetch<PayLink>(`/public/pay/${token}`, {
        method: "POST",
        credentials: "omit",
        errorMessage: "Unable to open checkout. Try again shortly.",
      });
      if (link.checkout_url) {
        // replace, so Back from Stripe doesn't land here and redirect again.
        window.location.replace(link.checkout_url);
        return;
      }
      setMessage(NOTHING_TO_PAY[link.payment_state] ?? "There's nothing to pay for this order.");
    } catch (openError) {
      setError(
        openError instanceof Error
          ? openError.message
          : "Unable to open checkout. Try again shortly.",
      );
    }
  }, [token]);

  // React strict mode runs effects twice in development.
  const started = useRef(false);
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    void openCheckout();
  }, [openCheckout]);

  return (
    <div className="mx-auto max-w-lg px-4 py-12 sm:px-6">
      <h1 className="font-display text-3xl text-espresso">Checkout</h1>
      {error ? (
        <>
          <p className="mt-2 text-sm text-red-700" role="alert">
            {error}
          </p>
          <Button className="mt-6" onClick={() => void openCheckout()}>
            Try again
          </Button>
        </>
      ) : (
        <p className="mt-2 text-sm text-stone-600" role="status">
          {message ?? "Opening Stripe's secure checkout…"}
        </p>
      )}
      {message || error ? (
        <p className="mt-6 text-sm">
          <Link href="/orders" className="text-wood underline">
            View your orders
          </Link>
        </p>
      ) : null}
    </div>
  );
}
