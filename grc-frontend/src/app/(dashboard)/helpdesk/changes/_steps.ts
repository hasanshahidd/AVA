// r13 (prod #21): the AI change plan came back as "1. Back up … 2. Stop … 3. Patch …" in one paragraph.
// Split numbered steps so they show (and save) one per line. Pure: checked by scripts/helpdesk-flows.selfcheck.mjs.

/** The numbered steps in a plain-text plan ("1." / "2)" markers, on one line or many); [] when it isn't a list. */
export function planSteps(text: string | null | undefined): string[] {
  const t = (text || "").trim();
  if (!/^\s*1[.)]\s/.test(t)) return [];
  const steps = t.split(/(?:^|\s+)\d+[.)]\s+/).map((s) => s.trim()).filter(Boolean);
  return steps.length >= 2 ? steps : [];
}

const esc = (v: string) => v.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

/** For the rich editor: a numbered list when the text is one, else the text unchanged. */
export const stepsAsHtml = (text: string): string => {
  const s = planSteps(text);
  return s.length ? `<ol>${s.map((x) => `<li>${esc(x)}</li>`).join("")}</ol>` : text;
};

const NUMBERED_P = /^<p[^>]*>\s*\d+[.)]\s+([\s\S]*?)<\/p>$/i;

/** deploy 4: the plan as HTML for display, numbered steps as a real list, whether they were saved as plain text
 *  ("1. … 2. …") or as numbered paragraphs (<p>1. …</p><p>2. …</p>). Anything else is returned unchanged. */
export function planHtml(text: string | null | undefined): string {
  const t = (text || "").trim();
  if (!/<[a-z][\s\S]*>/i.test(t)) return stepsAsHtml(t);
  const paras = t.match(/<p[^>]*>[\s\S]*?<\/p>/gi) || [];
  if (paras.length < 2 || paras.join("") !== t.replace(/>\s+</g, "><")) return t;
  const items = paras.map((p) => p.match(NUMBERED_P)?.[1]);
  return items.every((x) => x !== undefined) ? `<ol>${items.map((x) => `<li>${x}</li>`).join("")}</ol>` : t;
}
