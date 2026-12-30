"use client";

import { FormEvent, useState } from "react";
import { useOrderActions } from "@/components/admin/use-order-actions";
import {
  ShippingAddressFields,
  isCompleteShippingAddress,
  shippingAddressPayload,
  type ShippingAddressValue,
} from "@/components/orders/shipping-address-fields";
import { Button } from "@/components/ui/button";
import type { AdminOrder } from "@/lib/admin-orders";

const LABEL = "block text-sm font-medium text-espresso";

type TextField = "recipient_name" | "recipient_email" | "note" | "tracking_number" | "admin_notes";

/** Edit an order's details. Only what was changed is saved. */
export function EditOrderForm({
  order,
  onChange,
}: {
  order: AdminOrder;
  onChange: (order: AdminOrder) => void;
}) {
  const actions = useOrderActions(order.id, onChange);
  const [text, setText] = useState<Partial<Record<TextField, string>>>({});
  const [address, setAddress] = useState<ShippingAddressValue | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const isChanged = address !== null || Object.keys(text).length > 0;

  function field(name: TextField) {
    return {
      className: "field-input mt-1",
      value: text[name] ?? order[name] ?? "",
      onChange: (event: { target: { value: string } }) => {
        setMessage(null);
        setText((current) => ({ ...current, [name]: event.target.value }));
      },
    };
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setMessage(null);
    if (address && !isCompleteShippingAddress(address)) {
      setMessage("Enter the street, city, state and ZIP.");
      return;
    }
    const saved = await actions.edit({
      ...text,
      ...("recipient_email" in text ? { recipient_email: text.recipient_email || null } : {}),
      ...(address
        ? {
            ...shippingAddressPayload(address),
            // Sent even when empty, so clearing them works.
            shipping_company: address.company.trim(),
            shipping_street2: address.street2.trim(),
          }
        : {}),
    });
    if (saved) {
      setText({});
      setAddress(null);
      setMessage("Saved.");
    }
  }

  return (
    <form
      onSubmit={save}
      className="mt-6 rounded-2xl border border-stone-200/90 bg-white/90 p-6 shadow-sm"
    >
      <h2 className="text-sm font-semibold uppercase tracking-wide text-stone-500">Edit order</h2>
      <div className="mt-4 grid gap-4 sm:grid-cols-2">
        <label className={LABEL}>
          Recipient name
          <input required maxLength={255} {...field("recipient_name")} />
        </label>
        <label className={LABEL}>
          Recipient email
          <input type="email" {...field("recipient_email")} />
        </label>
      </div>
      <label className={`${LABEL} mt-4`}>
        Note on gift
        <textarea required rows={3} maxLength={150} {...field("note")} />
      </label>
      <div className="mt-4">
        <ShippingAddressFields
          idPrefix="admin-shipping"
          value={address ?? savedAddress(order)}
          onChange={(value) => {
            setMessage(null);
            setAddress(value);
          }}
          required={false}
        />
      </div>
      <label className={`${LABEL} mt-4`}>
        Tracking number
        <input maxLength={255} {...field("tracking_number")} />
      </label>
      <label className={`${LABEL} mt-4`}>
        Internal notes
        <textarea
          rows={3}
          maxLength={2000}
          placeholder="Bakery order number, exceptions, etc. The seller doesn't see this."
          {...field("admin_notes")}
        />
      </label>
      <div className="mt-4 flex items-center gap-3">
        <Button type="submit" disabled={actions.working || !isChanged}>
          {actions.working ? "Saving..." : "Save changes"}
        </Button>
        {message ? <p className="text-sm text-stone-600">{message}</p> : null}
      </div>
      {actions.error ? <p className="mt-3 text-sm text-rose-700">{actions.error}</p> : null}
    </form>
  );
}

function savedAddress(order: AdminOrder): ShippingAddressValue {
  return {
    company: order.shipping_company ?? "",
    street: order.shipping_street ?? "",
    street2: order.shipping_street2 ?? "",
    city: order.shipping_city ?? "",
    state: order.shipping_state ?? "",
    postalCode: order.shipping_postal_code ?? "",
  };
}
