"use client";

/**
 * AI field suggestions for any Help Desk form (POST /helpdesk/ai/suggest-fields).
 *
 * Drop one <AiSuggest> into a form: it watches what the person types (`text`), asks the server ~800 ms after
 * they stop (an older request is cancelled; 60 s cap: the server allows 25 s per try and retries once, as a cold
 * first call can take over 12 s) and lists the suggested values with a confidence and a
 * one-line reason. Nothing changes until the person clicks Apply (one field) or Apply all, and Apply all
 * skips every field the person already changed. The server decides which fields of the form may be
 * suggested and only returns values from the form's real options. Without an AI connection it shows one
 * muted line and the form works as before. Applied suggestions are audited (POST /helpdesk/ai/accepted).
 *
 * Bind fields one of two ways:
 *   fields={{ subject: [subject, setSubject], team: [team, setTeam] }}   separate useState values
 *   obj={f} patch={(p) => setF((x) => ({ ...x, ...p }))}                  one state object (one update)
 * "Fill with AI" (rd-forms) asks at once. In a Modal the button sits in its header band and each <Field> whose
 * label matches a suggestion shows an inline chip (_ai_scope.tsx); outside one the panel carries the button.
 * Private file: not a route.
 */
import { useEffect, useId, useRef, useState } from "react";
import { Loader2, Sparkles } from "lucide-react";
import { apiClient } from "@/lib/api";
import { Btn, Textarea, hdCall } from "./_admin";
import { confidenceWord, labelKey, useAiFillScope, type AiChip } from "./_ai_scope";

export type AiValue = string | number | boolean | null;
export type AiBinding = [AiValue | undefined, (v: any, label: string) => void];
type Suggestion = { field: string; field_label: string; value: AiValue; label: string; confidence: number; reason: string };
type Result = { configured?: boolean; enabled?: boolean; message?: string; error?: string; note?: string; suggestions?: Suggestion[] };
type Status = { configured: boolean; form_suggestions: boolean; email_category: boolean };

const DEBOUNCE_MS = 800;
const TIMEOUT_MS = 60000; // r10: above the server's 2 × 25 s (ai_assist.TIMEOUT_S, one retry)
const MIN_CHARS = 8;
export const AI_OFF = "AI suggestions are off: an admin can connect an AI provider in Settings → AI.";
const AI_DISABLED = "AI form suggestions are turned off: an admin can turn them on in Settings → AI.";
const FILL_TITLE = "Suggests values for this form from what you typed. Nothing changes until you Apply.";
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
const filled = (t: Record<string, string | null | undefined>) =>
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
  const [result, setResult] = useState<Result | null>(null);
  const [busy, setBusy] = useState(false);
  const inflight = useRef<AbortController | null>(null);

  const cleanText = Object.fromEntries(Object.entries(text).filter(([, v]) => typeof v === "string" && v.trim())) as Record<string, string>;
  const textRef = useRef(cleanText);
  textRef.current = cleanText;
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
  const typedEnough = () => !!ticket || Object.values(textRef.current).join(" ").trim().length >= MIN_CHARS;
  const run = () => {
    if (!on) return;
    if (!typedEnough()) { setResult({ note: NEED_TEXT }); return; }
    void ask();
  };

  // r11: an existing record opens with its text already filled; auto-ask only once the user types
  // (a ticket form still reads its ticket straight away; Fill with AI always asks)
  const openedWith = useRef(key);
  const sawRestore = useRef(false);
  // r12: Apply changed the form, not the user: hold new asks (they replaced "applied" with a fresh
  // Team suggestion ~2 s later) until the user edits a text field. The text as Apply left it.
  const holdAt = useRef<string | null>(null);
  useEffect(() => {
    if (!on) return;
    // r12: a restored draft opens filled, like an existing record: wait for an edit
    if (restored && !sawRestore.current) { sawRestore.current = true; openedWith.current = key; }
    if (holdAt.current !== null) {
      if (holdAt.current === textKey) return;
      holdAt.current = null;
    }
    if (!typedEnough() || (key === openedWith.current && !ticket)) { setResult(null); return; }
    const timer = setTimeout(() => void ask(), DEBOUNCE_MS);
    // a cancelled ask must not leave the spinner on (the next ask sets it again when it starts)
    return () => { clearTimeout(timer); inflight.current?.abort(); setBusy(false); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, on, restored]);

  const touched = (k: string) => norm(current.current[k]) !== (initial.current?.[k] ?? "") && norm(current.current[k]) !== applied.current[k];
  const shown = (result?.suggestions || []).filter((s) => s.field in values && norm(values[s.field]) !== norm(s.value));
  const fresh = shown.filter((s) => !touched(s.field));

  const apply = (list: Suggestion[]) => {
    if (!list.length) return;
    const p: Record<string, AiValue> = {};
    for (const s of list) { p[s.field] = s.value; applied.current[s.field] = norm(s.value); }
    const after: Record<string, string | null | undefined> = { ...text };
    for (const s of list) if (s.field in text) after[s.field] = s.value == null ? "" : String(s.value);
    holdAt.current = JSON.stringify(filled(after));
    if (fields) for (const s of list) fields[s.field]?.[1](s.value, s.label);
    else patch?.(p);
    hdCall("post", "/helpdesk/ai/accepted", {
      form, fields: list.map((s) => ({ field: s.field, before: current.current[s.field] ?? null, after: s.value })),
    }); // audit only: the form already has the value, so a failed audit is not shown
  };

  // Register with the surrounding Modal (header button + per-field chips). Callbacks go through a ref so the
  // registration changes only when what it shows changes (no render loop).
  const live = useRef({ run, apply, shown });
  live.current = { run, apply, shown };
  const ready = on && result?.configured !== false && result?.enabled !== false;
  const offTitle = !status ? "" : !status.configured || result?.configured === false ? (result?.message || AI_OFF) : AI_DISABLED;
  const chipsKey = JSON.stringify(shown.map((s) => [s.field, s.value, s.confidence]));
  const setFill = scope?.setFill;
  useEffect(() => {
    if (!setFill || !status) return;
    const chips: Record<string, AiChip> = {};
    for (const s of live.current.shown) {
      chips[labelKey(s.field_label)] = { value: s.label, confidence: s.confidence, reason: s.reason, apply: () => live.current.apply([s]) };
    }
    setFill({ id: myId, run: () => live.current.run(), busy, ready, title: ready ? FILL_TITLE : offTitle, chips });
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

  return (
    <div className="rounded-[10px] border border-[#005B96]/15 bg-[#F5F9FC] px-3 py-2" aria-live="polite">
      <div className="flex items-center gap-2">
        <Sparkles size={14} className="shrink-0 text-[#005B96]" />
        <span className="flex-1 text-[12px] font-semibold text-[#0F172A]">
          {plain ? "Suggestions" : "AI suggestions"}
          {busy && <Loader2 size={12} className="ml-1.5 inline animate-spin text-[#64748B]" />}
        </span>
        {fresh.length > 0 && (
          <Btn variant="subtle" className="!h-7 !px-2 !text-[12px]" onClick={() => apply(fresh)}
            title="Fills every suggested field you haven't changed yourself">Apply all ({fresh.length})</Btn>
        )}
        {ownButton && <FillBtn busy={busy} onClick={run} />}
      </div>
      {shown.length === 0 ? (
        <p className="m-0 mt-0.5 text-[11.5px] text-[#64748B]">
          {result?.error || (busy ? (ticket ? "Reading this ticket… (the first suggestion can take up to a minute)" : "Reading what you typed…")
            // r10: once suggestions were applied the form is filled: say so, not "add a little more detail"
            : Object.keys(applied.current).length ? `Form filled from ${plain ? "the" : "AI"} suggestions. Check it and change anything that isn't right.`
            : result?.note || (result ? (ticket
              ? "No confident suggestion from this ticket yet. Add a reply or note to it, or type here, then press Fill with AI."
              : "No confident suggestion from this yet: add a little more detail, then press Fill with AI.")
            : ticket ? "Press Fill with AI: it reads this ticket and suggests values here. Nothing changes until you Apply."
            : plain ? "Describe it in your own words and we'll suggest the right options. Nothing changes until you choose."
            : "Type a description, then press Fill with AI: it suggests the other fields from your real options. Nothing changes until you Apply."))}
        </p>
      ) : (
        <ul className="m-0 mt-1.5 flex list-none flex-col gap-1.5 p-0">
          {shown.map((s) => (
            <li key={s.field} className="flex items-start gap-2 rounded-lg bg-white px-2.5 py-1.5 text-[12.5px] shadow-[0_0_0_1px_#E2E5EC]">
              <div className="min-w-0 flex-1">
                <div className="text-[#334155]">
                  <span className="text-[#64748B]">{s.field_label}:</span>{" "}
                  <span className="font-semibold text-[#0F172A]">{s.label}</span>
                  <span className="ml-1.5 rounded-full bg-[#005B96]/10 px-1.5 py-px text-[10.5px] font-semibold text-[#005B96]"
                    title="How sure the AI is">{confidenceWord(s.confidence)} · {Math.round(s.confidence * 100)}%</span>
                </div>
                {s.reason && <div className="text-[11.5px] text-[#64748B]">{s.reason}</div>}
                {touched(s.field) && <div className="text-[11px] text-amber-700">You changed this field: Apply replaces your value.</div>}
              </div>
              <Btn variant="ghost" className="!h-7 !px-2.5 !text-[12px]" onClick={() => apply([s])}>{applyLabel || "Apply"}</Btn>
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
