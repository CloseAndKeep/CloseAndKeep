"use client";

import { Elements, PaymentElement, useElements, useStripe } from "@stripe/react-stripe-js";
import { loadStripe, type Stripe, type StripeElementsOptionsClientSecret } from "@stripe/stripe-js";
import { useEffect, useRef, useState } from "react";
import { apiFetch } from "@/lib/api";

type CardSetup = {
  client_secret: string;
  publishable_key: string;
};

export const SAVE_CARD_LABEL = "Save this payment method for future orders";

/** Makes Stripe's fields look like ours. */
const CARD_FORM_STYLE: Pick<StripeElementsOptionsClientSecret, "appearance" | "fonts"> = {
  fonts: [{ cssSrc: "https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600&display=swap" }],
  appearance: {
    variables: {
      colorPrimary: "#7c5a3a",
      colorText: "#1c1917",
      colorTextSecondary: "#57534e",
      colorDanger: "#be123c",
      fontFamily: '"DM Sans", system-ui, sans-serif',
      fontSizeBase: "14px",
      borderRadius: "12px",
    },
    rules: {
      ".Input": { borderColor: "#d6d3d1", boxShadow: "none", padding: "10px 12px" },
      ".Input:focus": { borderColor: "#7c5a3a", boxShadow: "0 0 0 2px rgba(124, 90, 58, 0.4)" },
      ".Label": { fontWeight: "500", color: "#1c1917" },
      ".AccordionItem": { borderColor: "#d6d3d1", boxShadow: "none" },
    },
  },
};

type OpenForm = CardSetup & { stripe: Promise<Stripe | null> };

/** True when the browser loaded this page itself, so the page's security policy applies. */
function isFullPageLoad(): boolean {
  const [load] = performance.getEntriesByType("navigation") as PerformanceNavigationTiming[];
  return !load || new URL(load.name).pathname === window.location.pathname;
}

/** Reloads the page if it was opened without a full load. True once it's safe to show a card form. */
export function useFullPageLoad(): boolean {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    if (isFullPageLoad()) setReady(true);
    else window.location.reload();
  }, []);
  return ready;
}

/**
 * Opens Stripe's card form. Children show the fields with `<CardFields />` and
 * submit them with `useConfirmCard`. Entering a card never charges it.
 */
export function CardForm({ children }: { children: React.ReactNode }) {
  const [form, setForm] = useState<OpenForm | null>(null);
  const [error, setError] = useState<string | null>(null);
  const pageReady = useFullPageLoad();
  const opened = useRef(false);

  useEffect(() => {
    if (!pageReady || opened.current) return;
    opened.current = true;
    apiFetch<CardSetup>("/auth/me/card/setup", {
      method: "POST",
      errorMessage: "We couldn't open the card form. Please try again.",
    })
      .then((setup) => setForm({ ...setup, stripe: loadStripe(setup.publishable_key) }))
      .catch((openError: Error) => setError(openError.message));
  }, [pageReady]);

  if (error) {
    return <CardError message={error} />;
  }
  if (!form) {
    return <p className="text-sm text-stone-500">Loading the card form…</p>;
  }
  return (
    <Elements
      stripe={form.stripe}
      options={{ clientSecret: form.client_secret, ...CARD_FORM_STYLE }}
    >
      {children}
    </Elements>
  );
}

/** The card fields, until Stripe accepts the card. */
export function CardFields({
  accepted,
  onStartOver,
}: {
  accepted: boolean;
  /** Opens a new form, for a different card. */
  onStartOver: () => void;
}) {
  const [error, setError] = useState<string | null>(null);
  if (accepted) {
    return (
      <p className="text-sm text-stone-600">
        Card accepted.{" "}
        <button
          type="button"
          className="font-medium text-wood-dark hover:underline"
          onClick={onStartOver}
        >
          Use a different card
        </button>
      </p>
    );
  }
  return (
    <>
      <PaymentElement
        options={{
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

/**
 * Submits the card to Stripe and returns the setup id our API needs. Throws what went wrong.
 *
 * Stripe accepts a form once, so if our own request fails after that, a retry reuses the card.
 */
export function useConfirmCard(): { accepted: boolean; confirmCard: () => Promise<string> } {
  const stripe = useStripe();
  const elements = useElements();
  const [setupIntentId, setSetupIntentId] = useState<string | null>(null);

  async function confirmCard(): Promise<string> {
    if (setupIntentId) return setupIntentId;
    if (!stripe || !elements) throw new Error("The card form is still loading.");
    const { error, setupIntent } = await stripe.confirmSetup({
      elements,
      redirect: "if_required",
      confirmParams: { return_url: window.location.href },
    });
    if (error || !setupIntent) {
      throw new Error(error?.message ?? "Your card wasn't accepted. Please try again.");
    }
    setSetupIntentId(setupIntent.id);
    return setupIntent.id;
  }

  return { accepted: setupIntentId !== null, confirmCard };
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
