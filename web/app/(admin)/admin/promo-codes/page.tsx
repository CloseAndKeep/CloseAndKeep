"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/ui/page-header";
import { apiFetch } from "@/lib/api";

type PromoCode = {
  id: number;
  code: string;
  discount_percentage: number;
  expires_at: string | null;
  is_active: boolean;
  order_count: number;
};

const LABEL = "block text-sm font-medium text-espresso";

/** A code works through the end of its last day. */
function endOfDay(date: string): string {
  return new Date(`${date}T23:59:59`).toISOString();
}

function endLabel(code: PromoCode): string {
  if (!code.expires_at) return "No end date";
  return new Date(code.expires_at).toLocaleDateString();
}

export default function PromoCodesPage() {
  const [codes, setCodes] = useState<PromoCode[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const [code, setCode] = useState("");
  const [percentage, setPercentage] = useState("");
  const [lastDay, setLastDay] = useState("");

  const load = useCallback(async () => {
    setCodes(
      await apiFetch<PromoCode[]>("/admin/promo-codes", {
        errorMessage: "Unable to load promo codes.",
      }),
    );
  }, []);

  /** Run one change at a time and show what went wrong, if anything. */
  const run = useCallback(async (change: () => Promise<void>) => {
    setWorking(true);
    setError(null);
    try {
      await change();
    } catch (changeError) {
      setError(changeError instanceof Error ? changeError.message : "Please try again.");
    } finally {
      setWorking(false);
    }
  }, []);

  useEffect(() => {
    void run(load);
  }, [run, load]);

  function addCode(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void run(async () => {
      await apiFetch<PromoCode>("/admin/promo-codes", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          code,
          discount_percentage: Number(percentage),
          expires_at: lastDay ? endOfDay(lastDay) : null,
        }),
        errorMessage: "Unable to add this code.",
      });
      setCode("");
      setPercentage("");
      setLastDay("");
      await load();
    });
  }

  function setEnd(promo: PromoCode, expiresAt: string | null) {
    void run(async () => {
      await apiFetch<PromoCode>(`/admin/promo-codes/${promo.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ expires_at: expiresAt }),
        errorMessage: "Unable to change this code.",
      });
      await load();
    });
  }

  return (
    <>
      <PageHeader
        title="Promo codes"
        description="A code takes a percentage off every gift in an order. Orders already placed keep their price."
      />

      <form
        onSubmit={addCode}
        className="mb-6 flex flex-wrap items-end gap-4 rounded-2xl border border-stone-200/90 bg-white/90 p-6 shadow-sm"
      >
        <label className={`${LABEL} min-w-[10rem] flex-1`}>
          Code
          <input
            className="field-input mt-2 h-10 uppercase placeholder:normal-case"
            placeholder="SAVE20"
            autoComplete="off"
            required
            minLength={3}
            maxLength={40}
            pattern="[A-Za-z0-9\-]+"
            title="Letters, numbers and dashes"
            value={code}
            onChange={(event) => setCode(event.target.value)}
          />
        </label>
        <label className={`${LABEL} w-36`}>
          Percent off
          <input
            className="field-input mt-2 h-10"
            type="number"
            required
            min={1}
            max={99}
            value={percentage}
            onChange={(event) => setPercentage(event.target.value)}
          />
        </label>
        <label className={`${LABEL} w-44`}>
          Last day (optional)
          <input
            className="field-input mt-2 h-10"
            type="date"
            value={lastDay}
            onChange={(event) => setLastDay(event.target.value)}
          />
        </label>
        <Button type="submit" disabled={working}>
          Add code
        </Button>
      </form>

      {error ? (
        <div className="mb-4 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}
        </div>
      ) : null}

      <div className="overflow-x-auto rounded-2xl border border-stone-200/90 bg-white/90 shadow-sm">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-stone-200 bg-stone-50/80 text-xs font-semibold uppercase tracking-wide text-stone-500">
            <tr>
              <th className="px-4 py-3">Code</th>
              <th className="px-4 py-3">Percent off</th>
              <th className="px-4 py-3">Ends</th>
              <th className="px-4 py-3">Orders</th>
              <th className="px-4 py-3">
                <span className="sr-only">Change</span>
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-stone-100">
            {codes?.length ? (
              codes.map((promo) => (
                <tr key={promo.id} className={promo.is_active ? "text-espresso" : "text-stone-400"}>
                  <td className="px-4 py-3 font-medium">{promo.code}</td>
                  <td className="px-4 py-3">{promo.discount_percentage}%</td>
                  <td className="px-4 py-3">
                    {promo.is_active ? endLabel(promo) : `Ended ${endLabel(promo)}`}
                  </td>
                  <td className="px-4 py-3">{promo.order_count}</td>
                  <td className="px-4 py-3 text-right">
                    <button
                      type="button"
                      className="font-medium text-wood-dark hover:underline"
                      disabled={working}
                      onClick={() =>
                        setEnd(promo, promo.is_active ? new Date().toISOString() : null)
                      }
                    >
                      {promo.is_active ? "Turn off" : "Turn on"}
                    </button>
                  </td>
                </tr>
              ))
            ) : (
              <tr>
                <td colSpan={5} className="px-4 py-3 text-stone-500">
                  {codes ? "No promo codes yet." : working ? "Loading…" : "—"}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </>
  );
}
