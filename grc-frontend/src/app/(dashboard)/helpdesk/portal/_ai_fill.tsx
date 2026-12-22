"use client";

/**
 * Portal auto-fill (rd-portal). The owner's rule: AI and the knowledge base FILL the form, the requester edits.
 *
 *  - Suggestions from POST /helpdesk/ai/suggest-fields (the same form specs as the agent forms) are written
 *    into the form only when the requester presses "Fill with AI" (r13, owner: never on its own).
 *  - Only fields the requester has not typed in or changed are filled. A filled field carries a tag
 *    ("AI" or "From knowledge base") with Undo; "Undo all" puts every one back. A field the requester
 *    undoes or edits is theirs: it is never filled again.
 *  - The knowledge base fills first (fillFrom("kb", ...)); the AI then only fills what is still free.
 *  - AI status comes from the requester-safe GET /helpdesk/portal/ai-status, retried after a failure (a
 *    failed read never turns AI off for the rest of the page's life).
 *
 * Thin by design: when the shared auto-fill in helpdesk/_ai_assist.tsx lands (rd-fix-a), the internals of
 * useAutoFill can call it instead; pages only use this file's exports. Private file: not a route.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { BookOpen, Loader2, Sparkles, Undo2 } from "lucide-react";
import { apiClient } from "@/lib/api";
import { textToHtml } from "@/components/editor/content";
import { hdCall } from "../_admin";
import { confirmDialog } from "../_confirm";

type Status = { configured: boolean; form_suggestions: boolean };
export type FillSource = "ai" | "kb";
/** `refine`: a text the AI rewrites from what was typed (deploy 4: the request notes). Its typed value is not sent as
 *  a field value (so it is a rewrite, not a rival draft), it is always offered, and `refine` turns the AI's text into
 *  the field's new value (or null to keep it). */
export type Bind = { value: string; set: (v: string, label: string) => void; label?: string;
  refine?: (ai: string) => string | null | Promise<string | null> };

/** The AI's plain-text draft as editor HTML: one paragraph per fact, the "Label: ___" lines it still needs as a list. */
export function aiTextToHtml(text: string): string {
  const lines = text.replace(/\r\n?/g, "\n").split("\n")
    .map((l) => l.replace(/^\s*(?:[-*\u2022]|\d+[.)])\s+/, "").trim()).filter(Boolean);
  const missing = (l: string) => /_{2,}\s*$/.test(l);
  const asks = lines.filter(missing);
  return lines.filter((l) => !missing(l)).map((l) => textToHtml(l)).join("")
    + (asks.length ? `<p><strong>Please add:</strong></p><ul>${asks.map((l) => `<li>${textToHtml(l)}</li>`).join("")}</ul>` : "");
}
const SHORT_TEXT = 40; // fewer typed characters: the AI's clearer version may replace them (after a confirm)

/** deploy 4 / qa5 B4: the AI's clearer version of a details box (`html`, `text` = what is typed now): it fills an
 *  empty box, replaces a few typed words after a confirm, else goes below them. The fill tag's Undo restores. */
export async function refineDetails(ai: string, html: string, text: string): Promise<string | null> {
  const out = aiTextToHtml(ai);
  if (!out) return null;
  if (!text) return out;
  const replace = text.length < SHORT_TEXT && await confirmDialog({ title: "Use the clearer version?",
    message: "Replace what you wrote with the version the AI drafted? You can undo it.", confirmLabel: "Replace", cancelLabel: "Add it below" });
  return replace ? out : html + out;
}
export type FillTag = { source: FillSource; label: string; before: string; value: string; reason?: string };
type Suggestion = { field: string; value: unknown; label: string; confidence: number; reason?: string };

const TIMEOUT_MS = 60_000; // the server allows 25 s per try and retries once
const MIN_CHARS = 8;
const OFF = "Fill with AI is off: an administrator can connect AI in Help Desk Settings.";

let statusCache: Status | null = null;
/** The tenant's AI switches for the portal; null while loading or when it could not be read. */
export function usePortalAiStatus(): Status | null {
  const [s, setS] = useState<Status | null>(statusCache);
  useEffect(() => {
    if (statusCache) return;
    let live = true;
    apiClient.get("/helpdesk/portal/ai-status")
      .then((r) => { statusCache = r.data as Status; if (live) setS(statusCache); })
      .catch(() => { /* not cached: the next page that mounts asks again */ });
    return () => { live = false; };
  }, []);
  return s;
}

const str = (v: unknown) => (v === null || v === undefined ? "" : String(v));

export type AutoFill = ReturnType<typeof useAutoFill>;

export function useAutoFill({ form, text, fields, extra }: {
  form: string;
  text: Record<string, string>;
  fields: Record<string, Bind>;
  /** more of the request body, e.g. { request_item } so a catalogue item's own questions are answered too */
  extra?: Record<string, unknown>;
  /** kept for callers; r13: the AI never asks on its own, only on "Fill with AI" */
  paused?: boolean;
}) {
  const status = usePortalAiStatus();
  const on = !!status?.configured && !!status.form_suggestions;
  const [tags, setTags] = useState<Record<string, FillTag>>({});
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const live = useRef({ fields, text, tags, extra });
  live.current = { fields, text, tags, extra };
  // the value each field had when the form opened: a field still holding it is free to fill
  const baseline = useRef<Record<string, string> | null>(null);
  if (baseline.current === null) baseline.current = Object.fromEntries(Object.entries(fields).map(([k, b]) => [k, str(b.value)]));
  for (const [k, b] of Object.entries(fields)) { // a field that appears later (a request form's question): its first value
    if (!(k in baseline.current)) baseline.current[k] = str(b.value);
  }
  const owned = useRef<Set<string>>(new Set()); // undone or edited by the requester: never filled again
  const inflight = useRef<AbortController | null>(null);

  const free = (k: string) => {
    const b = live.current.fields[k];
    if (b?.refine) return true; // a rewrite of what they typed: pressing the button asks for it
    if (!b || owned.current.has(k)) return false;
    const cur = str(b.value);
    const t = live.current.tags[k];
    if (t) return cur === t.value;
    if (cur !== baseline.current![k]) { owned.current.add(k); return false; } // the requester changed it
    return true;
  };

  /** Write values into the free fields and tag them. Returns the fields that were filled. */
  const fillFrom = useCallback((source: FillSource, patch: Record<string, { value: string; label: string; reason?: string }>) => {
    const done: { field: string; before: string; after: string }[] = [];
    const next = { ...live.current.tags };
    for (const [k, p] of Object.entries(patch)) {
      const b = live.current.fields[k];
      if (!b || !free(k) || str(b.value) === p.value) continue;
      // a KB fill is not replaced by the AI (KB first); the AI may refresh its own
      if (next[k]?.source === "kb" && source === "ai") continue;
      const before = next[k]?.before ?? str(b.value);
      b.set(p.value, p.label);
      next[k] = { source, label: p.label, before, value: p.value, reason: p.reason };
      done.push({ field: k, before, after: p.value });
    }
    if (done.length) { live.current.tags = next; setTags(next); }
    return done;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const ask = useCallback(async (manual: boolean) => {
    inflight.current?.abort();
    const ctl = new AbortController();
    inflight.current = ctl;
    setBusy(true); setNote(null);
    const values = Object.fromEntries(Object.entries(live.current.fields).map(([k, b]) => [k, b.refine ? "" : str(b.value)]));
    try {
      const r = await apiClient.post("/helpdesk/ai/suggest-fields",
        { form, text: live.current.text, values, fields: Object.keys(values), ...live.current.extra }, { signal: ctl.signal, timeout: TIMEOUT_MS });
      if (ctl.signal.aborted) return;
      const list: Suggestion[] = Array.isArray(r.data?.suggestions) ? r.data.suggestions : [];
      const patch = Object.fromEntries(list.map((s) => [s.field, { value: str(s.value), label: s.label, reason: s.reason }]));
      for (const [k, p] of Object.entries(patch)) {
        const refine = live.current.fields[k]?.refine;
        if (!refine) continue;
        const v = await refine(p.value);
        if (v === null) delete patch[k]; else patch[k] = { ...p, value: v };
      }
      if (ctl.signal.aborted) return;
      const filled = fillFrom("ai", patch);
      if (filled.length) hdCall("post", "/helpdesk/ai/accepted", { form, fields: filled }); // audit only
      // a fill speaks through its tags; only a press of the button that changed nothing says why
      setNote(filled.length || !manual ? null : list.length ? "Nothing new to fill: your answers already match what the AI suggests."
        : r.data?.note || "No confident suggestion yet. Add a little more detail and try again.");
    } catch {
      if (!ctl.signal.aborted) setNote(manual ? "The AI didn't answer in time. Press Fill with AI to try again." : null);
    } finally {
      if (!ctl.signal.aborted) setBusy(false);
    }
  }, [form, fillFrom]);

  const typed = Object.values(text).join(" ").replace(/<[^>]+>/g, " ").trim();
  const enough = typed.length >= MIN_CHARS;
  const run = () => {
    if (!on) return;
    if (!enough) { setNote("Type a few words about it first, then press Fill with AI."); return; }
    void ask(true);
  };

  useEffect(() => () => inflight.current?.abort(), []);

  const undo = (k: string) => {
    const t = live.current.tags[k];
    const b = live.current.fields[k];
    if (!t || !b) return;
    b.set(t.before, "");
    owned.current.add(k);
    const next = { ...live.current.tags };
    delete next[k];
    live.current.tags = next;
    setTags(next);
  };
  // a tag only shows while the field still holds what was filled
  const shown = Object.fromEntries(Object.entries(tags).filter(([k, t]) => str(fields[k]?.value) === t.value));
  return {
    on, ready: !!status, busy, note, tags: shown, run, fillFrom, undo,
    undoAll: () => Object.keys(shown).forEach(undo),
    title: !status ? "Checking whether AI is available…" : on
      ? "Fills the questions you haven't answered from what you typed. You can change or undo anything."
      : OFF,
  };
}

/** The "Fill with AI" button for a form's header band (top-right, visible without scrolling). */
export function FillWithAiButton({ fill }: { fill: AutoFill }) {
  return (
    <button type="button" onClick={fill.run} disabled={!fill.on || fill.busy} title={fill.title} aria-label="Fill with AI"
      className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-[9px] border border-[#005B96]/30 bg-[#F0F6FB] px-3.5 text-[13px] font-semibold text-[#005B96] transition hover:bg-[#E1EEF7] disabled:cursor-not-allowed disabled:opacity-55">
      {fill.busy ? <Loader2 size={15} className="animate-spin" /> : <Sparkles size={15} />}
      {fill.busy ? "Filling…" : "Fill with AI"}
    </button>
  );
}

/** Beside a question's label: where its answer came from, with Undo. */
export function FillTagChip({ fill, field }: { fill: AutoFill; field: string }) {
  const t = fill.tags[field];
  if (!t) return null;
  const kb = t.source === "kb";
  return (
    <span title={t.reason || (kb ? "Filled from the matching help article" : "Filled by AI from what you typed")}
      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-semibold ${kb ? "bg-emerald-50 text-emerald-700" : "bg-[#005B96]/10 text-[#005B96]"}`}>
      {kb ? <BookOpen size={11} /> : <Sparkles size={11} />} {kb ? "From knowledge base" : "AI"}
      <button type="button" onClick={() => fill.undo(field)} aria-label="Undo this answer"
        className="ml-0.5 inline-flex items-center gap-0.5 rounded px-1 hover:bg-white/70"><Undo2 size={11} /> Undo</button>
    </span>
  );
}

/** One line under the form header: how many answers were filled, Undo all, or what the AI said. */
export function FillSummary({ fill }: { fill: AutoFill }) {
  const n = Object.keys(fill.tags).length;
  if (!n && !fill.note && !fill.busy) return null;
  return (
    <div aria-live="polite" className="flex flex-wrap items-center gap-2 rounded-[10px] border border-[#005B96]/15 bg-[#F5F9FC] px-3 py-2 text-[12.5px] text-[#334155]">
      {fill.busy ? <Loader2 size={14} className="animate-spin text-[#005B96]" /> : <Sparkles size={14} className="text-[#005B96]" />}
      <span className="flex-1">
        {fill.busy ? "Reading what you typed and filling the questions you haven't answered…"
          : n ? `We filled ${n} ${n === 1 ? "answer" : "answers"} for you. Check them: you can change or undo any of them.`
          : fill.note}
      </span>
      {n > 0 && !fill.busy && (
        <button type="button" onClick={fill.undoAll}
          className="inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[12px] font-semibold text-[#005B96] hover:bg-[#005B96]/10">
          <Undo2 size={13} /> Undo all
        </button>
      )}
    </div>
  );
}
