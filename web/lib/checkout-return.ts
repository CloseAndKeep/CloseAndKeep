import { apiFetch } from "@/lib/api";

// One request per Checkout Session, however many times a page's effect runs. A failed request is
// forgotten so a later visit tries again.
const fulfillments = new Map<string, Promise<boolean | null>>();

/**
 * Fulfill the Checkout Stripe just sent the seller back from (`?session_id=` on the success URL),
 * so the page renders the result. Stripe: Fulfill orders > Trigger fulfillment on your landing page.
 *
 * Resolves to true when Checkout charged for orders, false when it only saved the card, or null
 * when it could not be confirmed. The webhook still fulfills it in that case.
 */
export function fulfillReturningCheckout(sessionId: string): Promise<boolean | null> {
  let fulfillment = fulfillments.get(sessionId);
  if (!fulfillment) {
    fulfillment = apiFetch<{ charged: boolean }>(
      `/billing/checkout-sessions/${encodeURIComponent(sessionId)}/fulfill`,
      { method: "POST", errorMessage: "Unable to confirm checkout." },
    ).then(
      (result) => result.charged,
      () => {
        fulfillments.delete(sessionId);
        return null;
      },
    );
    fulfillments.set(sessionId, fulfillment);
  }
  return fulfillment;
}
