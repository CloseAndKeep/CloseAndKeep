"use client";

import { useState } from "react";
import { useOrderActions } from "@/components/admin/use-order-actions";
import { Button } from "@/components/ui/button";
import { deliveryLabel, type AdminOrder } from "@/lib/admin-orders";

/** Set any status, which changes only the label, or cancel the order. */
export function OrderStatusForm({
  order,
  onChange,
}: {
  order: AdminOrder;
  onChange: (order: AdminOrder) => void;
}) {
  const actions = useOrderActions(order.id, onChange);
  const [picked, setPicked] = useState<string | null>(null);
  const [isConfirming, setIsConfirming] = useState(false);
  const isCanceled = order.status === "canceled";
  const isCharging = order.payment_status === "charging";

  return (
    <section className="mt-6 rounded-2xl border border-stone-200/90 bg-white/90 p-6 shadow-sm">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-stone-500">Status</h2>
      <p className="mt-2 text-sm text-stone-600">
        {isCharging
          ? "You can change this once the charge is confirmed."
          : "This only changes the label. It never charges, refunds or emails anyone."}
      </p>
      <div className="mt-4 flex flex-wrap items-center gap-3">
        <div className="w-56">
          <select
            aria-label="Status"
            className="field-input"
            disabled={isCharging}
            value={picked ?? order.status}
            onChange={(event) => setPicked(event.target.value)}
          >
            {isCanceled ? <option value="canceled">Canceled</option> : null}
            {order.status_options.map((status) => (
              <option key={status} value={status}>
                {deliveryLabel(status)}
              </option>
            ))}
          </select>
        </div>
        <Button
          variant="secondary"
          disabled={actions.working || picked === null || picked === order.status}
          onClick={async () => {
            if (picked) await actions.setStatus(picked);
            setPicked(null);
          }}
        >
          {isCanceled ? "Reopen order" : "Set status"}
        </Button>
        {!isCanceled && !isCharging && !isConfirming ? (
          <Button
            variant="ghost"
            className="text-rose-700 sm:ml-auto"
            onClick={() => setIsConfirming(true)}
          >
            Cancel order
          </Button>
        ) : null}
      </div>
      {isConfirming ? (
        <div className="mt-4 rounded-xl border border-rose-200 bg-rose-50 p-4">
          <p className="text-sm text-rose-800">
            {order.payment_status === "paid"
              ? "The seller was already charged. Canceling doesn't refund them; do that in Stripe."
              : "The seller won't be charged, and any address link stops working."}
          </p>
          <div className="mt-3 flex flex-wrap gap-3">
            <Button
              className="bg-rose-700 hover:bg-rose-800"
              disabled={actions.working}
              onClick={async () => {
                await actions.cancel();
                setIsConfirming(false);
              }}
            >
              Cancel order
            </Button>
            <Button variant="secondary" onClick={() => setIsConfirming(false)}>
              Keep it
            </Button>
          </div>
        </div>
      ) : null}
      {actions.error ? <p className="mt-3 text-sm text-rose-700">{actions.error}</p> : null}
    </section>
  );
}
