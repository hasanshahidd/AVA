// Content helpers shared by RichEditor and RichView.
//
// Help Desk fields used to store plain text (most) or Markdown (KB articles, some
// integration descriptions). The editor now stores sanitized HTML. Old values are
// never rewritten in the DB: they are detected here and converted only when they
// are loaded into the editor (and only saved back as HTML if the user edits them).
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

/** HTML produced by the editor (or an HTML email) starts with a known tag. Short
 *  inline tags (<a>, <b>...) are left out so text like "<a few errors>" stays text. */
const HTML_START = /^\s*<(!doctype|html|head|body|meta|style|p|h[1-6]|ul|ol|li|div|table|blockquote|pre|hr|img|span|strong|em|br|mark|sub|sup|code|center|font)[\s>/]/i;

export function isHtml(value: string | null | undefined): boolean {
  return !!value && HTML_START.test(value);
}

/** True when the HTML carries no text and no embedded content. */
export function isEmptyHtml(html: string): boolean {
  if (/<(img|hr|table)\b/i.test(html)) return false;
  return !html.replace(/<[^>]*>/g, "").replace(/&nbsp;/g, " ").trim();
}

const escapeHtml = (s: string) =>
  s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

/** Plain text -> paragraphs: blank lines split paragraphs, single newlines become <br>. */
export function textToHtml(text: string): string {
  return text
    .replace(/\r\n?/g, "\n")
    .split(/\n{2,}/)
    .map((para) => `<p>${escapeHtml(para).replace(/\n/g, "<br>")}</p>`)
    .join("");
}

/** Markdown -> HTML with the same renderer the KB pages display it with (raw HTML
 *  inside the Markdown stays escaped, exactly as react-markdown shows it today). */
export function markdownToHtml(md: string): string {
  return renderToStaticMarkup(createElement(ReactMarkdown, { remarkPlugins: [remarkGfm] }, md));
}

const LIST_ITEM = /^\s{0,3}(?:\d+[.)]|[-*+])\s+/;
const BOLD_LEAD = /^\*\*[^*\n]+\*\*/; // "**What was done**" or "**What was done**: text"
const BOLD_ONLY = /^\*\*[^*\n]+\*\*:?\s*$/; // a bold line on its own: a section heading

/** AI Markdown puts each section on the next line with no blank line between, which Markdown merges into one
 *  paragraph and folds the next heading into the last list item. Give every bold-led line, a bold heading's
 *  body, a list's start and a list's end a block of their own (code fences are left alone). */
export function separateBlocks(md: string): string {
  const out: string[] = [];
  let fence = false;
  let prev = ""; // the previous line, "" after a blank one
  for (const line of md.replace(/\r\n?/g, "\n").split("\n")) {
    const fenceLine = /^\s*```/.test(line);
    if (fence || !line.trim()) {
      if (fenceLine) fence = false;
      out.push(line);
      prev = line.trim() ? line : "";
      continue;
    }
    if (fenceLine) fence = true;
    const item = LIST_ITEM.test(line), wasItem = LIST_ITEM.test(prev);
    const gap = !!prev && ((BOLD_LEAD.test(line) && !item) || BOLD_ONLY.test(prev)
      || (item && !wasItem && !/^\s/.test(prev)) || (!item && wasItem && !/^\s/.test(line)));
    if (gap) out.push("");
    out.push(line);
    prev = line;
  }
  return out.join("\n");
}

/** An AI draft (Markdown, headings on their own lines, numbered steps) -> editor HTML with its sections apart. */
export const aiMarkdownToHtml = (md: string): string => markdownToHtml(separateBlocks(md));

export type LegacyFormat = "text" | "markdown";

/** What to hand the editor for a stored value of unknown vintage. */
export function toEditorHtml(value: string | null | undefined, legacy: LegacyFormat = "text"): string {
  if (!value || !value.trim()) return "";
  if (isHtml(value)) return value;
  return legacy === "markdown" ? markdownToHtml(value) : textToHtml(value);
}

/** Visible text of an HTML string (for counts / plain previews). Browser-only. */
export function htmlToText(html: string): string {
  if (typeof window === "undefined") return html.replace(/<[^>]*>/g, " ");
  const doc = new DOMParser().parseFromString(html, "text/html");
  return (doc.body.textContent || "").trim();
}
