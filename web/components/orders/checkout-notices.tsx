/** `payment_state` on every gift order response, computed by the API. Render it as is. */
export type PaymentState =
  | "paid"
  | "confirming"
  | "declined"
  | "needs_checkout"
  | "awaiting_address"
  | "canceled";

/** Copy shared by every place that tells a seller an order still needs checkout. */
export const ORDER_NOT_PLACED_MESSAGE =
  "Your order is saved but is not placed until checkout is completed.";

/** `payment_state: "declined"`: the card on file could not pay for the order. */
export const CARD_DECLINED_MESSAGE =
  "Your card on file was declined. Complete checkout to pay with another card.";

/** `payment_state: "confirming"`: a saved-card charge is waiting on Stripe. */
export const CONFIRMING_PAYMENT_MESSAGE =
  "We're confirming your payment. This page updates when Stripe confirms it.";

/** Orders list banner after an import failed but kept orders whose charge is being confirmed. */
export const ORDERS_CONFIRMING_MESSAGE =
  "We're confirming your payment with Stripe. Open an order to see when it's paid.";

/** An order placed and paid with the card on file. */
export const CHARGED_TO_CARD_MESSAGE = "Charged to your card on file.";

/** `payment_state: "awaiting_address"` with a card on file: it is charged when the address arrives. */
export const CHARGE_WHEN_ADDRESS_ARRIVES_MESSAGE =
  "We will charge your card on file when they send their address.";

/** `payment_state: "awaiting_address"` without a card on file. */
export const CHECKOUT_WHEN_ADDRESS_ARRIVES_MESSAGE =
  "When they send their address, we will email you to complete checkout.";

const PAYMENT_STATE_BADGES: Record<PaymentState, { label: string; className: string }> = {
  paid: { label: "Paid", className: "bg-emerald-100 text-emerald-800" },
  confirming: { label: "Confirming", className: "bg-amber-100 text-amber-900" },
  // The two states that need the seller to act stand out.
  declined: { label: "Declined", className: "bg-rose-600 text-white" },
  needs_checkout: { label: "Needs checkout", className: "bg-rose-600 text-white" },
  awaiting_address: { label: "Waiting on address", className: "bg-orange-100 text-orange-900" },
  canceled: { label: "Canceled", className: "bg-stone-100 text-stone-600" },
};

/** The order's `payment_state` as a short pill; a state this client doesn't know shows as is. */
export function PaymentStateBadge({ state }: { state: PaymentState }) {
  const { label, className } = PAYMENT_STATE_BADGES[state] ?? {
    label: state || "Unknown",
    className: "bg-stone-100 text-stone-600",
  };
  return (
    <span className={`rounded-full px-2.5 py-0.5 text-xs font-medium ${className}`}>{label}</span>
  );
}

/** Banner for `?payment=cancel`, where Stripe sends the seller after backing out of Checkout. */
export function CheckoutCanceledNotice() {
  return (
    <p className="mb-4 rounded-xl border border-stone-200 bg-stone-50 px-4 py-3 text-sm text-stone-700">
      {ORDER_NOT_PLACED_MESSAGE}
    </p>
  );
}
