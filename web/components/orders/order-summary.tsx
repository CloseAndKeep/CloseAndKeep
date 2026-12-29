import { formatMoney } from "@/lib/gifts";

/** Details on the left, total and card on the right. The order form and the review page share it. */
export const ORDER_LAYOUT = "grid gap-6 lg:grid-cols-[minmax(0,1fr)_24rem] lg:items-start";
export const ORDER_PANEL = "rounded-2xl border border-stone-200/90 bg-white/90 shadow-sm";

export function OrderSummary({
  totalCents,
  children,
}: {
  /** Null until the price is known. */
  totalCents: number | null;
  children: React.ReactNode;
}) {
  return (
    <aside className={`space-y-4 p-6 text-sm ${ORDER_PANEL}`}>
      <p className="flex items-baseline justify-between font-medium text-espresso">
        <span>Total</span>
        <span>{totalCents === null ? "—" : formatMoney(totalCents)}</span>
      </p>
      <div className="border-t border-stone-100 pt-4">{children}</div>
    </aside>
  );
}
