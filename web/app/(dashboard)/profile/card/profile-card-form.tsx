"use client";

import { FormEvent, useState } from "react";
import { CardError, CardFields, CardForm, useConfirmCard } from "@/components/payment/card-form";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/ui/page-header";
import { apiFetch } from "@/lib/api";

export function ProfileCardForm() {
  return (
    <>
      <PageHeader
        title="Your card"
        description="Saving a card doesn't charge it. Each gift is charged when we send it."
      />
      <div className="max-w-xl rounded-2xl border border-stone-200/90 bg-white/90 p-6 shadow-sm sm:p-8">
        <CardForm setupPath="/auth/me/card/setup">
          {(agreement) => <SaveCardFields agreement={agreement} />}
        </CardForm>
      </div>
    </>
  );
}

function SaveCardFields({ agreement }: { agreement: string }) {
  const { accepted, confirmCard } = useConfirmCard();
  const [agreed, setAgreed] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const setupIntentId = await confirmCard();
      await apiFetch("/auth/me/card", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ setup_intent_id: setupIntentId }),
        errorMessage: "Unable to save your card.",
      });
      window.location.assign("/profile");
    } catch (saveError) {
      setError(saveError instanceof Error ? saveError.message : "Unable to save your card.");
      setSaving(false);
    }
  }

  return (
    <form onSubmit={onSubmit}>
      <CardFields accepted={accepted} />
      <label className="mt-5 flex items-start gap-3 text-sm text-stone-700">
        <input
          type="checkbox"
          className="mt-0.5 h-4 w-4 rounded border-stone-300 text-wood focus:ring-wood"
          checked={agreed}
          onChange={(event) => setAgreed(event.target.checked)}
        />
        <span>{agreement}</span>
      </label>
      {error ? <CardError message={error} /> : null}
      <div className="mt-6 flex gap-2">
        <Button type="submit" disabled={saving || !agreed}>
          {saving ? "Saving…" : "Save card"}
        </Button>
        {/* A full page load, so this page's security policy doesn't follow the seller. */}
        {/* eslint-disable-next-line @next/next/no-html-link-for-pages */}
        <a
          href="/profile"
          className="rounded-full px-5 py-2.5 text-sm font-medium text-stone-600 hover:bg-stone-100"
        >
          Cancel
        </a>
      </div>
    </form>
  );
}
