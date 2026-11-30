// Editor operations behind the ribbon buttons that Tiptap doesn't ship:
// change case, sort, grow/shrink font, format painter, multilevel numbering.
import type { Editor } from "@tiptap/react";
import type { Mark, Node as PMNode } from "@tiptap/pm/model";
import { Fragment } from "@tiptap/pm/model";
import { TextSelection } from "@tiptap/pm/state";

// ── Change case ────────────────────────────────────────────────────────────
export type CaseMode = "sentence" | "lower" | "upper" | "title" | "toggle";
export const CASE_LABELS: Record<CaseMode, string> = {
  sentence: "Sentence case.",
  lower: "lowercase",
  upper: "UPPERCASE",
  title: "Capitalize Each Word",
  toggle: "tOGGLE cASE",
};

export function applyCase(text: string, mode: CaseMode): string {
  switch (mode) {
    case "lower": return text.toLowerCase();
    case "upper": return text.toUpperCase();
    case "title": return text.toLowerCase().replace(/(^|[\s\-([{"'/])([^\s\-([{"'/])/g, (_, p, c) => p + c.toUpperCase());
    case "toggle": return Array.from(text).map((c) => (c === c.toUpperCase() ? c.toLowerCase() : c.toUpperCase())).join("");
    case "sentence":
    default: return text.toLowerCase().replace(/(^\s*|[.!?]\s+)(\S)/g, (_, p, c) => p + c.toUpperCase());
  }
}

/** Re-case the selected text in place, keeping every mark (bold, colour...) on it. */
export function changeCase(editor: Editor, mode: CaseMode): void {
  const { state, view } = editor;
  const { from, to, empty } = state.selection;
  if (empty) return;
  const segs: { from: number; to: number; text: string }[] = [];
  state.doc.nodesBetween(from, to, (node, pos) => {
    if (!node.isText || !node.text) return;
    const s = Math.max(from, pos);
    const e = Math.min(to, pos + node.nodeSize);
    if (e > s) segs.push({ from: s, to: e, text: node.text.slice(s - pos, e - pos) });
  });
  if (!segs.length) return;
  // Transform the whole run at once so sentence boundaries see across bold/italic splits.
  const joined = segs.map((x) => x.text).join("");
  const out = applyCase(joined, mode);
  let parts: string[];
  if (out.length === joined.length) {
    let i = 0;
    parts = segs.map((x) => { const p = out.slice(i, i + x.text.length); i += x.text.length; return p; });
  } else {
    parts = segs.map((x) => applyCase(x.text, mode));
  }
  const tr = state.tr;
  for (let i = segs.length - 1; i >= 0; i--) {
    if (parts[i] !== segs[i].text) tr.insertText(parts[i], segs[i].from, segs[i].to);
  }
  tr.setSelection(TextSelection.create(tr.doc, from, tr.mapping.map(to)));
  view.dispatch(tr);
  view.focus();
}

// ── Sort A→Z ───────────────────────────────────────────────────────────────
/** Sort the selected paragraphs or list items alphabetically (Word's Sort Text).
 *  With the cursor inside a list and nothing else selected, the whole list is sorted. */
export function sortSelection(editor: Editor, descending = false): boolean {
  const { state, view } = editor;
  const { $from, $to } = state.selection;
  let range = $from.blockRange($to);
  if (!range) return false;
  if (range.endIndex - range.startIndex < 2) {
    // single block: widen to the enclosing list, if any
    for (let d = $from.depth; d > 0; d--) {
      const n = $from.node(d);
      if (/list/i.test(n.type.name) && n.childCount > 1) {
        const start = $from.before(d);
        const $s = state.doc.resolve(start + 1);
        const $e = state.doc.resolve(start + n.nodeSize - 1);
        range = $s.blockRange($e);
        break;
      }
    }
  }
  if (!range || range.endIndex - range.startIndex < 2) return false;
  const kids: PMNode[] = [];
  for (let i = range.startIndex; i < range.endIndex; i++) kids.push(range.parent.child(i));
  const sorted = [...kids].sort((a, b) =>
    a.textContent.localeCompare(b.textContent, undefined, { numeric: true, sensitivity: "base" }) * (descending ? -1 : 1));
  const tr = state.tr.replaceWith(range.start, range.end, Fragment.fromArray(sorted));
  view.dispatch(tr.scrollIntoView());
  view.focus();
  return true;
}

// ── Font size ──────────────────────────────────────────────────────────────
export const FONT_SIZES = [8, 9, 10, 10.5, 11, 12, 14, 16, 18, 20, 22, 24, 26, 28, 36, 48, 72];
export const DEFAULT_PT = 11;

export function currentPt(editor: Editor): number {
  const raw = editor.getAttributes("textStyle").fontSize as string | undefined;
  if (!raw) return DEFAULT_PT;
  const n = parseFloat(raw);
  if (raw.endsWith("px")) return Math.round(n * 0.75 * 2) / 2;
  return isNaN(n) ? DEFAULT_PT : n;
}

export function stepSize(editor: Editor, dir: 1 | -1): void {
  const cur = currentPt(editor);
  const next = dir > 0 ? FONT_SIZES.find((s) => s > cur) ?? cur + 10 : [...FONT_SIZES].reverse().find((s) => s < cur) ?? Math.max(1, cur - 1);
  editor.chain().focus().setFontSize(`${next}pt`).run();
}

// ── Format painter ─────────────────────────────────────────────────────────
/** The character formatting at the start of the selection. */
export function captureMarks(editor: Editor): readonly Mark[] {
  const { state } = editor;
  const { from, empty, $from } = state.selection;
  if (!empty) {
    const n = state.doc.nodeAt(from);
    if (n && n.isText) return n.marks;
  }
  return state.storedMarks || $from.marks();
}

/** Replace the formatting of the current selection with `marks`. */
export function paintMarks(editor: Editor, marks: readonly Mark[]): void {
  const { state, view } = editor;
  const { from, to, empty } = state.selection;
  if (empty) return;
  const tr = state.tr.removeMark(from, to);
  marks.forEach((m) => tr.addMark(from, to, m));
  view.dispatch(tr);
}

// ── Multilevel list ────────────────────────────────────────────────────────
const LEVEL_TYPES = ["1", "a", "i"];
/** Number the list at the cursor 1 / a / i by nesting depth (Word's multilevel list). */
export function multilevelList(editor: Editor): void {
  if (!editor.isActive("orderedList")) editor.chain().focus().toggleOrderedList().run();
  const { state, view } = editor;
  const { $from } = state.selection;
  let outer = -1;
  for (let d = 1; d <= $from.depth; d++) {
    if ($from.node(d).type.name === "orderedList") { outer = d; break; }
  }
  if (outer < 0) return;
  const start = $from.before(outer);
  const root = $from.node(outer);
  const tr = state.tr;
  const visit = (node: PMNode, pos: number, level: number) => {
    if (node.type.name === "orderedList") {
      tr.setNodeMarkup(pos, undefined, { ...node.attrs, type: LEVEL_TYPES[level % LEVEL_TYPES.length] });
      level += 1;
    }
    node.forEach((child, offset) => visit(child, pos + 1 + offset, level));
  };
  visit(root, start, 0);
  view.dispatch(tr);
  view.focus();
}
