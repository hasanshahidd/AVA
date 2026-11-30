// Custom Tiptap extensions for the Word-style ribbon: font size (Tiptap 2 has no
// official one), paragraph formatting (line spacing, indent, shading, borders,
// styles gallery, text direction) and Find/Replace highlighting.
// Everything renders to inline style / plain attributes so the stored HTML looks
// the same in the ticket view, the portal and outbound email.
import { Extension } from "@tiptap/core";
import { Plugin, PluginKey } from "@tiptap/pm/state";
import { Decoration, DecorationSet } from "@tiptap/pm/view";
import type { Node as PMNode } from "@tiptap/pm/model";

declare module "@tiptap/core" {
  interface Commands<ReturnType> {
    fontSize: {
      setFontSize: (size: string) => ReturnType;
      unsetFontSize: () => ReturnType;
    };
    paragraphFormat: {
      setBlockAttrs: (attrs: Record<string, unknown>) => ReturnType;
    };
    rteSearch: {
      setSearch: (term: string, matchCase: boolean, current?: number) => ReturnType;
    };
  }
}

export const FontSize = Extension.create({
  name: "fontSize",
  addGlobalAttributes() {
    return [{
      types: ["textStyle"],
      attributes: {
        fontSize: {
          default: null,
          parseHTML: (el: HTMLElement) => el.style.fontSize || null,
          renderHTML: (a: Record<string, any>) => (a.fontSize ? { style: `font-size: ${a.fontSize}` } : {}),
        },
      },
    }];
  },
  addCommands() {
    return {
      setFontSize: (size: string) => ({ chain }) => chain().setMark("textStyle", { fontSize: size }).run(),
      unsetFontSize: () => ({ chain }) => chain().setMark("textStyle", { fontSize: null }).removeEmptyTextStyle().run(),
    };
  },
});

/** Word's built-in paragraph styles that aren't headings. */
export const BLOCK_STYLES: Record<string, string> = {
  nospacing: "margin-top: 0; margin-bottom: 0",
  title: "font-size: 26pt; line-height: 1.15; letter-spacing: -0.5pt; margin-bottom: 4pt",
  subtitle: "font-size: 14pt; color: #5a5a5a; letter-spacing: 0.5pt; margin-bottom: 8pt",
};
const BORDER = "1px solid #64748b";
export const BORDERS: Record<string, string> = {
  bottom: `border-bottom: ${BORDER}; padding-bottom: 2pt`,
  top: `border-top: ${BORDER}; padding-top: 2pt`,
  left: `border-left: ${BORDER}; padding-left: 4pt`,
  right: `border-right: ${BORDER}`,
  box: `border: ${BORDER}; padding-left: 4pt; padding-top: 2pt; padding-bottom: 2pt`,
};
const INDENT_STEP_IN = 0.5;

export const ParagraphFormat = Extension.create({
  name: "paragraphFormat",
  addGlobalAttributes() {
    return [{
      types: ["paragraph", "heading"],
      attributes: {
        lineHeight: {
          default: null,
          parseHTML: (el: HTMLElement) => el.style.lineHeight || null,
          renderHTML: (a: Record<string, any>) => (a.lineHeight ? { style: `line-height: ${a.lineHeight}` } : {}),
        },
        indent: {
          default: 0,
          parseHTML: (el: HTMLElement) => {
            const m = el.style.marginLeft;
            return m && m.endsWith("in") ? Math.max(0, Math.round(parseFloat(m) / INDENT_STEP_IN)) : 0;
          },
          renderHTML: (a: Record<string, any>) => (a.indent ? { style: `margin-left: ${a.indent * INDENT_STEP_IN}in` } : {}),
        },
        shading: {
          default: null,
          parseHTML: (el: HTMLElement) => el.style.backgroundColor || null,
          renderHTML: (a: Record<string, any>) => (a.shading ? { style: `background-color: ${a.shading}` } : {}),
        },
        border: {
          default: null,
          parseHTML: (el: HTMLElement) => el.getAttribute("data-border"),
          renderHTML: (a: Record<string, any>) =>
            a.border && BORDERS[a.border] ? { "data-border": a.border, style: BORDERS[a.border] } : {},
        },
        blockStyle: {
          default: null,
          parseHTML: (el: HTMLElement) => el.getAttribute("data-block-style"),
          renderHTML: (a: Record<string, any>) =>
            a.blockStyle && BLOCK_STYLES[a.blockStyle] ? { "data-block-style": a.blockStyle, style: BLOCK_STYLES[a.blockStyle] } : {},
        },
        dir: {
          default: null,
          parseHTML: (el: HTMLElement) => el.getAttribute("dir"),
          renderHTML: (a: Record<string, any>) => (a.dir ? { dir: a.dir } : {}),
        },
      },
    }];
  },
  addCommands() {
    return {
      setBlockAttrs: (attrs) => ({ chain }) =>
        chain().updateAttributes("paragraph", attrs).updateAttributes("heading", attrs).run(),
    };
  },
});

// ── Find / Replace ─────────────────────────────────────────────────────────
export type Match = { from: number; to: number };
type SearchState = { term: string; matchCase: boolean; current: number; matches: Match[]; decos: DecorationSet };
export const searchKey = new PluginKey<SearchState>("rteSearch");

/** Every occurrence of `term` inside a single textblock (matches never span paragraphs). */
export function findMatches(doc: PMNode, term: string, matchCase: boolean): Match[] {
  const out: Match[] = [];
  if (!term) return out;
  const needle = matchCase ? term : term.toLowerCase();
  doc.descendants((node, pos) => {
    if (!node.isTextblock) return true;
    let text = "";
    const map: number[] = [];
    node.forEach((child, offset) => {
      const s = child.isText ? child.text || "" : "￼";
      for (let i = 0; i < s.length; i++) map.push(pos + 1 + offset + (child.isText ? i : 0));
      text += s;
    });
    // shortcut: case-folding that changes string length (e.g. "İ") can shift offsets; fine for ticket text
    const hay = matchCase ? text : text.toLowerCase();
    for (let i = hay.indexOf(needle); i !== -1; i = hay.indexOf(needle, i + needle.length)) {
      out.push({ from: map[i], to: map[i + needle.length - 1] + 1 });
    }
    return false;
  });
  return out;
}

function build(doc: PMNode, term: string, matchCase: boolean, current: number): SearchState {
  const matches = findMatches(doc, term, matchCase);
  const cur = matches.length ? Math.min(Math.max(current, 0), matches.length - 1) : 0;
  const decos = DecorationSet.create(
    doc,
    matches.map((m, i) => Decoration.inline(m.from, m.to, { class: i === cur ? "rte-find rte-find-current" : "rte-find" })),
  );
  return { term, matchCase, current: cur, matches, decos };
}

export const Search = Extension.create({
  name: "rteSearch",
  addCommands() {
    return {
      setSearch: (term, matchCase, current = 0) => ({ tr, dispatch }) => {
        if (dispatch) tr.setMeta(searchKey, { term, matchCase, current });
        return true;
      },
    };
  },
  addProseMirrorPlugins() {
    return [
      new Plugin<SearchState>({
        key: searchKey,
        state: {
          init: (_, state) => build(state.doc, "", false, 0),
          apply: (tr, prev) => {
            const meta = tr.getMeta(searchKey) as { term: string; matchCase: boolean; current: number } | undefined;
            if (meta) return build(tr.doc, meta.term, meta.matchCase, meta.current);
            if (tr.docChanged && prev.term) return build(tr.doc, prev.term, prev.matchCase, prev.current);
            return prev;
          },
        },
        props: { decorations: (state) => searchKey.getState(state)?.decos },
      }),
    ];
  },
});
