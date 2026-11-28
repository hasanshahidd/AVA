"use client";

/**
 * AI-ranked help articles for what a requester is typing (ai-kb), via
 * POST /helpdesk/portal/kb/suggest. Returns `fallback` (the page's own keyword
 * match) until the AI answers and whenever it is off, slow or failing. Debounced
 * 800 ms; a newer keystroke cancels the call in flight; gives up after 12 s.
 */
import { useEffect, useState } from "react";
import { apiClient } from "@/lib/api";

const DEBOUNCE_MS = 800;
const TIMEOUT_MS = 12_000;
const MIN_CHARS = 4;

export function useAiKbSuggestions<T = any>(text: string, fallback: T[]): T[] {
  const [ai, setAi] = useState<T[] | null>(null);
  const q = text.trim().slice(0, 4000);
  useEffect(() => {
    if (q.length < MIN_CHARS) { setAi(null); return; }
    const ctl = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const r = await apiClient.post("/helpdesk/portal/kb/suggest", { text: q }, { signal: ctl.signal, timeout: TIMEOUT_MS });
        setAi(r.data?.ai && Array.isArray(r.data.articles) ? r.data.articles : null);
      } catch { /* cancelled, slow or failed: the keyword match stays */ }
    }, DEBOUNCE_MS);
    return () => { clearTimeout(timer); ctl.abort(); };
  }, [q]);
  return ai ?? fallback;
}
