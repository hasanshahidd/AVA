"""Server-side allowlist sanitizer for Help Desk rich-text fields.

The browser editor (grc-frontend/src/components/editor/RichEditor.tsx) stores HTML.
Every view re-sanitizes with DOMPurify before rendering, but stored HTML also leaves
the browser: outbound email, Teams/WhatsApp text, LLM prompts, exports. So fields
that store editor HTML are cleaned here on save too, with the same policy as
helpdesk/_sanitize.ts:

- known formatting tags only; script/style/iframe/object/form/svg... are dropped
  WITH their content, any other unknown tag is unwrapped (its text kept);
- attributes from an allowlist, no event handlers, no class/id;
- links http(s)/mailto only; images inline data:image/* or our own attachment URL;
- inline style filtered to a CSS property allowlist with inert values.

Plain-text / Markdown values (everything stored before the editor) are returned
unchanged: `clean_rich` only touches values that look like HTML.
"""
from __future__ import annotations

import re
from typing import Optional

from bs4 import BeautifulSoup, Comment, Doctype, NavigableString, Tag

# Room for formatting markup around the text limit a field had as plain text
# (a styled paragraph is several times longer than its words). Pictures embedded
# as data URLs are capped at 300 KB in the editor.
RICH_MAX = 1_000_000

ALLOWED_TAGS = {
    "b", "i", "u", "s", "strike", "del", "p", "br", "ul", "ol", "li", "a",
    "blockquote", "code", "pre", "span", "strong", "em", "sub", "sup", "mark",
    "h1", "h2", "h3", "h4", "h5", "h6", "hr", "div", "label", "input", "img",
    "table", "thead", "tbody", "tfoot", "tr", "th", "td", "colgroup", "col",
}
# dropped together with everything inside them
DROP_TAGS = {
    "script", "style", "iframe", "object", "embed", "form", "textarea", "svg", "math",
    "link", "base", "meta", "title", "head", "noscript", "template", "select", "button",
    "frame", "frameset", "applet", "audio", "video", "source", "canvas",
}
ALLOWED_ATTRS = {
    "href", "target", "rel", "style", "src", "alt", "title", "width", "height",
    "colspan", "rowspan", "colwidth", "dir", "start", "type", "checked", "disabled",
    "data-type", "data-checked", "data-color", "data-block-style", "data-border",
}
STYLE_PROPS = {
    "color", "background-color", "font-family", "font-size", "font-weight", "font-style",
    "text-decoration", "text-align", "line-height", "letter-spacing", "margin-left",
    "margin-right", "margin-top", "margin-bottom", "padding-left", "padding-top", "padding-bottom",
    "border", "border-top", "border-bottom", "border-left", "border-right", "width", "min-width",
    "vertical-align",
}
_STYLE_VALUE = re.compile(r"^[#a-z0-9 .,%'\"()\-]+$", re.I)
_STYLE_BAD = re.compile(r"url\s*\(|expression|javascript|@import", re.I)
_HREF_OK = re.compile(r"^(https?:|mailto:)", re.I)
# email templates carry placeholders such as href="{{ ticket_url }}"
_PLACEHOLDER = re.compile(r"^\{\{\s*[a-zA-Z0-9_.]+\s*\}\}$")
_ATTACHMENT_SRC = re.compile(r"^/api/helpdesk/attachments/\d+/download$")
_DATA_IMAGE = re.compile(r"^data:image/(png|jpeg|gif|webp);base64,[a-z0-9+/=\s]+$", re.I)
_CTRL = re.compile(r"[\x00-\x20\x7f]+")
_HTML_START = re.compile(
    r"^\s*<(!doctype|html|head|body|meta|style|p|h[1-6]|ul|ol|li|div|table|blockquote|pre|hr|img|"
    r"span|strong|em|br|mark|sub|sup|code|center|font)[\s>/]", re.I)


def is_html(value: Optional[str]) -> bool:
    """Same detection as the frontend (components/editor/content.ts isHtml)."""
    return bool(value) and bool(_HTML_START.match(value))


def clean_style(style: str) -> str:
    out = []
    for decl in (style or "").split(";"):
        if ":" not in decl:
            continue
        prop, value = decl.split(":", 1)
        prop, value = prop.strip().lower(), value.strip()
        if prop in STYLE_PROPS and value and _STYLE_VALUE.match(value) and not _STYLE_BAD.search(value):
            out.append(f"{prop}: {value}")
    return "; ".join(out)


def _url_ok(value: str, *, image: bool, allow_placeholders: bool) -> bool:
    v = _CTRL.sub("", value or "")  # "java\tscript:" tricks
    if allow_placeholders and _PLACEHOLDER.match(value.strip()):
        return True
    if image:
        return bool(_ATTACHMENT_SRC.match(v) or _DATA_IMAGE.match(value.strip()))
    return bool(_HREF_OK.match(v) or _ATTACHMENT_SRC.match(v))


def sanitize_html(html: Optional[str], *, allow_placeholders: bool = False) -> str:
    """Return `html` reduced to the allowlist. Never raises."""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for node in list(soup.descendants):
        if isinstance(node, (Comment, Doctype)) or (
                isinstance(node, NavigableString) and type(node).__name__ in ("ProcessingInstruction", "Declaration", "CData")):
            node.extract()
    for tag in list(soup.find_all(True)):
        if tag.decomposed:
            continue
        name = (tag.name or "").lower()
        if name in DROP_TAGS:
            tag.decompose()
            continue
        if name not in ALLOWED_TAGS:
            tag.unwrap()
            continue
        _clean_attrs(tag, name, allow_placeholders)
    return str(soup)


def _clean_attrs(tag: Tag, name: str, allow_placeholders: bool) -> None:
    for attr in list(tag.attrs):
        a = attr.lower()
        val = tag.attrs[attr]
        if isinstance(val, list):  # bs4 splits multi-valued attrs (rel)
            val = " ".join(val)
        keep = a in ALLOWED_ATTRS
        if keep and a == "href":
            keep = _url_ok(val, image=False, allow_placeholders=allow_placeholders)
        elif keep and a == "src":
            keep = name == "img" and _url_ok(val, image=True, allow_placeholders=False)
        elif keep and a == "style":
            val = clean_style(val)
            keep = bool(val)
            if keep:
                tag.attrs[attr] = val
        if not keep:
            del tag.attrs[attr]
    if name == "a" and tag.get("href"):
        tag["target"] = "_blank"
        tag["rel"] = "noopener noreferrer nofollow"
    if name == "input":
        tag["type"] = "checkbox"
        tag["disabled"] = ""


def message_html(value: Optional[str]) -> str:
    """A message for an HTML email body: editor HTML sanitized, plain text escaped
    with its line breaks kept."""
    if not value:
        return ""
    if is_html(value):
        return sanitize_html(value)
    import html as _html
    return _html.escape(value).replace("\n", "<br>")


def clean_rich(value: Optional[str], *, allow_placeholders: bool = False) -> Optional[str]:
    """Sanitize a rich-text field on save: HTML is cleaned, anything else (old plain
    text / Markdown, None) is returned unchanged."""
    if value is None or not is_html(value):
        return value
    return sanitize_html(value, allow_placeholders=allow_placeholders)


_BLOCK_BREAK = re.compile(r"\n{3,}")


def html_to_text(value: Optional[str], *, force: bool = False) -> str:
    """Readable plain text of a rich field (email text/plain part, LLM prompts,
    WhatsApp). Non-HTML values come back unchanged unless `force` (a whole email
    body, which may start with text before its first tag)."""
    if not value:
        return ""
    if not force and not is_html(value):
        return value
    soup = BeautifulSoup(value, "html.parser")
    for t in soup.find_all(list(DROP_TAGS)):
        t.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for li in soup.find_all("li"):
        li.insert_before("\n- " if li.parent is not None and li.parent.name != "ol" else "\n")
    for a in soup.find_all("a"):
        href = a.get("href")
        if href and _HREF_OK.match(href) and a.get_text(strip=True) != href:
            a.append(f" ({href})")
    for img in soup.find_all("img"):
        img.replace_with(f"[image: {img.get('alt') or 'picture'}]")
    for blk in soup.find_all(["p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "tr", "table", "ul", "ol", "hr"]):
        blk.insert_after("\n")
    text = soup.get_text()
    lines = [ln.rstrip() for ln in text.replace("\xa0", " ").split("\n")]
    return _BLOCK_BREAK.sub("\n\n", "\n".join(lines)).strip()


# HDTicket columns the editor writes (description + the process-extension text fields).
RICH_TICKET_FIELDS = (
    "description", "symptom", "root_cause", "workaround", "problem_resolution",
    "implementation_plan", "backout_plan", "test_plan", "resolution_details",
)


def rich_payload(payload: dict) -> dict:
    """A copy of a ticket create/update payload with its rich-text fields cleaned."""
    return {**payload, **{k: clean_rich(payload[k]) for k in RICH_TICKET_FIELDS if isinstance(payload.get(k), str)}}
