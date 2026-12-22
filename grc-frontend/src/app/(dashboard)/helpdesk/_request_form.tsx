"use client";

/**
 * A catalogue item's request form (r18): the questions an admin sets on the item (Service catalogue → Request
 * items → the item → Request form), answered on the portal, read and edited on the ticket. Backend:
 * custom_fields.py (questions are grc_hd_custom_field rows with request_item_id; answers live in the ticket's
 * custom_fields). The server checks every answer per type; this file only shapes them. Private file: not a route.
 *
 * UI values: a person is {email, name}, a CI {id, name}, a multiple choice a string list, yes/no a boolean;
 * `answersPayload` turns them into what the server stores (email, CI id).
 */
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Search, User, X } from "lucide-react";
import { apiClient } from "@/lib/api";
import { Input, Select, Textarea } from "./_admin";
import { HowThisWorks } from "./_how";
import { AffectedCiPicker } from "./_ci";
import { AssetPicker } from "./portal/_asset_picker";
import { AiToolPicker } from "./_aitool";
import { Question } from "./portal/_portal_ui";

export type QType = "text" | "textarea" | "number" | "date" | "select" | "multiselect" | "yesno" | "user" | "ci" | "aitool";
export type FormQuestion = {
  id: number; label: string; field_type: QType; options: string[]; required: boolean;
  help_text?: string | null; show_if?: { field_id: number; equals: string } | null;
};
export type FormAnswers = Record<string, any>;
/** The read model the ticket APIs return (custom_fields.request_form_block). */
export type RequestFormBlock = {
  item_id: number; questions: FormQuestion[]; answers: Record<string, any>; missing: string[];
  rows: { id: number; label: string; type: QType; value: any; text: string | null; email?: string; ci_id?: number }[];
};

export const TYPE_LABEL: Record<QType, string> = {
  text: "Short text", textarea: "Long text", number: "Number", date: "Date", select: "Single choice",
  multiselect: "Multiple choice", yesno: "Yes or no", user: "Person", ci: "Configuration item",
  aitool: "AI tools",
};

const isEmpty = (v: any) => v == null || v === "" || (Array.isArray(v) && v.length === 0);

/** How an answer reads ("" when unanswered). */
export function answerText(v: any): string {
  if (typeof v === "boolean") return v ? "Yes" : "No";
  if (Array.isArray(v)) return v.join(", ");
  if (v && typeof v === "object") return String(v.name || v.email || v.id || "");
  return v == null ? "" : String(v);
}

const matches = (v: any, equals: string) => (Array.isArray(v) ? v.includes(equals) : !isEmpty(v) && answerText(v) === equals);

/** The questions shown for these answers (a show-if source is always an earlier question). */
export function shownQuestions(qs: FormQuestion[], answers: FormAnswers): FormQuestion[] {
  const shown = new Set<number>();
  return qs.filter((q) => {
    const c = q.show_if;
    const ok = !c || (shown.has(c.field_id) && matches(answers[String(c.field_id)], c.equals));
    if (ok) shown.add(q.id);
    return ok;
  });
}

export const missingQuestions = (qs: FormQuestion[], answers: FormAnswers) =>
  shownQuestions(qs, answers).filter((q) => q.required && isEmpty(answers[String(q.id)]));

/** The shown, answered questions as the server stores them: a person's email, a CI's id. */
export function answersPayload(qs: FormQuestion[], answers: FormAnswers): Record<string, any> {
  const out: Record<string, any> = {};
  for (const q of shownQuestions(qs, answers)) {
    const v = answers[String(q.id)];
    if (isEmpty(v)) continue;
    out[String(q.id)] = q.field_type === "user" ? v.email : q.field_type === "ci" ? v.id
      : q.field_type === "number" && Number.isFinite(Number(v)) ? Number(v) : v;
  }
  return out;
}

/** UI values from a ticket's stored answers (a person and a CI get their names back from `rows`). */
export function answersFromBlock(b: RequestFormBlock): FormAnswers {
  const out: FormAnswers = { ...b.answers };
  for (const r of b.rows) {
    if (r.type === "user" && r.email) out[String(r.id)] = { email: r.email, name: r.text || r.email };
    if (r.type === "ci" && r.ci_id != null) out[String(r.id)] = { id: r.ci_id, name: r.text || `CI ${r.ci_id}` };
  }
  return out;
}

const TEXT_SENT = 10; // typed answers read by "Fill with AI" (the API takes 16 texts; the details page sends 4)

/** owner 22 Dec: "Fill with AI" bindings for a request form's questions, as fields "q<id>". The AI answers choices,
 *  yes/no, AI tools and text; a person, CI, date or number stays the requester's pick. A multiple choice (and the AI
 *  tools) travels as "\n"-joined values; typed text answers are also sent as text the AI reads. */
export function aiFillBinds(qs: FormQuestion[], answers: FormAnswers, set: (fn: (a: FormAnswers) => FormAnswers) => void) {
  const fields: Record<string, { value: string; set: (v: string) => void }> = {};
  const text: Record<string, string> = {};
  for (const q of qs) {
    const id = String(q.id), v = answers[id], key = `q${q.id}`;
    const put = (x: any) => set((a) => ({ ...a, [id]: x }));
    if (q.field_type === "multiselect" || q.field_type === "aitool") {
      fields[key] = { value: Array.isArray(v) ? v.join("\n") : "", set: (s) => put(s ? s.split("\n").filter(Boolean) : null) };
    } else if (q.field_type === "yesno") {
      fields[key] = { value: v === true ? "true" : v === false ? "false" : "", set: (s) => put(s === "true" ? true : s === "false" ? false : null) };
    } else if (q.field_type === "select") {
      fields[key] = { value: v ?? "", set: (s) => put(s || null) };
    } else if (q.field_type === "text" || q.field_type === "textarea") {
      fields[key] = { value: v ?? "", set: (s) => put(s) };
      if (typeof v === "string" && v.trim() && Object.keys(text).length < TEXT_SENT) text[key] = v;
    }
  }
  return { fields, text };
}

/** The shown questions as labelled controls; `showErrors` marks the required ones still empty; `tagFor` adds a tag
 *  (e.g. the "AI" fill tag with Undo) next to a question's label. */
export function FormFields({ questions, answers, onChange, showErrors, ci, tagFor }: {
  questions: FormQuestion[]; answers: FormAnswers; onChange: (a: FormAnswers) => void; showErrors?: boolean;
  ci: "portal" | "agent"; tagFor?: (q: FormQuestion) => ReactNode;
}) {
  const set = (id: number, v: any) => onChange({ ...answers, [String(id)]: v });
  return (
    <div className="grid gap-4 md:grid-cols-2">
      {shownQuestions(questions, answers).map((q) => (
        <div key={q.id} className={q.field_type === "textarea" || q.field_type === "multiselect" || q.field_type === "aitool" ? "md:col-span-2" : ""}>
          <Question label={q.label} required={q.required}
            tag={q.help_text || tagFor ? <>{q.help_text && <HowThisWorks compact>{q.help_text}</HowThisWorks>}{tagFor?.(q)}</> : undefined}
            error={showErrors && q.required && isEmpty(answers[String(q.id)]) ? "Please answer this." : null}>
            <QuestionControl q={q} value={answers[String(q.id)]} onChange={(v) => set(q.id, v)} ci={ci} />
          </Question>
        </div>
      ))}
    </div>
  );
}

function QuestionControl({ q, value, onChange, ci }: { q: FormQuestion; value: any; onChange: (v: any) => void; ci: "portal" | "agent" }) {
  switch (q.field_type) {
    case "textarea":
      return <Textarea aria-label={q.label} rows={3} maxLength={4000} value={value ?? ""} onChange={(e) => onChange(e.target.value)} />;
    case "number":
      return <Input aria-label={q.label} type="number" step="any" value={value ?? ""} onChange={(e) => onChange(e.target.value)} />;
    case "date":
      return <Input aria-label={q.label} type="date" value={value ?? ""} onChange={(e) => onChange(e.target.value)} />;
    case "select":
      return (
        <Select aria-label={q.label} value={value ?? ""} onChange={(e) => onChange(e.target.value)}>
          <option value="">Choose…</option>
          {q.options.map((o) => <option key={o} value={o}>{o}</option>)}
        </Select>
      );
    case "multiselect": {
      const list: string[] = Array.isArray(value) ? value : [];
      return (
        <div role="group" aria-label={q.label} className="flex flex-wrap gap-x-4 gap-y-1.5">
          {q.options.map((o) => (
            <label key={o} className="inline-flex items-center gap-2 text-[13px] text-[#334155]">
              <input type="checkbox" className="h-4 w-4 rounded border-slate-300 accent-[#005B96]" checked={list.includes(o)}
                onChange={(e) => onChange(e.target.checked ? [...list, o] : list.filter((x) => x !== o))} />
              {o}
            </label>
          ))}
        </div>
      );
    }
    case "yesno":
      return (
        <div role="radiogroup" aria-label={q.label} className="inline-flex overflow-hidden rounded-[9px] border border-[#E2E5EC]">
          {[true, false].map((b) => (
            <button key={String(b)} type="button" role="radio" aria-checked={value === b} onClick={() => onChange(value === b ? null : b)}
              className={`px-4 py-1.5 text-[13px] font-medium ${value === b ? "bg-[#005B96] text-white" : "bg-white text-[#334155] hover:bg-[#F6F7FB]"}`}>
              {b ? "Yes" : "No"}
            </button>
          ))}
        </div>
      );
    case "user":
      return <PersonPicker label={q.label} value={value ?? null} onChange={onChange} />;
    case "ci":
      return ci === "portal"
        ? <AssetPicker value={value ?? null} onChange={onChange} />
        : <AffectedCiPicker value={value ?? null} onChange={(c) => onChange(c ? { id: c.id, name: c.name || c.code || `CI ${c.id}` } : null)} />;
    case "aitool":
      return <AiToolPicker label={q.label} value={value} onChange={onChange} />;
    default:
      return <Input aria-label={q.label} maxLength={2000} value={value ?? ""} onChange={(e) => onChange(e.target.value)} />;
  }
}

type Person = { email: string; name: string; team?: boolean };

/** Pick an active person from the directory (GET /helpdesk/form-people). Before anything is typed it lists the
 *  requester, then their team, then other people (owner 22 Dec). */
function PersonPicker({ label, value, onChange }: { label: string; value: Person | null; onChange: (p: Person | null) => void }) {
  const [q, setQ] = useState("");
  const [people, setPeople] = useState<Person[]>([]);
  const [open, setOpen] = useState(false);
  const seq = useRef(0);
  const box = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => { if (box.current && !box.current.contains(e.target as Node)) setOpen(false); };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("mousedown", onDown); document.removeEventListener("keydown", onKey); };
  }, [open]);
  useEffect(() => {
    if (value || !open) return;
    const mine = ++seq.current;
    apiClient.get(`/helpdesk/form-people${q.trim() ? `?q=${encodeURIComponent(q.trim())}` : ""}`)
      .then((r) => { if (mine === seq.current) setPeople(r.data?.people || []); })
      .catch(() => { if (mine === seq.current) setPeople([]); });
  }, [q, value, open]);

  if (value) {
    return (
      <div className="flex items-center justify-between gap-2 rounded-lg border border-[#005B96]/30 bg-[#005B96]/5 px-3 py-2">
        <span className="flex min-w-0 items-center gap-2 text-[13px] text-[#0F172A]">
          <User size={14} className="shrink-0 text-[#005B96]" /><span className="truncate">{value.name}</span>
        </span>
        <button type="button" onClick={() => onChange(null)} aria-label={`Clear ${label}`}
          className="grid h-6 w-6 shrink-0 place-items-center rounded text-slate-500 hover:bg-white"><X size={14} /></button>
      </div>
    );
  }
  return (
    <div ref={box} className="relative">
      <Search size={15} className="absolute left-3 top-[18px] -translate-y-1/2 text-slate-400" />
      <input value={q} onChange={(e) => { setQ(e.target.value); setOpen(true); }} onFocus={() => setOpen(true)}
        placeholder="Search people by name or email…" aria-label={label}
        className="w-full rounded-lg border border-slate-200 bg-white py-2 pl-9 pr-3 text-sm outline-none placeholder:text-[#94A3B8] focus:border-[#005B96] focus:ring-2 focus:ring-[#005B96]/15" />
      {open && (
        <div className="absolute left-0 right-0 top-full z-30 mt-1 max-h-56 overflow-y-auto rounded-lg border border-slate-200 bg-white shadow-lg">
          {people.length === 0
            ? <div className="px-3 py-2 text-[12.5px] text-slate-400">{q.trim() ? "No one matches." : "Type a name to search."}</div>
            : people.map((p) => (
              <button key={p.email} type="button" onClick={() => { onChange(p); setOpen(false); setQ(""); }}
                className="block w-full px-3 py-2 text-left hover:bg-[#F6F7FB]">
                <span className="flex items-center gap-2 text-[13px] text-[#0F172A]"><span className="truncate">{p.name}</span>
                  {p.team && <span className="shrink-0 rounded-full bg-[#005B96]/10 px-1.5 py-0.5 text-[10.5px] font-semibold text-[#005B96]">Your team</span>}</span>
                <span className="block truncate text-[11px] text-slate-400">{p.email}</span>
              </button>
            ))}
        </div>
      )}
    </div>
  );
}
