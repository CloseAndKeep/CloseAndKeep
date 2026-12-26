"use client";

import { Elements, PaymentElement, useElements, useStripe } from "@stripe/react-stripe-js";
import { loadStripe, type Stripe, type StripePaymentElementOptions } from "@stripe/stripe-js";
import { useCallback, useEffect, useRef, useState } from "react";
import { apiFetch } from "@/lib/api";

type CardSetup = {
  client_secret: string;
  publishable_key: string;
  save_card_agreement: string;
};

type OpenForm = CardSetup & { stripe: Promise<Stripe | null> };

/** True when the browser loaded this page itself, so the page's security policy applies. */
function isFullPageLoad(): boolean {
  const [load] = performance.getEntriesByType("navigation") as PerformanceNavigationTiming[];
  return (
    !load ||
    load.type === "reload" ||
    new URL(load.name).pathname === window.location.pathname
  );
}

/**
 * Opens Stripe's card form. Children show the fields with `<CardFields />` and
 * submit them with `useConfirmCard()`. Entering a card never charges it.
 */
export function CardForm({
  setupPath,
  children,
}: {
  setupPath: string;
  children: (saveCardAgreement: string) => React.ReactNode;
}) {
  const [form, setForm] = useState<OpenForm | null>(null);
  const [error, setError] = useState<string | null>(null);
  const opened = useRef(false);

  useEffect(() => {
    if (opened.current) return;
    opened.current = true;
    if (!isFullPageLoad()) {
      window.location.reload();
      return;
    }
    apiFetch<CardSetup>(setupPath, {
      method: "POST",
      errorMessage: "We couldn't open the card form. Please try again.",
    })
      .then((setup) => setForm({ ...setup, stripe: loadStripe(setup.publishable_key) }))
      .catch((openError: Error) => setError(openError.message));
  }, [setupPath]);

  if (error) {
    return <CardError message={error} />;
  }
  if (!form) {
    return <p className="text-sm text-stone-500">Loading the card form…</p>;
  }
  return (
    <Elements
      stripe={form.stripe}
      options={{
        clientSecret: form.client_secret,
        appearance: {
          variables: { colorPrimary: "#8B5E3C", borderRadius: "12px", fontFamily: "sans-serif" },
        },
      }}
    >
      {children(form.save_card_agreement)}
    </Elements>
  );
}

export function CardFields({ applePay }: Pick<StripePaymentElementOptions, "applePay">) {
  const [error, setError] = useState<string | null>(null);
  return (
    <>
      <PaymentElement
        options={{
          applePay,
          layout: { type: "accordion", defaultCollapsed: false },
          // We show our own wording for when the card is charged.
          terms: { card: "never", applePay: "never", googlePay: "never" },
        }}
        onLoadError={() =>
          setError("The card form didn't load. Turn off any ad blocker and reload the page.")
        }
      />
      {error ? <CardError message={error} /> : null}
    </>
  );
}

/** Submits the card to Stripe and returns the setup id our API needs. Throws what went wrong. */
export function useConfirmCard(): () => Promise<string> {
  const stripe = useStripe();
  const elements = useElements();
  // Stripe accepts a form once. If our own request fails after that, a retry reuses the card.
  const accepted = useRef<string | null>(null);

  return useCallback(async () => {
    if (accepted.current) return accepted.current;
    if (!stripe || !elements) throw new Error("The card form is still loading.");
    const { error, setupIntent } = await stripe.confirmSetup({
      elements,
      redirect: "if_required",
      confirmParams: { return_url: window.location.href },
    });
    if (error || !setupIntent) {
      throw new Error(error?.message ?? "Your card wasn't accepted. Please try again.");
    }
    accepted.current = setupIntent.id;
    return setupIntent.id;
  }, [stripe, elements]);
}

export function CardError({ message }: { message: string }) {
  return (
    <p
      role="alert"
      className="mt-4 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700"
    >
      {message}
    </p>
  );
}
