/** Pure helpers of the Data protection page (no imports, so node can self-check them: _pure.selfcheck.mjs). Private. */

/** One domain per line, comma or space ("chat.example.com"; a pasted address is cut to its host, "*." dropped).
 *  Duplicates are dropped; anything that is not a domain is returned in `bad`. */
export function parseDomains(text: string): { ok: string[]; bad: string[] } {
  const ok: string[] = [], bad: string[] = [];
  text.split(/[\n,\s]+/).map((s) => s.trim().toLowerCase()).filter(Boolean).forEach((raw) => {
    const host = raw.replace(/^[a-z]+:\/\//, '').replace(/[/?#].*$/, '').replace(/:\d+$/, '').replace(/^\*\./, '');
    if (/^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/.test(host)) { if (!ok.includes(host)) ok.push(host); } else bad.push(raw);
  });
  return { ok, bad };
}

export type Span = { kind: string; label: string; start: number; end: number };
export type Segment = { text: string; hit?: Span };

/** utf16[i] = where code point i starts in a JS string (one past the end at i = the code point count). The server
 *  (Python) counts offsets in code points; JS strings index UTF-16 units, which differ after an emoji. */
function utf16Offsets(text: string): number[] {
  const out = [0];
  for (const ch of text) out.push(out[out.length - 1] + ch.length);
  return out;
}

/** The text cut into plain runs and found items, in order. Hit offsets are code points (as the server sends them).
 *  Hits that overlap one already taken, or fall outside the text, are left out, so every character shows once. */
export function segments(text: string, hits: Span[]): Segment[] {
  const at16 = utf16Offsets(text);
  const cps = at16.length - 1;
  const out: Segment[] = [];
  let at = 0;
  [...hits].filter((h) => h.start >= 0 && h.end <= cps && h.end > h.start).sort((a, b) => a.start - b.start || b.end - a.end)
    .forEach((h) => {
      const start = at16[h.start], end = at16[h.end];
      if (start < at) return;
      if (start > at) out.push({ text: text.slice(at, start) });
      out.push({ text: text.slice(start, end), hit: h });
      at = end;
    });
  if (at < text.length) out.push({ text: text.slice(at) });
  return out;
}
