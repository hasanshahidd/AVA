// Unsaved-form drafts kept in sessionStorage (this tab only), so an accidental close, browser Back or
// reload of a long form can be restored. Pure helpers: no React, so scripts/helpdesk-nav.selftest.mjs
// can check them in node. Private file: not a route.

const PREFIX = "hd:draft:";

const plainText = (html: string) =>
  html.replace(/<[^>]*>/g, " ").replace(/&nbsp;|&#160;/g, " ").trim();

/** True when any of `keys` holds something the user typed (editor HTML with no text counts as empty). */
export function draftHasContent(d: Record<string, unknown> | null | undefined, keys: readonly string[]): boolean {
  if (!d) return false;
  return keys.some((k) => {
    const v = d[k];
    if (typeof v === "string") return plainText(v) !== "";
    if (Array.isArray(v)) return v.length > 0;
    if (v && typeof v === "object") return Object.values(v).some((x) => x != null && String(x).trim() !== "" && x !== false);
    return false;
  });
}

// Storage can be unavailable (private mode, quota, server render): a draft is a convenience, never an error.
export function loadDraft<T>(key: string): T | null {
  try {
    const raw = window.sessionStorage.getItem(PREFIX + key);
    return raw ? (JSON.parse(raw) as T) : null;
  } catch {
    return null;
  }
}

export function saveDraft(key: string, json: string): void {
  try { window.sessionStorage.setItem(PREFIX + key, json); } catch { /* storage full or blocked */ }
}

export function clearDraft(key: string): void {
  try { window.sessionStorage.removeItem(PREFIX + key); } catch { /* storage blocked */ }
}
