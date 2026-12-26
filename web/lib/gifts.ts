"use client";

import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";

/** Live gift/price info from the API (`GET /gifts`), sourced from Stripe. */
export type GiftPrice = {
  gift_id: string;
  cookie_count: number;
  /** Amount in the smallest currency unit (e.g. cents), or null if unavailable. */
  unit_amount: number | null;
  currency: string | null;
};

export async function fetchGiftPrices(): Promise<GiftPrice[]> {
  return apiFetch<GiftPrice[]>("/gifts", { errorMessage: "Unable to load gift prices." });
}

/** "$64.00" from an amount in the smallest currency unit. */
export function formatMoney(cents: number, currency: string | null): string {
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: (currency ?? "usd").toUpperCase(),
  }).format(cents / 100);
}

/** Format a live price, or return null when the amount is not available. */
export function formatGiftPrice(price?: GiftPrice | null): string | null {
  if (!price || price.unit_amount == null) {
    return null;
  }
  return formatMoney(price.unit_amount, price.currency);
}

/** Client hook that loads the live gift catalog with Stripe prices. */
export function useGiftPrices(): {
  prices: GiftPrice[];
  byId: Map<string, GiftPrice>;
  loading: boolean;
} {
  const [prices, setPrices] = useState<GiftPrice[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    fetchGiftPrices()
      .then((data) => {
        if (active) setPrices(data);
      })
      .catch(() => {
        if (active) setPrices([]);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const byId = new Map(prices.map((price) => [price.gift_id, price]));
  return { prices, byId, loading };
}
