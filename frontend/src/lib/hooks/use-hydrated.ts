"use client";

import { useEffect, useState } from "react";

/**
 * True only after the component has mounted in the browser.
 *
 * Client-fetched values (readiness, sync-proxy status, …) can already be in the
 * TanStack Query cache by the time React hydrates the server HTML, which React
 * reports as "server rendered text didn't match the client". Gate such text on
 * this flag so the first client render is identical to the server render; the
 * real value appears in the very next render.
 */
export function useHydrated(): boolean {
  const [hydrated, setHydrated] = useState(false);
  useEffect(() => setHydrated(true), []);
  return hydrated;
}
