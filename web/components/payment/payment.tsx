"use client";

import { CreditCard } from "lucide-react";
import { FormEvent, useState } from "react";
import {
  CardError,
  CardFields,
  CardForm,
  SAVE_CARD_LABEL,
  useConfirmCard,
} from "@/components/payment/card-form";
import { Button } from "@/components/ui/button";

/** The seller's saved card, if they have one. */
export type SavedCard = { card_label: string | null };

/** A card typed into the form, or nothing for the saved card. */
export type CardChoice = { setup_intent_id?: string; save_card?: boolean };

type Action = { label: string; working: string };
export const PLACE_ORDER: Action = { label: "Place order", working: "Placing order…" };
export const USE_CARD: Action = { label: "Use this card", working: "Saving…" };

type PaymentProps = {
  saved: SavedCard;
  action: Action;
  /** Sends the order or the new card to our API. Never charges. */
  submitCard: (card: CardChoice) => Promise<void>;
  /** Return false to stop before the card goes to Stripe, if something else needs fixing. */
  isReady?: () => boolean;
};

/** Pick the saved card or enter one, then submit. The order form and the review page share it. */
export function Payment(props: PaymentProps) {
  const { saved, submitCard } = props;
  const [useOtherCard, setUseOtherCard] = useState(false);
  // Stripe accepts a form once, so another card needs a new form.
  const [formNumber, setFormNumber] = useState(0);

  return (
    <>
      <h2 className="mb-2 text-sm font-medium text-espresso">Payment method</h2>
      {saved.card_label && !useOtherCard ? (
        <SubmitForm {...props} onSubmitCard={() => submitCard({})}>
          <p className="flex items-center gap-3 rounded-xl border border-stone-300 bg-white px-3 py-3 text-sm">
            <CreditCard className="h-5 w-5 shrink-0 text-stone-500" aria-hidden />
            <span className="min-w-0 flex-1 text-espresso">{saved.card_label}</span>
            <button
              type="button"
              aria-label="Use a different card"
              className="font-medium text-wood-dark hover:underline"
              onClick={() => setUseOtherCard(true)}
            >
              Change
            </button>
          </p>
        </SubmitForm>
      ) : (
        <CardForm key={formNumber}>
          <NewCard {...props} onStartOver={() => setFormNumber((n) => n + 1)} />
        </CardForm>
      )}
    </>
  );
}

function NewCard({ onStartOver, ...props }: PaymentProps & { onStartOver: () => void }) {
  const { submitCard } = props;
  const { accepted, confirmCard } = useConfirmCard();
  const [saveCard, setSaveCard] = useState(false);

  return (
    <SubmitForm
      {...props}
      onSubmitCard={async () =>
        submitCard({ setup_intent_id: await confirmCard(), save_card: saveCard })
      }
    >
      <CardFields accepted={accepted} onStartOver={onStartOver} />
      <label className="mt-5 flex items-start gap-3 text-sm text-stone-700">
        <input
          type="checkbox"
          className="mt-0.5 h-4 w-4 rounded border-stone-300 text-wood focus:ring-wood"
          checked={saveCard}
          onChange={(event) => setSaveCard(event.target.checked)}
        />
        <span>{SAVE_CARD_LABEL}</span>
      </label>
    </SubmitForm>
  );
}

function SubmitForm({
  action,
  onSubmitCard,
  isReady,
  children,
}: Pick<PaymentProps, "action" | "isReady"> & {
  onSubmitCard: () => Promise<void>;
  children: React.ReactNode;
}) {
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    if (isReady && !isReady()) return;
    setSubmitting(true);
    try {
      await onSubmitCard();
    } catch (submitError) {
      setError(submitError instanceof Error ? submitError.message : "Please try again.");
      setSubmitting(false);
    }
  }

  return (
    <form onSubmit={onSubmit}>
      {children}
      {error ? <CardError message={error} /> : null}
      <Button type="submit" className="mt-5 w-full py-3" disabled={submitting}>
        {submitting ? action.working : action.label}
      </Button>
    </form>
  );
}
