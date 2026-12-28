"use client";

import { Tag, X } from "lucide-react";
import { FormEvent, useState } from "react";
import { CardError } from "@/components/payment/card-form";
import { Button } from "@/components/ui/button";
import { formatMoney } from "@/lib/gifts";

/** The code taken off the total, if there is one. */
export type AppliedPromo = { promo_code: string | null; discount_cents: number };

/** Enter or remove a promo code. The order form and the review page share it. */
export function PromoCode({
  applied,
  onChange,
}: {
  applied: AppliedPromo;
  /** Prices the order again with this code, or without one. Throws if the code doesn't work. */
  onChange: (code: string | null) => Promise<void>;
}) {
  const [code, setCode] = useState("");
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function change(next: string | null) {
    setChecking(true);
    setError(null);
    try {
      await onChange(next);
      if (next === null) setCode("");
    } catch (changeError) {
      setError(changeError instanceof Error ? changeError.message : "Please try again.");
    } finally {
      setChecking(false);
    }
  }

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (code.trim()) void change(code.trim());
  }

  return (
    <div>
      {applied.promo_code ? (
        <p className="flex items-center justify-between gap-3 text-stone-600">
          <span className="inline-flex min-w-0 items-center gap-1.5 rounded-lg bg-wood/10 py-1 pl-2 pr-1 text-xs font-medium text-wood-dark">
            <Tag className="h-3.5 w-3.5 shrink-0" aria-hidden />
            <span className="min-w-0 break-words">{applied.promo_code}</span>
            <button
              type="button"
              aria-label={`Remove promo code ${applied.promo_code}`}
              className="rounded p-0.5 hover:bg-wood/15"
              disabled={checking}
              onClick={() => void change(null)}
            >
              <X className="h-3.5 w-3.5" aria-hidden />
            </button>
          </span>
          <span>−{formatMoney(applied.discount_cents)}</span>
        </p>
      ) : (
        <form onSubmit={onSubmit} className="flex gap-2">
          <input
            aria-label="Promo code"
            placeholder="Promo code"
            autoComplete="off"
            maxLength={100}
            className="field-input min-w-0 flex-1"
            value={code}
            onChange={(event) => setCode(event.target.value)}
          />
          <Button type="submit" variant="secondary" disabled={checking || !code.trim()}>
            Apply
          </Button>
        </form>
      )}
      {error ? <CardError message={error} /> : null}
    </div>
  );
}
