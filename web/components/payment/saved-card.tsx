"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";

type SavedCardResponse = { label: string | null; gifts_waiting: number };

const linkClass =
  "rounded-full border border-stone-200/90 bg-white px-5 py-2.5 text-sm font-medium text-espresso shadow-sm hover:bg-stone-50";

/** The Card section on Profile: see, change or remove the card saved for future gifts. */
export function SavedCard() {
  const [card, setCard] = useState<SavedCardResponse | null>(null);
  const [asking, setAsking] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiFetch<SavedCardResponse>("/auth/me/card", { errorMessage: "Unable to load your card." })
      .then(setCard)
      .catch((loadError: Error) => setError(loadError.message));
  }, []);

  async function remove() {
    setRemoving(true);
    setError(null);
    try {
      setCard(
        await apiFetch<SavedCardResponse>("/auth/me/card", {
          method: "DELETE",
          errorMessage: "Unable to remove your card.",
        }),
      );
      setAsking(false);
    } catch (removeError) {
      setError(removeError instanceof Error ? removeError.message : "Unable to remove your card.");
    } finally {
      setRemoving(false);
    }
  }

  return (
    <div className="mt-6 rounded-2xl border border-stone-200/90 bg-white/90 p-8 shadow-sm">
      <h2 className="font-display text-xl text-espresso">Card</h2>
      <p className="mt-1 text-sm text-stone-600">
        Used for gifts you order. Each gift is charged when we send it.
      </p>
      {error ? (
        <p className="mt-4 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}
        </p>
      ) : null}
      {card ? (
        <>
          <p className="mt-4 font-medium text-espresso">{card.label ?? "No saved card"}</p>
          {asking ? (
            <div className="mt-4 rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
              <p>
                Remove this card?
                {card.gifts_waiting > 0
                  ? ` ${card.gifts_waiting === 1 ? "1 gift" : `${card.gifts_waiting} gifts`} you already ordered will need another card before we can send ${card.gifts_waiting === 1 ? "it" : "them"}.`
                  : null}
              </p>
              <div className="mt-3 flex gap-2">
                <Button disabled={removing} onClick={() => void remove()}>
                  {removing ? "Removing…" : "Remove card"}
                </Button>
                <Button variant="ghost" disabled={removing} onClick={() => setAsking(false)}>
                  Keep it
                </Button>
              </div>
            </div>
          ) : (
            <div className="mt-4 flex flex-wrap gap-2">
              {/* Card pages need a full page load (see lib/card-pages.ts). */}
              {/* eslint-disable-next-line @next/next/no-html-link-for-pages */}
              <a href="/profile/card" className={linkClass}>
                {card.label ? "Change card" : "Add a card"}
              </a>
              {card.label ? (
                <Button variant="ghost" onClick={() => setAsking(true)}>
                  Remove
                </Button>
              ) : null}
            </div>
          )}
        </>
      ) : null}
    </div>
  );
}
