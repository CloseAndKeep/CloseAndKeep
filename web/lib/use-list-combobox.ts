"use client";

import { KeyboardEvent, useEffect, useRef, useState } from "react";

type ListComboboxOptions = {
  /** How many options the list shows right now. */
  count: number;
  /**
   * Called when an option is chosen with Enter, Tab or a click. Return true when it moves focus
   * itself, so Tab doesn't move it again.
   */
  onSelect: (index: number) => boolean | void;
  /** Escape on a closed list. The APG example clears the text. */
  onEscapeWhenClosed: () => void;
};

/**
 * Open state, the highlighted option and keyboard handling for an editable combobox, from the
 * WAI-ARIA APG "Editable Combobox With List Autocomplete" example. The caller owns the text,
 * the options and the markup.
 */
export function useListCombobox({ count, onSelect, onEscapeWhenClosed }: ListComboboxOptions) {
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(-1);
  const containerRef = useRef<HTMLDivElement>(null);

  function close() {
    setOpen(false);
    setActiveIndex(-1);
  }

  // APG: a pointer click outside the combobox closes the list.
  useEffect(() => {
    if (!open) return;
    const onPointerUp = (event: PointerEvent) => {
      if (!containerRef.current?.contains(event.target as Node)) close();
    };
    document.addEventListener("pointerup", onPointerUp);
    return () => document.removeEventListener("pointerup", onPointerUp);
  }, [open]);

  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.ctrlKey || event.shiftKey) return;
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
        if (activeIndex >= 0) onSelect(activeIndex);
        else close();
        return;
      case "Escape":
        event.preventDefault();
        if (open) close();
        else onEscapeWhenClosed();
        return;
      case "Tab":
        if (open && activeIndex >= 0) {
          if (onSelect(activeIndex) === true) event.preventDefault();
        } else close();
        return;
      case "ArrowLeft":
      case "ArrowRight":
      case "Home":
      case "End":
        setActiveIndex(-1);
    }
  }

  return { open, setOpen, activeIndex, setActiveIndex, close, containerRef, onKeyDown };
}
