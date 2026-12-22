"use client";

/**
 * F16: the "AI tools" answer type, shared by request-form questions and ticket custom fields. The value is a
 * list of AI catalogue keys; the choices come from GET /helpdesk/form-ai-tools (the live catalogue, names only).
 * The server rejects any key that is not a catalogue tool. Owner 22 Dec: the tools found on this organization's hosts
 * (Inventory > AI) come first from the server, marked "Already in use here". Private file: not a route.
 */
import { useEffect, useRef, useState } from "react";
import { Search, X } from "lucide-react";
import { apiClient } from "@/lib/api";

export type AiTool = { key: string; name: string; category_label: string; provider: string; in_use?: boolean };

let cache: Promise<AiTool[]> | null = null;
const loadTools = () => {
  cache ??= apiClient.get("/helpdesk/form-ai-tools").then((r) => (r.data?.tools || []) as AiTool[])
    .catch(() => { cache = null; return [] as AiTool[]; });
  return cache;
};

/** The catalogue's AI tools (loaded once per page). */
export function useAiTools(): AiTool[] {
  const [tools, setTools] = useState<AiTool[]>([]);
  useEffect(() => { let live = true; loadTools().then((t) => { if (live) setTools(t); }); return () => { live = false; }; }, []);
  return tools;
}

/** Keys as names ("" for none); an unknown key shows as itself. */
export function AiToolNames({ keys }: { keys: string[] }) {
  const tools = useAiTools();
  const byKey = new Map(tools.map((t) => [t.key, t.name]));
  return <>{keys.map((k) => byKey.get(k) || k).join(", ")}</>;
}

/** `value` may be an older free-text answer (a string): it is shown until a tool is picked. */
export function AiToolPicker({ label, value, onChange }: { label: string; value: string[] | string | null | undefined; onChange: (v: string[] | null) => void }) {
  const tools = useAiTools();
  const picked = Array.isArray(value) ? value : [];
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => { if (box.current && !box.current.contains(e.target as Node)) setOpen(false); };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("mousedown", onDown); document.removeEventListener("keydown", onKey); };
  }, [open]);
  const byKey = new Map(tools.map((t) => [t.key, t]));
  const needle = q.trim().toLowerCase();
  const shown = tools.filter((t) => !picked.includes(t.key)
    && (!needle || `${t.name} ${t.provider} ${t.category_label}`.toLowerCase().includes(needle))).slice(0, 50);
  const set = (keys: string[]) => onChange(keys.length ? keys : null);

  return (
    <div ref={box} className="relative space-y-1.5">
      {typeof value === "string" && value && <p className="m-0 text-[12px] text-[#64748B]">Answered as text: {value}</p>}
      {picked.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {picked.map((k) => (
            <span key={k} className="inline-flex items-center gap-1 rounded-md border border-[#005B96]/30 bg-[#005B96]/5 py-0.5 pl-2 pr-1 text-[12.5px] text-[#0F172A]">
              {byKey.get(k)?.name || k}
              <button type="button" aria-label={`Remove ${byKey.get(k)?.name || k}`} onClick={() => set(picked.filter((x) => x !== k))}
                className="grid h-5 w-5 place-items-center rounded text-slate-500 hover:bg-white"><X size={12} /></button>
            </span>
          ))}
        </div>
      )}
      <div className="relative">
        <Search size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
        <input value={q} onChange={(e) => { setQ(e.target.value); setOpen(true); }} onFocus={() => setOpen(true)}
          placeholder="Search AI tools…" aria-label={label}
          className="w-full rounded-lg border border-slate-200 bg-white py-2 pl-9 pr-3 text-sm outline-none placeholder:text-[#94A3B8] focus:border-[#005B96] focus:ring-2 focus:ring-[#005B96]/15" />
      </div>
      {open && (
        <div className="absolute left-0 right-0 top-full z-30 mt-1 max-h-56 overflow-y-auto rounded-lg border border-slate-200 bg-white shadow-lg">
          {shown.length === 0
            ? <div className="px-3 py-2 text-[12.5px] text-slate-400">{tools.length ? "No AI tool matches." : "Loading AI tools…"}</div>
            : shown.map((t) => (
              <button key={t.key} type="button" onClick={() => { set([...picked, t.key]); setQ(""); }}
                className="block w-full px-3 py-2 text-left hover:bg-[#F6F7FB]">
                <span className="flex items-center gap-2 text-[13px] text-[#0F172A]"><span className="truncate">{t.name}</span>
                  {t.in_use && <span className="shrink-0 rounded-full bg-emerald-50 px-1.5 py-0.5 text-[10.5px] font-semibold text-emerald-700">Already in use here</span>}</span>
                <span className="block truncate text-[11px] text-slate-400">{[t.provider, t.category_label].filter(Boolean).join(" · ")}</span>
              </button>
            ))}
        </div>
      )}
    </div>
  );
}
