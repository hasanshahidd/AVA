"use client";

// Keeps an open form's values in sessionStorage while it is open and restores them when it opens
// again (after browser Back, a reload or an accidental close). Private file: not a route.
import { useEffect, useRef, useState } from "react";
import { clearDraft, draftHasContent, loadDraft, saveDraft } from "./_draft";

export function useSessionDraft<D extends Record<string, unknown>>(
  key: string,
  open: boolean,
  draft: D,
  contentKeys: readonly string[],
  apply: (d: D) => void,
) {
  const [hydrated, setHydrated] = useState(false);
  const [restored, setRestored] = useState(false);
  const applyRef = useRef(apply);
  applyRef.current = apply;

  // restore once per opening; hydrated flips in the same batch, so the saver below never
  // writes the empty pre-restore values over the stored draft
  useEffect(() => {
    if (!open) { setHydrated(false); setRestored(false); return; }
    const d = loadDraft<D>(key);
    if (d && draftHasContent(d, contentKeys)) { applyRef.current(d); setRestored(true); }
    setHydrated(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, key]);

  const json = JSON.stringify(draft);
  useEffect(() => {
    if (!open || !hydrated) return;
    if (draftHasContent(draft, contentKeys)) saveDraft(key, json);
    else clearDraft(key);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, hydrated, key, json]);

  return {
    restored,
    hasContent: draftHasContent(draft, contentKeys),
    clear: () => { clearDraft(key); setRestored(false); },
  };
}
