"use client";

import Image from "next/image";
import { KeyboardEvent, useEffect, useRef, useState } from "react";
import {
  EMPTY_SHIPPING_ADDRESS,
  formatShippingAddress,
  isCompleteShippingAddress,
  ShippingAddressFields,
  type ShippingAddressValue,
} from "@/components/orders/shipping-address-fields";
import { fetchShippingAddress, googlePlacesEnabled, loadPlacesLibrary } from "@/lib/google-places";

/** One-line form of the address for the search box, e.g. "415 Mission St, San Francisco, CA 94105". */
function addressLine(address: ShippingAddressValue): string {
  return formatShippingAddress({ ...address, company: "" }).split("\n").join(", ");
}

/** The first required field a match left empty. */
function firstMissingField(address: ShippingAddressValue): "street" | "city" | "state" | "postal" {
  if (!address.street.trim()) return "street";
  if (!address.city.trim()) return "city";
  if (!address.state.trim()) return "state";
  return "postal";
}

type ShippingAddressSearchProps = {
  value: ShippingAddressValue;
  onChange: (next: ShippingAddressValue) => void;
  idPrefix: string;
};

/**
 * Google's single-field address entry: a combobox (WAI-ARIA APG "list autocomplete" pattern) fed by
 * the Place Autocomplete Data API, then the filled-in `ShippingAddressFields` for review.
 * Falls back to the fields without a key or when Google fails.
 */
export function ShippingAddressSearch({ value, onChange, idPrefix }: ShippingAddressSearchProps) {
  // A partial address (e.g. from a prefill link) can't be shown as one line, so it gets the fields.
  const [showFields, setShowFields] = useState(
    () => !googlePlacesEnabled || (formatShippingAddress(value) !== "" && !isCompleteShippingAddress(value)),
  );
  const [query, setQuery] = useState(() => addressLine(value));
  const [suggestions, setSuggestions] = useState<google.maps.places.PlacePrediction[]>([]);
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(-1);
  const newestRequestId = useRef(0);
  const sessionToken = useRef<google.maps.places.AutocompleteSessionToken | null>(null);
  const [googleFailed, setGoogleFailed] = useState(false);
  const focusAfterSwitch = useRef<string | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const inputId = `${idPrefix}-search`;
  const listboxId = `${idPrefix}-suggestions`;

  function revealFields(focusId: string | null) {
    focusAfterSwitch.current = focusId;
    setShowFields(true);
  }

  function showSearch() {
    setQuery(isCompleteShippingAddress(value) ? addressLine(value) : "");
    focusAfterSwitch.current = inputId;
    setShowFields(false);
  }

  function close() {
    setOpen(false);
    setActiveIndex(-1);
  }

  useEffect(() => {
    if (!focusAfterSwitch.current) return;
    document.getElementById(focusAfterSwitch.current)?.focus();
    focusAfterSwitch.current = null;
  }, [showFields]);

  // Ignore responses that arrive after unmount.
  useEffect(() => () => void ++newestRequestId.current, []);

  // APG: a pointer click outside the combobox closes the list.
  useEffect(() => {
    if (!open) return;
    const onPointerUp = (event: PointerEvent) => {
      if (!containerRef.current?.contains(event.target as Node)) close();
    };
    document.addEventListener("pointerup", onPointerUp);
    return () => document.removeEventListener("pointerup", onPointerUp);
  }, [open]);

  async function search(text: string) {
    setQuery(text);
    setActiveIndex(-1);
    // Editing the text after a pick means the filled-in address no longer matches it.
    if (formatShippingAddress(value) !== "") onChange(EMPTY_SHIPPING_ADDRESS);
    // Google's Data API sample: drop responses superseded by a newer request.
    const requestId = ++newestRequestId.current;
    if (!text) {
      setSuggestions([]);
      setOpen(false);
      return;
    }
    try {
      const { AutocompleteSessionToken, AutocompleteSuggestion } = await loadPlacesLibrary();
      // A session starts with the first keystroke and ends when a place's fields are fetched.
      sessionToken.current ??= new AutocompleteSessionToken();
      const response = await AutocompleteSuggestion.fetchAutocompleteSuggestions({
        input: text,
        sessionToken: sessionToken.current,
        includedRegionCodes: ["us"],
      });
      if (requestId !== newestRequestId.current) return;
      const predictions = response.suggestions.flatMap((s) => (s.placePrediction ? [s.placePrediction] : []));
      setSuggestions(predictions);
      setOpen(predictions.length > 0);
    } catch {
      if (requestId !== newestRequestId.current) return;
      setGoogleFailed(true);
      onChange({ ...EMPTY_SHIPPING_ADDRESS, street: text });
      revealFields(`${idPrefix}-street`);
    }
  }

  async function select(prediction: google.maps.places.PlacePrediction) {
    close();
    setQuery(prediction.text.toString());
    const requestId = ++newestRequestId.current;
    // The session ends with this selection; `toPlace()` carries its token to `fetchFields`.
    sessionToken.current = null;
    try {
      const address = await fetchShippingAddress(prediction);
      if (requestId !== newestRequestId.current) return;
      const next = { ...EMPTY_SHIPPING_ADDRESS, ...address };
      onChange(next);
      setQuery(addressLine(next));
      // Google: "Leave fields editable in case certain fields are missed from the match."
      if (!isCompleteShippingAddress(next)) revealFields(`${idPrefix}-${firstMissingField(next)}`);
    } catch {
      if (requestId !== newestRequestId.current) return;
      setGoogleFailed(true);
      revealFields(`${idPrefix}-street`);
    }
  }

  // Keyboard interaction from the APG "Editable Combobox With List Autocomplete" example.
  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.ctrlKey || event.shiftKey) return;
    const count = suggestions.length;
    switch (event.key) {
      case "ArrowDown":
        if (!count) return;
        event.preventDefault();
        setOpen(true);
        if (!event.altKey) setActiveIndex(open ? (activeIndex + 1) % count : 0);
        return;
      case "ArrowUp":
        if (!count) return;
        event.preventDefault();
        setOpen(true);
        if (!event.altKey || activeIndex >= 0) {
          setActiveIndex(open && activeIndex > 0 ? activeIndex - 1 : count - 1);
        }
        return;
      case "Enter":
        if (!open) return;
        event.preventDefault();
        if (activeIndex >= 0) void select(suggestions[activeIndex]);
        else close();
        return;
      case "Escape":
        event.preventDefault();
        if (open) close();
        else void search("");
        return;
      case "Tab":
        if (open && activeIndex >= 0) void select(suggestions[activeIndex]);
        else close();
        return;
      case "ArrowLeft":
      case "ArrowRight":
      case "Home":
      case "End":
        setActiveIndex(-1);
    }
  }

  if (showFields) {
    return (
      <div>
        <ShippingAddressFields idPrefix={idPrefix} value={value} onChange={onChange} />
        {googlePlacesEnabled && !googleFailed ? (
          <button
            type="button"
            onClick={showSearch}
            className="mt-2 text-sm text-wood-dark underline-offset-2 hover:underline"
          >
            Search for address
          </button>
        ) : null}
      </div>
    );
  }

  return (
    <div>
      <label className="block text-sm font-medium text-espresso" htmlFor={inputId}>
        Address
      </label>
      <div ref={containerRef} className="relative mt-2">
        <input
          id={inputId}
          type="text"
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={open}
          aria-controls={listboxId}
          aria-activedescendant={activeIndex >= 0 ? `${listboxId}-${activeIndex}` : undefined}
          placeholder="Search by street address or company name"
          // Suggestions come from Google, so turn off the browser's own autocomplete list.
          autoComplete="off"
          className="field-input"
          value={query}
          onChange={(event) => void search(event.target.value)}
          onKeyDown={onKeyDown}
          onClick={() => (open ? close() : setOpen(suggestions.length > 0))}
          onBlur={() => setActiveIndex(-1)}
        />
        <div
          hidden={!open}
          className="absolute z-20 mt-1 w-full overflow-hidden rounded-xl border border-stone-200 bg-white shadow-lg"
        >
          <ul id={listboxId} role="listbox" aria-label="Address suggestions">
            {suggestions.map((prediction, i) => (
              <li
                key={prediction.placeId}
                id={`${listboxId}-${i}`}
                role="option"
                aria-selected={i === activeIndex}
                onClick={() => void select(prediction)}
                // `outline-none` is a transparent outline that shows only in forced-colors (high contrast) mode.
                className="cursor-pointer px-3 py-2 text-sm text-espresso hover:bg-wood/10 aria-selected:bg-wood/10 aria-selected:outline-none aria-selected:-outline-offset-2"
              >
                {prediction.text.toString()}
              </li>
            ))}
          </ul>
          {/* Google Maps logo at its minimum height (16px), with its required clear space. */}
          <div className="flex justify-end px-[10px] pb-[5px] pt-[10px]">
            <Image src="/google/GoogleMaps_Logo_Gray.svg" alt="Google Maps" width={87} height={16} />
          </div>
        </div>
      </div>
      <button
        type="button"
        // After a pick, focus line 2, as Google's address form sample does, since matches omit suites.
        onClick={() =>
          revealFields(isCompleteShippingAddress(value) ? `${idPrefix}-street2` : `${idPrefix}-company`)
        }
        className="mt-2 text-sm text-wood-dark underline-offset-2 hover:underline"
      >
        Enter address manually
      </button>
    </div>
  );
}
