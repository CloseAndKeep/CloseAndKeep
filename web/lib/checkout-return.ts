import { apiFetch } from "@/lib/api";

/**
 * Fulfill the Checkout Stripe just sent the seller back from (`?session_id=` on the success URL),
 * so the page renders the result. Stripe: Fulfill orders > Trigger fulfillment on your landing page.
 *
 * Resolves to true when Checkout charged for orders, false when it only saved the card, or null
 * when it could not be confirmed. The webhook still fulfills it in that case.
 */
export async function fulfillReturningCheckout(sessionId: string): Promise<boolean | null> {
  try {
    const result = await apiFetch<{ charged: boolean }>(
      `/billing/checkout-sessions/${encodeURIComponent(sessionId)}/fulfill`,
      { method: "POST", errorMessage: "Unable to confirm checkout." },
    );
    return result.charged;
  } catch {
    return null;
  }
}
