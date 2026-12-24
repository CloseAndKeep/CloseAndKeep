"use client";

import { useParams } from "next/navigation";
import { RecipientGift } from "@/components/orders/recipient-gift";

export default function ShipAddressPage() {
  const { token } = useParams<{ token: string }>();

  return (
    <div className="mx-auto max-w-lg px-4 py-12 sm:px-6">
      <h1 className="font-display text-3xl text-espresso">Your gift</h1>
      <p className="mt-2 text-sm text-stone-600">
        Enter the address where we should send your cookie gift!
      </p>
      <RecipientGift
        requestPath={`/public/address-requests/${token}`}
        idPrefix="ship-address"
        invalidMessage="This link is invalid or has expired."
      />
    </div>
  );
}
