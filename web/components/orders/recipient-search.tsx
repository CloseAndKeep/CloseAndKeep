"use client";

import { useEffect, useRef, useState } from "react";
import { apiFetch } from "@/lib/api";
import { useListCombobox } from "@/lib/use-list-combobox";

export type Prospect = {
  id: number;
  name: string;
  email: string;
};

/** Who the gift goes to: a saved prospect, or a new person added when the order is submitted. */
export type Recipient =
  | { kind: "prospect"; prospect: Prospect }
  | { kind: "new"; name: string; email: string }
  | null;

const SEARCH_DELAY_MS = 250;
const MAX_RESULTS = 8;

type RecipientSearchProps = {
  value: Recipient;
  onChange: (next: Recipient) => void;
  /** Called on every keystroke in the search box. */
  onType?: () => void;
  idPrefix: string;
};

/**
 * Pick the recipient by typing part of a name or email, like the address search: a combobox
 * (WAI-ARIA APG "list autocomplete") over the seller's prospects, with a last option to add
 * someone new by name and email.
 */
export function RecipientSearch({ value, onChange, onType, idPrefix }: RecipientSearchProps) {
  const initialProspect = value?.kind === "prospect" ? value.prospect : null;
  const [query, setQuery] = useState(initialProspect?.name ?? "");
  // Results are kept with the text they answer, so rows for older text are never shown or picked.
  const [found, setFound] = useState<{ text: string; rows: Prospect[] }>(
    initialProspect ? { text: initialProspect.name.trim(), rows: [initialProspect] } : { text: "", rows: [] },
  );
  const newestRequestId = useRef(0);
  const focusAfterSwitch = useRef<string | null>(null);
  const inputId = `${idPrefix}-search`;
  const listboxId = `${idPrefix}-suggestions`;
  const typed = query.trim();
  const searching = Boolean(typed) && found.text !== typed;
  const results = searching ? [] : found.rows;
  // The last option adds the typed text as a new person.
  const optionCount = typed ? results.length + 1 : 0;
  const { open, setOpen, activeIndex, setActiveIndex, close, containerRef, onKeyDown } = useListCombobox({
    count: optionCount,
    onSelect: (index) => choose(index),
    onEscapeWhenClosed: () => edit(""),
  });

  useEffect(() => {
    if (!focusAfterSwitch.current) return;
    document.getElementById(focusAfterSwitch.current)?.focus();
    focusAfterSwitch.current = null;
  }, [value?.kind]);

  // Ignore responses that arrive after unmount.
  useEffect(() => () => void ++newestRequestId.current, []);

  // Search the seller's prospects a moment after typing stops; drop superseded responses.
  useEffect(() => {
    const requestId = ++newestRequestId.current;
    if (!typed || found.text === typed) return;
    const timer = window.setTimeout(() => {
      const params = new URLSearchParams({ q: typed, limit: String(MAX_RESULTS) });
      apiFetch<Prospect[]>(`/prospects?${params}`, { errorMessage: "Unable to search prospects." })
        // Search only helps pick a saved person; adding someone new still works.
        .catch(() => [] as Prospect[])
        .then((rows) => {
          if (requestId !== newestRequestId.current) return;
          setFound({ text: typed, rows });
          // The highlighted row may now be a different person, so start over.
          setActiveIndex(-1);
        });
    }, SEARCH_DELAY_MS);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [typed]);

  function edit(text: string) {
    onType?.();
    setQuery(text);
    setActiveIndex(-1);
    setOpen(Boolean(text.trim()));
    // Editing the text after a pick means the picked person no longer matches it.
    if (value?.kind === "prospect") onChange(null);
  }

  /** Returns true when it moves focus to the new-recipient email field. */
  function choose(index: number): boolean {
    close();
    const prospect = results[index];
    if (prospect) {
      setQuery(prospect.name);
      // The picked name is its own answer, so it doesn't search again.
      setFound({ text: prospect.name.trim(), rows: [prospect] });
      onChange({ kind: "prospect", prospect });
      return false;
    }
    focusAfterSwitch.current = `${idPrefix}-email`;
    onChange({ kind: "new", name: typed, email: "" });
    return true;
  }

  function searchAgain() {
    setQuery("");
    focusAfterSwitch.current = inputId;
    onChange(null);
  }

  if (value?.kind === "new") {
    return (
      <div>
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label className="block text-sm font-medium text-espresso" htmlFor={`${idPrefix}-name`}>
              Recipient name
            </label>
            <input
              id={`${idPrefix}-name`}
              className="mt-2 field-input"
              value={value.name}
              onChange={(e) => onChange({ ...value, name: e.target.value })}
              placeholder="Alex Rivera"
              autoComplete="off"
              required
            />
          </div>
          <div>
            <label className="block text-sm font-medium text-espresso" htmlFor={`${idPrefix}-email`}>
              Recipient email
            </label>
            <input
              id={`${idPrefix}-email`}
              type="email"
              className="mt-2 field-input"
              value={value.email}
              onChange={(e) => onChange({ ...value, email: e.target.value })}
              placeholder="alex@company.com"
              autoComplete="off"
              required
            />
          </div>
        </div>
        <p className="mt-2 text-xs text-stone-500">We add them to your prospects when you submit the order.</p>
        <button
          type="button"
          onClick={searchAgain}
          className="mt-2 text-sm text-wood-dark underline-offset-2 hover:underline"
        >
          Search your prospects instead
        </button>
      </div>
    );
  }

  const picked = value?.kind === "prospect" ? value.prospect : null;
  return (
    <div>
      <label className="block text-sm font-medium text-espresso" htmlFor={inputId}>
        Recipient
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
          aria-describedby={picked ? `${idPrefix}-picked` : undefined}
          placeholder="Search by name or email"
          autoComplete="off"
          className="field-input"
          value={query}
          onChange={(event) => edit(event.target.value)}
          onKeyDown={onKeyDown}
          onClick={() => (open ? close() : setOpen(optionCount > 0 && !picked))}
          onBlur={() => setActiveIndex(-1)}
          required
        />
        <div
          hidden={!open}
          className="absolute z-20 mt-1 w-full overflow-hidden rounded-xl border border-stone-200 bg-white shadow-lg"
        >
          {searching ? (
            <p className="px-3 pt-2 text-sm text-stone-500" aria-live="polite">
              Searching…
            </p>
          ) : null}
          <ul id={listboxId} role="listbox" aria-label="Recipients" aria-busy={searching}>
            {results.map((prospect, i) => (
              <li
                key={prospect.id}
                id={`${listboxId}-${i}`}
                role="option"
                aria-selected={i === activeIndex}
                onClick={() => choose(i)}
                className="flex cursor-pointer items-baseline gap-3 px-3 py-2 text-sm text-espresso hover:bg-wood/10 aria-selected:bg-wood/10 aria-selected:outline-none aria-selected:-outline-offset-2"
              >
                <span className="min-w-0 flex-1 truncate">{prospect.name}</span>
                <span className="max-w-[55%] shrink-0 truncate text-stone-500">{prospect.email}</span>
              </li>
            ))}
            <li
              id={`${listboxId}-${results.length}`}
              role="option"
              aria-selected={activeIndex === results.length}
              onClick={() => choose(results.length)}
              className="cursor-pointer border-t border-stone-100 px-3 py-2 text-sm text-wood-dark hover:bg-wood/10 aria-selected:bg-wood/10 aria-selected:outline-none aria-selected:-outline-offset-2"
            >
              + Add &ldquo;{typed}&rdquo; as a new recipient
            </li>
          </ul>
        </div>
      </div>
      {picked ? (
        <p id={`${idPrefix}-picked`} className="mt-1 text-xs text-stone-500">
          {picked.email}
        </p>
      ) : null}
    </div>
  );
}
