"use client";

/** "How this works" for a Help Desk screen (r13, owner: no explanatory bars above working content). A small
 *  (i) link, right-aligned under the header; a click opens the note as a popover over the page, Escape or a
 *  click outside closes it. `id` is kept for callers; nothing is remembered. Private file: not a route. */
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Info, X } from "lucide-react";

/** `compact` (r14): just the (i) icon, inline (the ticket's progress line). */
export function HowThisWorks({ children, compact }: { children: ReactNode; id?: string; compact?: boolean }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    const onDown = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    window.addEventListener("keydown", onKey);
    window.addEventListener("mousedown", onDown);
    return () => { window.removeEventListener("keydown", onKey); window.removeEventListener("mousedown", onDown); };
  }, [open]);
  return (
    <div ref={ref} className={compact ? "relative shrink-0" : "relative -my-1 flex justify-end"}>
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} title="How this works" aria-label="How this works"
        className={compact ? "grid h-7 w-7 place-items-center rounded-full text-[#005B96] hover:bg-[#005B96]/10"
          : "inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11.5px] font-semibold text-[#005B96] hover:bg-[#005B96]/10"}>
        <Info size={compact ? 15 : 13} />{!compact && " How this works"}
      </button>
      {open && (
        <div role="dialog" aria-label="How this works"
          className="absolute right-0 top-full z-30 mt-1 w-[min(560px,92vw)] rounded-xl border border-[#BFDBFE] bg-white p-3 pr-8 text-[12.5px] leading-relaxed text-[#1E3A5F] shadow-lg">
          <button type="button" onClick={() => setOpen(false)} aria-label="Close" className="absolute right-2 top-2 rounded p-0.5 text-[#64748B] hover:bg-slate-100"><X size={14} /></button>
          {children}
        </div>
      )}
    </div>
  );
}
