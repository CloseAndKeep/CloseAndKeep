import { importLibrary, setOptions } from "@googlemaps/js-api-loader";
import type { ShippingAddressValue } from "@/components/orders/shipping-address-fields";

const API_KEY = process.env.NEXT_PUBLIC_GOOGLE_MAPS_API_KEY ?? "";

/** Address search is off (manual fields only) when no key is configured, e.g. local dev. */
export const googlePlacesEnabled = API_KEY !== "";

let optionsSet = false;

export function loadPlacesLibrary(): Promise<google.maps.PlacesLibrary> {
  if (!optionsSet) {
    setOptions({ key: API_KEY });
    optionsSet = true;
  }
  return importLibrary("places");
}

/**
 * Street, city, state and ZIP for a selected prediction, mapped as in Google's
 * "Place Autocomplete Address Form" sample. Requests only `addressComponents`.
 */
export async function fetchShippingAddress(
  prediction: google.maps.places.PlacePrediction,
): Promise<Pick<ShippingAddressValue, "street" | "street2" | "city" | "state" | "postalCode">> {
  const place = prediction.toPlace();
  await place.fetchFields({ fields: ["addressComponents"] });
  const find = (type: string) => place.addressComponents?.find((c) => c.types.includes(type));
  return {
    street: [find("street_number")?.longText, find("route")?.shortText].filter(Boolean).join(" "),
    street2: find("subpremise")?.longText ?? "",
    city: find("locality")?.longText ?? "",
    state: find("administrative_area_level_1")?.shortText ?? "",
    postalCode: [find("postal_code")?.longText, find("postal_code_suffix")?.longText]
      .filter(Boolean)
      .join("-"),
  };
}
