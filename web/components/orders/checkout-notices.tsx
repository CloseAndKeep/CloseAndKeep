/** Copy shared by every place that tells a seller an order still needs checkout. */
export const ORDER_NOT_PLACED_MESSAGE =
  "Your order is saved but is not placed until checkout is completed.";

/** Banner for `?payment=cancel`, where Stripe sends the seller after backing out of Checkout. */
export function CheckoutCanceledNotice() {
  return (
    <p className="mb-4 rounded-xl border border-stone-200 bg-stone-50 px-4 py-3 text-sm text-stone-700">
      {ORDER_NOT_PLACED_MESSAGE}
    </p>
  );
}
