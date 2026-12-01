"use client";

/**
 * The form-wide side of "Fill with AI" (rd-forms). Every Help Desk Modal is a scope: the one <AiSuggest> inside
 * it registers here, the Modal's header band shows a "Fill with AI" button, and each <Field> whose label matches a
 * suggested field shows an inline chip with the value, its confidence and "Use". No imports from _admin.tsx
 * (it imports this file). Private file: not a route.
 */
import { createContext, useContext, useMemo, useState, type ReactNode } from "react";
import { Loader2, Sparkles } from "lucide-react";

/** One field's AI value. `filled`: already written into the field (auto-fill; `undo` puts the old value back);
 *  otherwise a suggestion for a field the person changed (`apply` writes it). `source` "knowledge base" or "ai". */
export type AiChip = {
  value: string; confidence: number; reason: string; source?: string; filled?: boolean;
  apply: () => void; undo?: () => void;
};
export type AiFill = {
  id: string;
  run: () => void;
  busy: boolean;
  ready: boolean;   // false: AI off for this tenant (the button stays, disabled, with the reason as its tooltip)
  title: string;    // tooltip
  chips: Record<string, AiChip>; // by labelKey(field label)
};
type Ctx = { fill: AiFill | null; setFill: (f: AiFill | null | ((prev: AiFill | null) => AiFill | null)) => void; header: boolean };
const AiFillCtx = createContext<Ctx | null>(null);

/** "What's it about?" and "whats it about" match: the server's field label vs the form's <Field label>. */
export const labelKey = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
export const confidenceWord = (c: number) => (c >= 0.8 ? "High" : c >= 0.65 ? "Medium" : "Low");

/** header: the scope shows its own "Fill with AI" button (a Modal header), so the panel need not repeat it. */
export function AiFillScope({ children, header = false }: { children: ReactNode; header?: boolean }) {
  const [fill, setFill] = useState<AiFill | null>(null);
  const value = useMemo(() => ({ fill, setFill, header }), [fill, header]);
  return <AiFillCtx.Provider value={value}>{children}</AiFillCtx.Provider>;
}

export const useAiFillScope = () => useContext(AiFillCtx);

export function AiFillButton({ className = "" }: { className?: string }) {
  const f = useContext(AiFillCtx)?.fill;
  if (!f) return null;
  return (
    <button type="button" onClick={f.run} disabled={!f.ready || f.busy} title={f.title} aria-label="Fill with AI"
      className={`inline-flex h-8 shrink-0 items-center gap-1.5 rounded-[9px] border border-[#005B96]/30 bg-[#F0F6FB] px-3 text-[12.5px] font-semibold text-[#005B96] transition hover:bg-[#E1EEF7] disabled:cursor-not-allowed disabled:opacity-55 ${className}`}>
      {f.busy ? <Loader2 size={14} className="animate-spin" /> : <Sparkles size={14} />}
      {f.busy ? "Filling…" : "Fill with AI"}
    </button>
  );
}

/** Under a <Field>: "AI" / "From knowledge base" when the field was filled for you (with Undo), or the AI's
 *  value for a field you changed yourself (with Use). */
export function AiFieldChip({ label }: { label: string }) {
  const c = useContext(AiFillCtx)?.fill?.chips[labelKey(label)];
  if (!c) return null;
  const kb = c.source === "knowledge base";
  return (
    <span className="mt-1 flex flex-wrap items-center gap-1.5 rounded-lg bg-[#F0F6FB] px-2 py-1 text-[11.5px] text-[#334155]" title={c.reason || undefined}>
      <Sparkles size={12} className="shrink-0 text-[#005B96]" />
      {c.filled ? (
        <span className="rounded-full bg-[#005B96]/10 px-1.5 text-[10.5px] font-semibold text-[#005B96]">{c.source === "past ticket" ? "From a past ticket" : kb ? "From knowledge base" : "AI"}</span>
      ) : (
        <>
          <span className="text-[#64748B]">AI suggests</span>
          <span className="max-w-[22rem] truncate font-semibold text-[#0F172A]" title={c.value}>{c.value}</span>
        </>
      )}
      <span className="text-[10.5px] text-[#64748B]" title="How sure it is">{confidenceWord(c.confidence)} · {Math.round(c.confidence * 100)}%</span>
      {c.filled ? (
        c.undo && <button type="button" onClick={(e) => { e.preventDefault(); c.undo?.(); }}
          className="ml-auto rounded-md px-1.5 font-semibold text-[#005B96] hover:bg-[#005B96]/10">Undo</button>
      ) : (
        <button type="button" onClick={(e) => { e.preventDefault(); c.apply(); }}
          className="ml-auto rounded-md px-1.5 font-semibold text-[#005B96] hover:bg-[#005B96]/10">Use</button>
      )}
    </span>
  );
}
