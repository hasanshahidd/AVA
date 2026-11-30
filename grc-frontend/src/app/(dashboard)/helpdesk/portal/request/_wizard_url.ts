// The "Request something" wizard's position in the URL (?step=&cat=&svc=&item=), so browser Back goes to the
// previous step and a reload stays on the same step. Pure: checked by scripts/helpdesk-nav.selftest.mjs.
import { withParams } from "@/lib/queryString";

export type WizardPos = { step: number; cat: string | null; svc: string | null; item: string | null };

export const LAST_STEP = 5; // Category, Service, Request, Details, Who & when, Review

export function readWizard(search: string): WizardPos {
  const p = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
  const n = Number(p.get("step"));
  const step = Number.isInteger(n) ? Math.min(Math.max(n, 0), LAST_STEP) : 0;
  return { step, cat: p.get("cat") || null, svc: p.get("svc") || null, item: p.get("item") || null };
}

/** `search` with the wizard keys rewritten (step 0 and empty keys are left out); other params are kept. */
export function wizardSearch(search: string, w: WizardPos): string {
  return withParams(search, {
    step: w.step > 0 ? String(w.step) : null,
    cat: w.cat,
    svc: w.svc,
    item: w.item,
  });
}
