"use client";

import { useEffect, useRef, useState } from "react";
import { apiFetch } from "@/lib/api";
import { useListCombobox } from "@/lib/use-list-combobox";

export type Prospect = {
  id: number;
  name: string;
  email: string;
};

/**
 * Who the gift goes to. The form only supplies a name and email; on submit the API reuses the
 * seller's prospect with that same name and email, or adds a new one.
 */
export type Recipient = { name: string; email: string };

export const EMPTY_RECIPIENT: Recipient = { name: "", email: "" };

// CSV rows without an email get a placeholder address on this domain (IMPORT_NO_EMAIL_DOMAIN in
// api/app/main.py). It isn't a real address, so the form treats it as no email.
const IMPORT_NO_EMAIL_DOMAIN = "@no-email.closeandkeep.local";

/** The prospect's real email, or "" for a placeholder from a CSV row without one. */
export function prospectEmail(prospect: Prospect): string {
  return prospect.email.toLowerCase().endsWith(IMPORT_NO_EMAIL_DOMAIN) ? "" : prospect.email;
}

const SEARCH_DELAY_MS = 250;
const MAX_RESULTS = 8;

type RecipientSearchProps = {
  value: Recipient;
  onChange: (next: Recipient) => void;
  idPrefix: string;
};

/**
 * Recipient name and email. The name field is a combobox (WAI-ARIA APG "list autocomplete"),
 * like the address search: typing part of a name or email lists the seller's prospects, and
 * picking one fills in both fields. The last option keeps the typed name for someone new.
 */
export function RecipientSearch({ value, onChange, idPrefix }: RecipientSearchProps) {
  // Results are kept with the text they answer, so rows for older text are never shown or picked.
  // A prefilled name counts as answered, so opening the form doesn't search.
  const [found, setFound] = useState<{ text: string; rows: Prospect[] }>(() => ({
    text: value.name.trim(),
    rows: [],
  }));
  const newestRequestId = useRef(0);
  const nameId = `${idPrefix}-name`;
  const emailId = `${idPrefix}-email`;
  const listboxId = `${idPrefix}-suggestions`;
  const typed = value.name.trim();
  const searching = Boolean(typed) && found.text !== typed;
  const results = searching ? [] : found.rows;
  // The last option keeps the typed name for someone new.
  const optionCount = typed ? results.length + 1 : 0;
  const { open, setOpen, activeIndex, setActiveIndex, close, containerRef, onKeyDown } = useListCombobox({
    count: optionCount,
    onSelect: (index) => choose(index),
    onEscapeWhenClosed: () => editName(""),
  });

  // Ignore responses that arrive after unmount.
  useEffect(() => () => void ++newestRequestId.current, []);

  // Search the seller's prospects a moment after typing stops; drop superseded responses.
  useEffect(() => {
    const requestId = ++newestRequestId.current;
    if (!typed || found.text === typed) return;
    const timer = window.setTimeout(() => {
      const params = new URLSearchParams({ q: typed, limit: String(MAX_RESULTS) });
      apiFetch<Prospect[]>(`/prospects?${params}`, { errorMessage: "Unable to search prospects." })
        // Search only helps fill in a saved person; typing a name and email still works.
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

  function editName(name: string) {
    onChange({ ...value, name });
    setActiveIndex(-1);
    setOpen(Boolean(name.trim()));
  }

  /** Returns true when it moves focus to the email field. */
  function choose(index: number): boolean {
    close();
    const prospect = results[index];
    if (prospect) {
      // The picked name is its own answer, so it doesn't search again.
      setFound({ text: prospect.name.trim(), rows: [prospect] });
      const email = prospectEmail(prospect);
      onChange({ name: prospect.name, email });
      // Without a saved email, the seller types one next.
      if (!email) {
        document.getElementById(emailId)?.focus();
        return true;
      }
      return false;
    }
    // Someone new: keep the typed name and start the email over.
    onChange({ name: value.name, email: "" });
    document.getElementById(emailId)?.focus();
    return true;
  }

  return (
    <div className="grid gap-4 sm:grid-cols-2">
      <div>
        <label className="block text-sm font-medium text-espresso" htmlFor={nameId}>
          Recipient name
        </label>
        <div ref={containerRef} className="relative mt-2">
          <input
            id={nameId}
            type="text"
            role="combobox"
            aria-autocomplete="list"
            aria-expanded={open}
            aria-controls={listboxId}
            aria-activedescendant={activeIndex >= 0 ? `${listboxId}-${activeIndex}` : undefined}
            placeholder="Search by name or email"
            autoComplete="off"
            className="field-input"
            value={value.name}
            onChange={(event) => editName(event.target.value)}
            onKeyDown={onKeyDown}
            onClick={() => (open ? close() : setOpen(optionCount > 0 && !searching && results.length > 0))}
            onBlur={() => setActiveIndex(-1)}
            required
          />
          <div
            hidden={!open}
            className="absolute z-20 mt-1 w-full min-w-[18rem] overflow-hidden rounded-xl border border-stone-200 bg-white shadow-lg sm:w-[calc(200%+1rem)]"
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
                  <span className="max-w-[55%] shrink-0 truncate text-stone-500">
                    {prospectEmail(prospect) || "No email"}
                  </span>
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
      </div>
      <div>
        <label className="block text-sm font-medium text-espresso" htmlFor={emailId}>
          Recipient email
        </label>
        <input
          id={emailId}
          type="email"
          className="mt-2 field-input"
          value={value.email}
          onChange={(event) => onChange({ ...value, email: event.target.value })}
          placeholder="alex@company.com"
          autoComplete="off"
          required
        />
      </div>
    </div>
  );
}
