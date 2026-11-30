"use client";

/**
 * AI field suggestions for any Help Desk form (POST /helpdesk/ai/suggest-fields).
 *
 * Drop one <AiSuggest> into a form: on a NEW form it asks the server ~800 ms after the person stops typing
 * (an existing record only once they edit, r11/r12), and on "Fill with AI" at once (an older request is
 * cancelled; 60 s cap: the server allows 25 s per try and retries once). The server looks in the knowledge base
 * first (a published article or a resolved ticket about the same problem settles what it can, source
 * "knowledge base", `kb_match` names it) and asks the AI only for the rest, from the form's real options.
 * Owner 2026-11-30: every answer is written straight into the fields the person hasn't typed or changed
 * (_ai_fill.ts decides which); each filled field is tagged "AI" / "From knowledge base" with its own Undo, plus
 * Undo all. A field the person changed keeps their value and only shows the suggestion with "Use". Without an
 * AI connection it shows one muted line and the form works as before. Fills are audited (POST /helpdesk/ai/accepted).
 * Shared with the requester portal: the same <AiSuggest> (props below) and endpoint.
 *
 * Bind fields one of two ways:
 *   fields={{ subject: [subject, setSubject], team: [team, setTeam] }}   separate useState values
 *   obj={f} patch={(p) => setF((x) => ({ ...x, ...p }))}                  one state object (one update)
 * "Fill with AI" (rd-forms) asks at once. In a Modal the button sits in its header band and each <Field> whose
 * label matches a suggestion shows an inline chip (_ai_scope.tsx); outside one the panel carries the button.
 * Private file: not a route.
 */
import { useEffect, useId, useRef, useState } from "react";
import { BookOpen, Loader2, Sparkles } from "lucide-react";
import { apiClient } from "@/lib/api";
import { Btn, Textarea, hdCall } from "./_admin";
import { confidenceWord, labelKey, useAiFillScope, type AiChip } from "./_ai_scope";
import { autoFillable } from "./_ai_fill";

export type AiValue = string | number | boolean | null;
export type AiBinding = [AiValue | undefined, (v: any, label: string) => void];
/** source: "knowledge base" (a published article / resolved ticket settled it; `kb` names it) or "ai". */
export type Suggestion = { field: string; field_label: string; value: AiValue; label: string; confidence: number; reason: string;
  source?: string; kb?: KbMatch };
export type KbMatch = { kind: "article" | "ticket"; title: string; url: string; name: string };
type Result = { configured?: boolean; enabled?: boolean; message?: string; error?: string; note?: string; suggestions?: Suggestion[];
  kb_match?: KbMatch; used?: string };  // used: what the AI read on a ticket form ("Used: subject, 2 replies, KB: no match")
const DRAFT_SOURCE = "ai_draft";  // owner #31: a likely fix with no recorded work behind it
const KB_SOURCE = "knowledge base";
type Status = { configured: boolean; form_suggestions: boolean; email_category: boolean };

const DEBOUNCE_MS = 800;
const TIMEOUT_MS = 60000; // r10: above the server's 2 × 25 s (ai_assist.TIMEOUT_S, one retry)
const MIN_CHARS = 8;
export const AI_OFF = "AI suggestions are off: an admin can connect an AI provider in Settings → AI.";
const AI_DISABLED = "AI form suggestions are turned off: an admin can turn them on in Settings → AI.";
const FILL_TITLE = "Fills the empty fields from the knowledge base and AI, from what you typed. Your own entries are never overwritten; undo any field.";
const NEED_TEXT = "Type a few words first (a title or description), then press Fill with AI.";

let statusOnce: Promise<Status | null> | null = null;
/** The tenant's AI status, fetched once per page load (null while loading or if it can't be read). */
export function useAiStatus(): Status | null {
  const [s, setS] = useState<Status | null>(null);
  useEffect(() => {
    statusOnce = statusOnce || apiClient.get("/helpdesk/ai/status").then((r) => r.data as Status).catch(() => null);
    let live = true;
    statusOnce.then((v) => { if (live) setS(v); });
    return () => { live = false; };
  }, []);
  return s;
}

const norm = (v: unknown): string => (v === null || v === undefined ? "" : typeof v === "boolean" ? String(v) : String(v).trim());
const isScalar = (v: unknown) => v === null || ["string", "number", "boolean"].includes(typeof v);
const typedOnly = (t: Record<string, string | null | undefined>) =>
  Object.fromEntries(Object.entries(t).filter(([, v]) => typeof v === "string" && v.trim())) as Record<string, string>;

export function AiSuggest({ form, text, fields, obj, keys, patch, context, deps, ticket, plain, applyLabel, restored }: {
  form: string;
  text: Record<string, string | null | undefined>;
  fields?: Record<string, AiBinding>;
  obj?: Record<string, any>;
  keys?: string[];           // with obj: only these keys may be suggested (default: every scalar key)
  patch?: (p: any) => void;
  context?: Record<string, AiValue>; // values the server reads but never suggests (e.g. a locked process)
  deps?: unknown[];          // other values that change the options (e.g. the process): ask again when they change
  ticket?: string;           // the ticket this form is about: the server reads its subject
  plain?: boolean;           // requester wording
  applyLabel?: string;
  restored?: boolean;        // the form holds a restored draft: its text is not new typing, so don't ask on it
}) {
  const status = useAiStatus();
  const scope = useAiFillScope();
  const myId = useId();
  const values: Record<string, AiValue> = {};
  if (fields) for (const [k, [v]] of Object.entries(fields)) values[k] = (v ?? "") as AiValue;
  if (obj) for (const [k, v] of Object.entries(obj)) if (isScalar(v) && (!keys || keys.includes(k))) values[k] = v as AiValue;
  const current = useRef(values);
  const sent = useRef(context);
  sent.current = context;
  current.current = values;
  const initial = useRef<Record<string, string> | null>(null);
  if (initial.current === null) initial.current = Object.fromEntries(Object.entries(values).map(([k, v]) => [k, norm(v)]));
  const applied = useRef<Record<string, string>>({});
  const [filled, setFilled] = useState<Record<string, { before: AiValue; s: Suggestion }>>({}); // field -> what the fill wrote
  const undone = useRef<Set<string>>(new Set());
  const [result, setResult] = useState<Result | null>(null);
  const [busy, setBusy] = useState(false);
  const inflight = useRef<AbortController | null>(null);

  const cleanText = Object.fromEntries(Object.entries(text).filter(([, v]) => typeof v === "string" && v.trim())) as Record<string, string>;
  const textRef = useRef(cleanText);
  textRef.current = cleanText;
  // a new form opens with nothing typed; an existing record (or a restored draft) opens with its text
  const fresh = useRef(!restored && !Object.keys(cleanText).length);
  const textKey = JSON.stringify(cleanText);
  const key = JSON.stringify([cleanText, deps ?? null, ticket ?? null]);
  const on = !!status?.configured && !!status.form_suggestions;

  /** Ask now (after the debounce below, or from Fill with AI). An older ask is cancelled. */
  const ask = async () => {
    inflight.current?.abort();
    const ctl = new AbortController();
    inflight.current = ctl;
    setBusy(true);
    try {
      const res = await apiClient.post("/helpdesk/ai/suggest-fields",
        { form, text: textRef.current, values: { ...sent.current, ...current.current }, fields: Object.keys(current.current), ticket: ticket || null },
        { signal: ctl.signal, timeout: TIMEOUT_MS });
      if (!ctl.signal.aborted) setResult(res.data as Result);
    } catch {
      if (!ctl.signal.aborted) setResult({ error: "The AI didn't answer in time. Press Fill with AI to try again." });
    } finally {
      if (!ctl.signal.aborted) setBusy(false);
    }
  };
  const touched = (k: string) => norm(current.current[k]) !== (initial.current?.[k] ?? "") && norm(current.current[k]) !== applied.current[k];
  // qa7 #6: a title (any text field the person wrote in) counts toward "typed enough", not only the description
  const typedEnough = () => !!ticket || [...Object.values(textRef.current),
    ...Object.entries(current.current).filter(([k, v]) => typeof v === "string" && touched(k)).map(([, v]) => String(v))]
    .join(" ").trim().length >= MIN_CHARS;
  const run = () => {
    if (!on) return;
    if (!typedEnough()) { setResult({ note: NEED_TEXT }); return; }
    void ask();
  };

  // r11: an existing record opens with its text already filled; auto-ask only once the user types
  // (a ticket form still reads its ticket straight away; Fill with AI always asks)
  const openedWith = useRef(key);
  const sawRestore = useRef(false);
  // r12: a fill changed the form, not the user: hold new asks until the user edits a text field again
  const holdAt = useRef<string | null>(null);
  const depsKey = JSON.stringify(deps ?? null);
  const holdDeps = useRef(depsKey);
  useEffect(() => {
    if (!on) return;
    if (restored && !sawRestore.current) { sawRestore.current = true; openedWith.current = key; }
    if (holdAt.current !== null) {
      // a fill that changed what the options depend on (the process) asks once more, for the fields it opened
      if (holdAt.current === textKey && holdDeps.current === depsKey) return;
      holdAt.current = null;
    }
    if (!typedEnough() || (key === openedWith.current && !ticket)) { setResult(null); return; }
    const timer = setTimeout(() => void ask(), DEBOUNCE_MS);
    // a cancelled ask must not leave the spinner on (the next ask sets it again when it starts)
    return () => { clearTimeout(timer); inflight.current?.abort(); setBusy(false); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, on, restored]);

  /** Write values into the form (one state update for an `obj` form). */
  const write = (list: Suggestion[], audit = true) => {
    if (!list.length) return;
    const p: Record<string, AiValue> = {};
    for (const s of list) { p[s.field] = s.value; applied.current[s.field] = norm(s.value); }
    const after: Record<string, string | null | undefined> = { ...text };
    for (const s of list) if (s.field in text) after[s.field] = s.value == null ? "" : String(s.value);
    holdAt.current = JSON.stringify(typedOnly(after));
    holdDeps.current = depsKey;
    if (fields) for (const s of list) fields[s.field]?.[1](s.value, s.label);
    else patch?.(p);
    if (audit) hdCall("post", "/helpdesk/ai/accepted", {
      form, fields: list.map((s) => ({ field: s.field, before: current.current[s.field] ?? null, after: s.value })),
    }); // audit only: the form already has the value, so a failed audit is not shown
  };
  const fill = (list: Suggestion[]) => {
    if (!list.length) return;
    setFilled((f) => ({ ...f, ...Object.fromEntries(list.map((s) => [s.field, { before: f[s.field]?.before ?? current.current[s.field] ?? "", s }])) }));
    write(list);
  };
  /** Undo: the field gets back what it held before the fill, and this panel never fills it again. */
  const undo = (fieldKeys: string[]) => {
    const back = fieldKeys.filter((k) => filled[k]);
    if (!back.length) return;
    for (const k of back) undone.current.add(k);
    write(back.map((k) => ({ ...filled[k].s, value: filled[k].before, label: String(filled[k].before ?? "") })), false);
    setFilled((f) => Object.fromEntries(Object.entries(f).filter(([k]) => !back.includes(k))));
  };

  // owner 2026-11-30: every answer goes straight into the fields the person hasn't typed or changed
  useEffect(() => {
    const list = autoFillable((result?.suggestions || []).filter((s) => s.field in current.current), {
      current: current.current, initial: initial.current || {}, undone: undone.current, fresh: fresh.current,
      filled: Object.fromEntries(Object.entries(filled).map(([k, v]) => [k, norm(v.s.value)])),
    });
    fill(list);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [result]);

  const filledList = Object.values(filled).map((f) => f.s).filter((s) => norm(values[s.field]) === norm(s.value));
  const others = (result?.suggestions || []).filter((s) => s.field in values && !filled[s.field] && norm(values[s.field]) !== norm(s.value));
  const kb = result?.kb_match;

  // Register with the surrounding Modal (header button + per-field tags). Callbacks go through a ref so the
  // registration changes only when what it shows changes (no render loop).
  const live = useRef({ run, fill, undo });
  live.current = { run, fill, undo };
  const ready = on && result?.configured !== false && result?.enabled !== false;
  const offTitle = !status ? "" : !status.configured || result?.configured === false ? (result?.message || AI_OFF) : AI_DISABLED;
  const chipsKey = JSON.stringify([filledList.map((s) => [s.field, s.value, s.confidence, s.source]), others.map((s) => [s.field, s.value, s.confidence])]);
  const setFill = scope?.setFill;
  useEffect(() => {
    if (!setFill || !status) return;
    const chips: Record<string, AiChip> = {};
    for (const s of others) {
      chips[labelKey(s.field_label)] = { value: s.label, confidence: s.confidence, reason: s.reason, source: s.source, apply: () => live.current.fill([s]) };
    }
    for (const s of filledList) {
      chips[labelKey(s.field_label)] = { value: s.label, confidence: s.confidence, reason: s.reason, source: s.source, filled: true,
        apply: () => undefined, undo: () => live.current.undo([s.field]) };
    }
    setFill({ id: myId, run: () => live.current.run(), busy, ready, title: ready ? FILL_TITLE : offTitle, chips });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [setFill, status, myId, busy, ready, offTitle, chipsKey]);
  useEffect(() => () => setFill?.((prev) => (prev?.id === myId ? null : prev)), [setFill, myId]);

  if (!status) return null;
  const ownButton = !scope?.header;
  if (!ready) {
    return (
      <div className="flex items-center gap-2">
        {ownButton && <FillBtn disabled title={offTitle} />}
        <p className="m-0 text-[11.5px] text-[#94A3B8]">{offTitle}</p>
      </div>
    );
  }

  const tag = (s: Suggestion) => (
    <span className="shrink-0 rounded-full bg-[#005B96]/10 px-1.5 py-px text-[10.5px] font-semibold text-[#005B96]" title={s.reason || undefined}>
      {s.source === KB_SOURCE ? "From knowledge base" : s.source === DRAFT_SOURCE ? "AI draft" : "AI"} · {confidenceWord(s.confidence)} {Math.round(s.confidence * 100)}%
    </span>
  );
  const idle = busy ? (ticket ? "Reading this ticket… (the first answer can take up to a minute)" : "Reading what you typed…")
    : result?.error || result?.note || (result ? (ticket
      ? "Nothing confident to fill from this ticket yet. Add a reply or note to it, or type here, then press Fill with AI."
      : "Nothing confident to fill yet: add a little more detail, then press Fill with AI.")
    : ticket ? "Press Fill with AI: it reads this ticket and fills the empty fields. You can change or undo anything."
    : plain ? "Describe it in your own words and we'll fill in the rest. You can change anything before you send."
    : "Type a title or description: the knowledge base and AI fill the other fields as you type. You can change or undo anything.");

  return (
    <div className="rounded-[10px] border border-[#005B96]/15 bg-[#F5F9FC] px-3 py-2" aria-live="polite">
      <div className="flex items-center gap-2">
        <Sparkles size={14} className="shrink-0 text-[#005B96]" />
        <span className="flex-1 text-[12px] font-semibold text-[#0F172A]">
          {filledList.length ? `${plain ? "We filled" : "Filled"} ${filledList.length} field${filledList.length === 1 ? "" : "s"} for you` : plain ? "Suggestions" : "Fill with AI"}
          {busy && <Loader2 size={12} className="ml-1.5 inline animate-spin text-[#64748B]" />}
        </span>
        {filledList.length > 1 && (
          <Btn variant="subtle" className="!h-7 !px-2 !text-[12px]" onClick={() => undo(filledList.map((s) => s.field))}
            title="Put every filled field back as it was">Undo all</Btn>
        )}
        {ownButton && <FillBtn busy={busy} onClick={run} />}
      </div>
      {kb && (
        <p className="m-0 mt-1 flex flex-wrap items-center gap-1.5 text-[12px] text-[#334155]">
          <BookOpen size={12} className="text-[#005B96]" /> Found in knowledge base: <b className="font-semibold">{kb.title}</b>
          <a href={kb.url} target="_blank" rel="noopener noreferrer" className="font-semibold text-[#005B96] hover:underline">Open</a>
        </p>
      )}
      {filledList.some((s) => s.source === DRAFT_SOURCE) && (
        <p className="m-0 mt-1 rounded-md bg-amber-50 px-2 py-1 text-[12px] font-medium text-amber-800" role="alert">
          AI draft: no knowledge article matched. Check this is what you actually did before you save.
        </p>
      )}
      {result?.used && <p className="m-0 mt-1 text-[11px] text-[#64748B]">{result.used}</p>}
      {filledList.length === 0 && others.length === 0 ? (
        <p className="m-0 mt-0.5 text-[11.5px] text-[#64748B]">{idle}</p>
      ) : (
        <ul className="m-0 mt-1.5 flex list-none flex-col gap-1 p-0">
          {filledList.map((s) => (
            <li key={s.field} className="flex items-center gap-2 rounded-lg bg-white px-2.5 py-1 text-[12.5px] shadow-[0_0_0_1px_#E2E5EC]">
              <span className="min-w-0 flex-1 truncate" title={`${s.field_label}: ${s.label}`}>
                <span className="text-[#64748B]">{s.field_label}:</span> <span className="font-semibold text-[#0F172A]">{s.label}</span>
              </span>
              {tag(s)}
              <button type="button" onClick={() => undo([s.field])} className="rounded-md px-1.5 text-[12px] font-semibold text-[#005B96] hover:bg-[#005B96]/10">Undo</button>
            </li>
          ))}
          {others.map((s) => (
            <li key={s.field} className="flex items-center gap-2 rounded-lg bg-white/60 px-2.5 py-1 text-[12.5px] shadow-[0_0_0_1px_#EEF1F5]">
              <span className="min-w-0 flex-1 truncate" title={`You changed ${s.field_label}; suggested: ${s.label}`}>
                <span className="text-[#64748B]">{s.field_label} (you changed it):</span> <span className="text-[#0F172A]">{s.label}</span>
              </span>
              {tag(s)}
              <button type="button" onClick={() => fill([s])} className="rounded-md px-1.5 text-[12px] font-semibold text-[#005B96] hover:bg-[#005B96]/10">{applyLabel || "Use"}</button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** The panel's own "Fill with AI" button, for a form outside a Modal (a Modal's header band carries it). */
function FillBtn({ busy, disabled, onClick, title }: { busy?: boolean; disabled?: boolean; onClick?: () => void; title?: string }) {
  return (
    <button type="button" onClick={onClick} disabled={disabled || busy} title={title || FILL_TITLE}
      className="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-[8px] border border-[#005B96]/30 bg-white px-2.5 text-[12px] font-semibold text-[#005B96] hover:bg-[#E1EEF7] disabled:cursor-not-allowed disabled:opacity-55">
      {busy ? <Loader2 size={13} className="animate-spin" /> : <Sparkles size={13} />} {busy ? "Filling…" : "Fill with AI"}
    </button>
  );
}

/** Portal "Request something": describe the need in your own words; the AI points at the catalogue item. */
export function AiRequestFinder({ onPick }: { onPick: (itemKey: string) => void }) {
  const status = useAiStatus();
  const [need, setNeed] = useState("");
  if (!status?.configured || !status.form_suggestions) return null;
  return (
    <div className="flex flex-col gap-2 rounded-xl border border-[#EEF1F5] bg-[#F9FAFB] p-3">
      <label className="text-[12.5px] font-semibold text-[#334155]" htmlFor="hd-ai-need">Not sure where to look? Describe what you need</label>
      <Textarea id="hd-ai-need" value={need} maxLength={1000} onChange={(e) => setNeed(e.target.value)}
        placeholder="e.g. I'm starting a new job next week and need a laptop and email" rows={2} />
      <AiSuggest form="portal_request" plain applyLabel="Choose this" text={{ need }}
        fields={{ item: ["", (v: string) => onPick(v)] }} />
    </div>
  );
}

/** Bind a CI picker's object state: the panel works with the CI's id. */
export function ciBinding<T extends { id: number; name?: string | null }>(ci: T | null, setCi: (c: any) => void): AiBinding {
  return [ci ? String(ci.id) : "", (v: string, label: string) => setCi({ id: Number(v), name: label.split(" · ")[0] })];
}
