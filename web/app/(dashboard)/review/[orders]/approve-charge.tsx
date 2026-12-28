"use client";

import { loadStripe } from "@stripe/stripe-js";
import { useState } from "react";
import { CardError } from "@/components/payment/card-form";
import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";

type Approval = {
  client_secret: string;
  payment_method_id: string;
  publishable_key: string;
};

/**
 * Lets the seller approve, with their bank, a charge our team already started.
 * https://docs.stripe.com/payments/save-and-reuse#handle-errors
 */
export function ApproveCharge({
  orderId,
  label,
  onApproved,
}: {
  orderId: number;
  label: string;
  onApproved: () => Promise<void>;
}) {
  const approvalPath = `/gift-orders/${orderId}/approval`;
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function approve() {
    setWorking(true);
    setError(null);
    try {
      const approval = await apiFetch<Approval>(approvalPath, {
        method: "POST",
        errorMessage: "Unable to open your bank's approval. Please try again.",
      });
      const stripe = await loadStripe(approval.publishable_key);
      if (!stripe) throw new Error("Stripe didn't load. Turn off any ad blocker and try again.");
      const result = await stripe.confirmPayment({
        clientSecret: approval.client_secret,
        confirmParams: {
          payment_method: approval.payment_method_id,
          return_url: window.location.href,
        },
        redirect: "if_required",
      });
      if (result.error) {
        throw new Error(result.error.message ?? "Your bank didn't approve the charge.");
      }
      await apiFetch(`${approvalPath}/check`, {
        method: "POST",
        errorMessage: "Your approval went through. Reload the page to see it.",
      });
      await onApproved();
    } catch (approveError) {
      setError(approveError instanceof Error ? approveError.message : "Please try again.");
    } finally {
      setWorking(false);
    }
  }

  return (
    <div className="mt-3">
      <Button disabled={working} onClick={approve}>
        {working ? "Waiting for your bank…" : label}
      </Button>
      {error ? <CardError message={error} /> : null}
    </div>
  );
}
