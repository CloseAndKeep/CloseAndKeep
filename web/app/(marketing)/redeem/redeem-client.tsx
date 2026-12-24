"use client";

import { FormEvent, useState } from "react";
import { useSearchParams } from "next/navigation";
import { Button } from "@/components/ui/button";
import { RecipientGift } from "@/components/orders/recipient-gift";

function normalizeCode(raw: string): string {
  return raw.trim().replace(/\s+/g, "").toUpperCase();
}

export function RedeemClient() {
  const codeFromQuery = useSearchParams().get("code") ?? "";
  const [codeInput, setCodeInput] = useState(codeFromQuery);
  const [activeCode, setActiveCode] = useState(() => normalizeCode(codeFromQuery));
  // Bumped on every lookup so pressing "View gift" again retries the same code.
  const [lookupCount, setLookupCount] = useState(0);

  function onLookup(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setActiveCode(normalizeCode(codeInput));
    setLookupCount((count) => count + 1);
  }

  return (
    <div className="mx-auto max-w-lg px-4 py-12 sm:px-6">
      <h1 className="font-display text-3xl text-espresso">Redeem a gift</h1>
      <p className="mt-2 text-sm text-stone-600">
        Enter the code from your email or the person who sent you cookies.
      </p>

      <form onSubmit={onLookup} className="mt-8 flex flex-col gap-3 sm:flex-row">
        <input
          className="w-full flex-1 rounded-xl border border-stone-200 bg-white px-4 py-3 font-mono text-sm uppercase tracking-wide"
          value={codeInput}
          onChange={(event) => setCodeInput(event.target.value)}
          placeholder="CK-48291"
          autoComplete="off"
          spellCheck={false}
          aria-label="Redeem code"
          required
        />
        <Button type="submit" variant="primary" disabled={!codeInput.trim()}>
          View gift
        </Button>
      </form>

      {activeCode ? (
        <RecipientGift
          key={`${activeCode}:${lookupCount}`}
          requestPath={`/public/redeem/${encodeURIComponent(activeCode)}`}
          idPrefix="redeem-address"
          invalidMessage="This redeem code is invalid or has expired."
        />
      ) : null}
    </div>
  );
}
