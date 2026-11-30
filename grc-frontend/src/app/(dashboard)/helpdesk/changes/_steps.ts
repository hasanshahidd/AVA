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

const LEAD = /^\s*(\d+)[.)]\s+/;
const INLINE_TAG = /^<\/?(p|ol|ul|li|br|strong|em|b|i|u|s|code|span|a|mark)\b/i;

/** One line cut at "2. … 3. …" markers that count up by one, so "version 2. Then" is not a step.
 *  `from` is the number the first step has lost (a lone list item whose "1." the editor took), else null. */
function cutSteps(line: string, from: number | null): string[] {
  const lead = LEAD.exec(line);
  if (!lead && from === null) return [line.replace(/^\s*[-*•]\s+/, "").trim()];
  let next = lead ? Number(lead[1]) + 1 : from! + 1;
  let rest = lead ? line.slice(lead[0].length) : line;
  const out: string[] = [];
  for (let m = new RegExp(`\\s${next}[.)]\\s+`).exec(rest); m; m = new RegExp(`\\s${next}[.)]\\s+`).exec(rest)) {
    out.push(rest.slice(0, m.index));
    rest = rest.slice(m.index + m[0].length);
    next++;
  }
  return [...out, rest].map((s) => s.trim()).filter(Boolean);
}

/** The lines of plan HTML made only of paragraphs / one list (and <br>), or null for anything richer. */
function htmlLines(t: string): string[] | null {
  if ((t.match(/<[^>]+>/g) || []).some((tag) => !INLINE_TAG.test(tag))) return null;
  if ((t.match(/<(ol|ul)\b/gi) || []).length > 1) return null;
  const blocks = t.match(/<(p|li)\b[^>]*>[\s\S]*?<\/\1>/gi) || [];
  if (t.replace(/<(p|li)\b[^>]*>[\s\S]*?<\/\1>/gi, "").replace(/<\/?(ol|ul)\b[^>]*>/gi, "").trim()) return null;
  return blocks.flatMap((b) => b.replace(/^<(p|li)\b[^>]*>|<\/(p|li)>$/gi, "").split(/<br\s*\/?>/i));
}

/** deploy 4 / qa5 A3: the plan as HTML for display, its steps as a real numbered list, whether they were saved as
 *  plain text ("1. … 2. …", one per line), numbered paragraphs, or one list item holding "a. 2. b. 3. c".
 *  `perLine`: a plan, where every line is a step even unnumbered. Anything richer is returned unchanged. */
export function planHtml(text: string | null | undefined, perLine = false): string {
  const t = (text || "").trim();
  const html = /<[a-z][\s\S]*>/i.test(t);
  const lines = (html ? htmlLines(t) : t.split(/\r?\n/).map(esc))?.map((l) => l.trim()).filter(Boolean);
  if (!lines) return t;
  const loneItem = html && (t.match(/<li\b/gi) || []).length === 1 && /^<ol\b/i.test(t) ? 1 : null;
  const numbered = lines.every((l) => LEAD.test(l));
  const steps = lines.length === 1 ? cutSteps(lines[0], loneItem)
    : perLine || numbered ? lines.flatMap((l) => cutSteps(l, null)) : [];
  if (steps.length >= 2) return `<ol>${steps.map((x) => `<li>${x}</li>`).join("")}</ol>`;
  return html ? t : stepsAsHtml(t);
}
