// Which AI / knowledge-base suggestions "Fill with AI" writes straight into a form (owner 2026-11-30: fill
// automatically, never over what the person typed). Pure, so it is self-checked in node:
// scripts/aiFill.selfcheck.mjs. Private file: not a route.

export type FillValue = string | number | boolean | null;
export type FillSuggestion = { field: string; value: FillValue; source?: string };

export const normFill = (v: unknown): string =>
  v === null || v === undefined ? "" : typeof v === "boolean" ? String(v) : String(v).trim();

/**
 * A field is filled when it is empty, still holds the value an earlier fill wrote, or (a NEW form only) still holds
 * the value the form opened with (a default nobody chose). A field the person typed or changed, a field whose fill
 * they undid, or one that already holds the suggested value is left alone.
 *   current  the form's values now        initial  the values it opened with
 *   filled   field -> value this panel wrote (normalised)    undone  fields the person undid
 */
export function autoFillable<S extends FillSuggestion>(sugs: S[], o: {
  current: Record<string, unknown>; initial: Record<string, string>; filled: Record<string, string>;
  undone: ReadonlySet<string>; fresh: boolean;
}): S[] {
  return sugs.filter((s) => {
    if (o.undone.has(s.field)) return false;
    const cur = normFill(o.current[s.field]);
    if (cur === normFill(s.value)) return false;
    if (cur === "") return true;
    if (s.field in o.filled && cur === o.filled[s.field]) return true;
    return o.fresh && cur === (o.initial[s.field] ?? "");
  });
}

/**
 * deploy 4: what Undo puts back, read when the fill happens (not later, when the form already holds the AI's value).
 * A field filled before keeps its first "before", so Undo after two fills still returns the person's own value.
 */
export function fillBefore<T>(fields: string[], current: Record<string, T>, filled: Record<string, { before: T }>,
  empty: T): Record<string, T> {
  return Object.fromEntries(fields.map((k) => [k, k in filled ? filled[k].before : (current[k] ?? empty)]));
}
