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
