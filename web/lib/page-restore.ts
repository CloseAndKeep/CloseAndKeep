"use client";

import { useEffect } from "react";

/**
 * Reload the page when the browser restores it from the back/forward cache, so a form left
 * mid-submit (button disabled, on its way to Stripe) never comes back frozen.
 */
export function useReloadOnPageRestore(): void {
  useEffect(() => {
    function reloadIfRestored(event: PageTransitionEvent) {
      if (event.persisted) window.location.reload();
    }
    window.addEventListener("pageshow", reloadIfRestored);
    return () => window.removeEventListener("pageshow", reloadIfRestored);
  }, []);
}
