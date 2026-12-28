import { formatMoney } from "@/lib/gifts";

/** Details on the left, total and card on the right. The order form and the review page share it. */
export const ORDER_LAYOUT = "grid gap-6 lg:grid-cols-[minmax(0,1fr)_24rem] lg:items-start";
export const ORDER_PANEL = "rounded-2xl border border-stone-200/90 bg-white/90 shadow-sm";

export function OrderSummary({
  totalCents,
  discountCents = 0,
  promo,
  children,
}: {
  /** Null until the price is known. */
  totalCents: number | null;
  /** What a promo code took off. The total already includes it. */
  discountCents?: number;
  /** The promo code box, while a code can still be used. */
  promo?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <aside className={`p-6 text-sm ${ORDER_PANEL}`}>
      <div className="space-y-3">
        {totalCents !== null && promo ? (
          <p className="flex items-baseline justify-between text-stone-600">
            <span>Subtotal</span>
            <span>{formatMoney(totalCents + discountCents)}</span>
          </p>
        ) : null}
        {promo}
      </div>
      <p
        className={`flex items-baseline justify-between text-espresso ${
          promo ? "mt-4 border-t border-stone-200 pt-4" : ""
        }`}
      >
        <span className="text-base font-medium">Total</span>
        <span className="text-2xl font-semibold tracking-tight">
          {totalCents === null ? "—" : formatMoney(totalCents)}
        </span>
      </p>
      <div className="mt-6">{children}</div>
    </aside>
  );
}
