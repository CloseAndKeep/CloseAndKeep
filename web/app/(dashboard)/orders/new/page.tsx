import { PageHeader } from "@/components/ui/page-header";
import { GiftOrderForm } from "@/components/orders/gift-order-form";
import Link from "next/link";
import { Suspense } from "react";

// Rendered per request so each load gets its own script nonce (see middleware.ts).
export const dynamic = "force-dynamic";

export default function NewOrderPage() {
  return (
    <>
      <PageHeader
        title="New cookie order"
        description="Who it's for, where it goes, and the note. Prefer a spreadsheet? Import a CSV instead."
        action={
          <Link
            href="/orders/import"
            className="rounded-full border border-stone-200 bg-white px-4 py-2 text-sm font-medium text-espresso shadow-sm hover:bg-stone-50"
          >
            Import CSV
          </Link>
        }
      />
      <Suspense fallback={<p className="text-sm text-stone-500">Loading order form…</p>}>
        <GiftOrderForm />
      </Suspense>
    </>
  );
}
