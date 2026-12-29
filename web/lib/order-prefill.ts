import { cookiePacks } from "@/lib/gift-catalog";
import { GIFT_NOTE_MAX_LENGTH } from "@/lib/gift-notes";
import type { ShippingAddressValue } from "@/components/orders/shipping-address-fields";
import { EMPTY_SHIPPING_ADDRESS } from "@/components/orders/shipping-address-fields";

export type AddressMode = "known" | "request";

export type OrderPrefill = {
  name: string;
  email: string;
  giftId: string;
  note: string;
  addressMode: AddressMode;
  address: ShippingAddressValue;
};

function firstParam(params: URLSearchParams, key: string): string {
  return params.get(key)?.trim() ?? "";
}

function resolveGiftId(params: URLSearchParams): string {
  // `pack` is a cookie count or gift id; an unknown value (such as an old pack=12 link)
  // uses the first pack.
  const wanted = firstParam(params, "gift_id") || firstParam(params, "pack");
  const pack = cookiePacks.find((p) => p.id === wanted || String(p.cookieCount) === wanted);
  return (pack ?? cookiePacks[0]).id;
}

function truthy(value: string): boolean {
  const v = value.toLowerCase();
  return v === "1" || v === "true" || v === "yes";
}

/**
 * Parse `/orders/new` query params for AI Helper (and dashboard) prefills.
 */
export function parseOrderPrefill(params: URLSearchParams): OrderPrefill {
  const name = firstParam(params, "name");
  const email = firstParam(params, "email");
  const noteRaw = params.get("note")?.trim() ?? "";
  const note = noteRaw.slice(0, GIFT_NOTE_MAX_LENGTH);
  const giftId = resolveGiftId(params);

  const street = firstParam(params, "street") || firstParam(params, "shipping_street");
  const street2 = firstParam(params, "street2") || firstParam(params, "shipping_street2");
  const city = firstParam(params, "city") || firstParam(params, "shipping_city");
  const state = firstParam(params, "state") || firstParam(params, "shipping_state");
  const zip =
    firstParam(params, "zip") ||
    firstParam(params, "postal_code") ||
    firstParam(params, "shipping_postal_code");
  const company =
    firstParam(params, "company") || firstParam(params, "shipping_company");

  const hasFullAddress = Boolean(street && city && state && zip);
  const askParam = firstParam(params, "ask_address");
  let addressMode: AddressMode;
  if (hasFullAddress && !truthy(askParam)) {
    addressMode = "known";
  } else if (truthy(askParam) || (name && email && !hasFullAddress)) {
    addressMode = "request";
  } else if (hasFullAddress) {
    addressMode = "known";
  } else {
    addressMode = "request";
  }

  const address: ShippingAddressValue = hasFullAddress
    ? {
        company,
        street,
        street2,
        city,
        state,
        postalCode: zip,
      }
    : { ...EMPTY_SHIPPING_ADDRESS };

  return {
    name,
    email,
    giftId,
    note,
    addressMode,
    address,
  };
}
