// r14 Resolve helpers (pure, so scripts/ticketView.selfcheck.mjs checks them in node). Private file: not a route.

/** Visible text of editor HTML or markdown-ish text. */
export const plainText = (v: string) =>
  (v || "").replace(/<[^>]*>/g, " ").replace(/&nbsp;|&#160;/g, " ").replace(/&amp;/g, "&").replace(/\s+/g, " ").trim();

/** Under this many typed characters an AI draft replaces the notes (after a one-line confirm). */
export const REPLACE_UNDER = 40;

/** What "Fill with AI" does with its notes draft: fill an empty box, ask before replacing a few words, or offer
 *  "Insert AI draft below" when the person wrote real notes. */
export function aiNotesAction(current: string): "fill" | "ask" | "insert" {
  const n = plainText(current).length;
  return n === 0 ? "fill" : n < REPLACE_UNDER ? "ask" : "insert";
}

/** The numbered / bulleted steps a description carries (e.g. a vulnerability's remediation), at most `max`. */
export function remediationSteps(description: string, max = 6): string[] {
  const text = (description || "")
    .replace(/<\/(p|li|div|h\d)>|<br\s*\/?>/gi, "\n").replace(/<li[^>]*>/gi, "\n- ").replace(/<[^>]*>/g, "")
    .replace(/&nbsp;/g, " ").replace(/&amp;/g, "&").replace(/&lt;/g, "<").replace(/&gt;/g, ">");
  return text.split(/\r?\n/)
    .map((l) => l.trim().match(/^(?:\d+[.)]|[-*•])\s+(.{3,})$/)?.[1]?.replace(/[*`]/g, "").trim())
    .filter((x): x is string => !!x)
    .slice(0, max);
}
