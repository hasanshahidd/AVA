// Help Desk HTML sanitizer (bank-grade B3 fix — stored XSS).
//
// Ticket descriptions, agent/requester replies and INGESTED EMAIL bodies are
// rendered with `dangerouslySetInnerHTML` in the agent console and the requester
// portal. Those strings are attacker-controllable: a requester, or any external
// party who emails the support address, can inject `<script>` / `onerror=` /
// `<iframe>` / `javascript:` payloads that would otherwise execute inside an
// authenticated agent's session. EVERY such string must pass through
// `sanitizeHtml()` before it reaches `dangerouslySetInnerHTML`.
//
// Browser-only `dompurify` (NOT isomorphic/jsdom — that bundles jsdom into every
// HD page's static export and breaks `next build`). These are "use client" pages
// that fetch ticket/reply/email content in the browser, so sanitization only has
// to run client-side: during SSG/SSR there is no real untrusted content yet, and
// the browser re-renders (and sanitizes) once the data arrives. On the server we
// return "" (fail-closed) so nothing unsanitized is ever emitted.
//
// NOTE: `dompurify` + `@types/dompurify` are declared in grc-frontend/package.json
// but not installed in this checkout — the droplet runs `npm install` before
// `npm run build`. The `@ts-ignore` lets `tsc --noEmit` pass pre-install.
// @ts-ignore -- resolved at build time after `npm install`
import DOMPurify from "dompurify";

// Allowlist for the rich editor's output (RichEditor) and for ingested email:
// text formatting, headings, lists/checklists, tables, rules and images survive.
// Scripts, iframes, objects, forms, <style>, event-handler attributes, classes and
// unknown data-* attributes are stripped. Links are limited to http(s)/mailto;
// images to inline data:image/* and our own authenticated attachment URLs (no
// remote images, so an ingested email can't plant a tracking pixel).
// Inline `style` is allowed but filtered to a property allowlist (see cleanStyle).
// Keep this policy in step with backend helpdesk_native/html_sanitize.py.
const ATTACHMENT_SRC = /^\/api\/helpdesk\/attachments\/\d+\/download$/;
const DATA_IMAGE = /^data:image\/(?:png|jpeg|gif|webp);base64,[a-z0-9+/=\s]+$/i;
const SANITIZE_CONFIG = {
  ALLOWED_TAGS: [
    "b", "i", "u", "s", "strike", "del", "p", "br", "ul", "ol", "li", "a",
    "blockquote", "code", "pre", "span", "strong", "em", "sub", "sup", "mark",
    "h1", "h2", "h3", "h4", "h5", "h6", "hr", "div", "label", "input", "img",
    "table", "thead", "tbody", "tfoot", "tr", "th", "td", "colgroup", "col",
  ],
  ALLOWED_ATTR: [
    "href", "target", "rel", "style", "src", "alt", "title", "width", "height",
    "colspan", "rowspan", "colwidth", "dir", "start", "type", "checked", "disabled",
    "data-type", "data-checked", "data-color", "data-block-style", "data-border",
  ],
  ALLOW_DATA_ATTR: false,
  // http(s)/mailto links, our attachment URLs; data:image is admitted for <img> only
  // by DOMPurify's DATA_URI_TAGS and narrowed again in the hook below.
  ALLOWED_URI_REGEXP: /^(?:https?:|mailto:|\/api\/helpdesk\/attachments\/\d+\/download$)/i,
  FORBID_TAGS: ["script", "iframe", "object", "embed", "style", "form", "textarea", "svg", "math", "link", "base", "meta", "button", "select"],
  FORBID_ATTR: ["onerror", "onload", "onclick", "onmouseover", "onfocus", "srcset", "class", "id"],
  KEEP_CONTENT: true,
  RETURN_TRUSTED_TYPE: false,
};

// CSS properties the editor emits. Anything else (position, behaviour, url(),
// expression(), @import...) is dropped, so `style` can't overlay the page or fetch.
const STYLE_PROPS = new Set([
  "color", "background-color", "font-family", "font-size", "font-weight", "font-style",
  "text-decoration", "text-align", "line-height", "letter-spacing", "margin-left",
  "margin-right", "margin-top", "margin-bottom", "padding-left", "padding-top", "padding-bottom",
  "border", "border-top", "border-bottom", "border-left", "border-right", "width", "min-width",
  "vertical-align",
]);
const STYLE_VALUE = /^[#a-z0-9 .,%'"()\-]+$/i;
/** Keep only allow-listed, inert CSS declarations; "" when nothing survives. */
export function cleanStyle(style: string): string {
  return (style || "")
    .split(";")
    .map((d) => {
      const i = d.indexOf(":");
      if (i < 0) return "";
      const prop = d.slice(0, i).trim().toLowerCase();
      const value = d.slice(i + 1).trim();
      if (!STYLE_PROPS.has(prop) || !value || !STYLE_VALUE.test(value)) return "";
      if (/url\s*\(|expression|javascript|@import/i.test(value)) return "";
      return `${prop}: ${value}`;
    })
    .filter(Boolean)
    .join("; ");
}

// Harden surviving nodes: safe rel on links, image src narrowed, CSS filtered,
// checklist boxes read-only.
let hookInstalled = false;
function ensureHook() {
  if (hookInstalled) return;
  try {
    DOMPurify.addHook("afterSanitizeAttributes", (node: any) => {
      if (!node || !node.getAttribute) return;
      if (node.tagName === "A" && node.getAttribute("href")) {
        node.setAttribute("target", "_blank");
        node.setAttribute("rel", "noopener noreferrer nofollow");
      }
      if (node.tagName === "IMG") {
        const src = (node.getAttribute("src") || "").trim();
        if (!ATTACHMENT_SRC.test(src) && !DATA_IMAGE.test(src)) node.removeAttribute("src");
      }
      if (node.tagName === "INPUT") {
        node.setAttribute("type", "checkbox"); // only checklist boxes, never text/file inputs
        node.setAttribute("disabled", "");
      }
      if (node.hasAttribute("style")) {
        const st = cleanStyle(node.getAttribute("style"));
        if (st) node.setAttribute("style", st); else node.removeAttribute("style");
      }
    });
    hookInstalled = true;
  } catch {
    // addHook unavailable (shouldn't happen) — allowlist config still applies.
  }
}

/**
 * Sanitize untrusted HTML before it is handed to `dangerouslySetInnerHTML`.
 * Returns a safe HTML string containing only the allow-listed tags and styles.
 * Never throws; on any failure it falls back to the empty string (fail-closed).
 */
export function sanitizeHtml(html: string): string {
  if (!html || typeof html !== "string") return "";
  // Browser-only: DOMPurify needs a DOM. On the server (SSG/SSR) there is no real
  // untrusted content to render yet, so fail closed — the client re-renders +
  // sanitizes once the data loads.
  if (typeof window === "undefined") return "";
  try {
    ensureHook();
    return DOMPurify.sanitize(html, SANITIZE_CONFIG) as string;
  } catch {
    return "";
  }
}

export default sanitizeHtml;
