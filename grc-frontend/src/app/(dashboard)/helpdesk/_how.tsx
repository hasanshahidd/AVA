"use client";

/** The short "How this works" note at the top of a Help Desk screen. Collapsed by default; the
 *  open/closed choice is remembered per page (or per `id`) in localStorage. Private file: not a route. */
import { useEffect, useState, type ReactNode } from "react";
import { usePathname } from "next/navigation";
import { ChevronDown, ChevronRight, Info } from "lucide-react";

export function HowThisWorks({ children, id }: { children: ReactNode; id?: string }) {
  const path = usePathname();
  const key = `hd-how:${id || path}`;
  const [open, setOpen] = useState(false);
  useEffect(() => {
    try { setOpen(localStorage.getItem(key) === "1"); } catch { /* storage blocked: stay collapsed */ }
  }, [key]);
  const toggle = () => {
    const next = !open;
    setOpen(next);
    try { localStorage.setItem(key, next ? "1" : "0"); } catch { /* storage blocked: choice not kept */ }
  };
  return (
    <div className="rounded-xl border border-[#BFDBFE] bg-[#EFF6FF] text-[12.5px] leading-relaxed text-[#1E3A5F]">
      <button
        type="button"
        onClick={toggle}
        aria-expanded={open}
        className="flex w-full items-center gap-2.5 px-4 py-2 text-left font-semibold text-[#0F172A]"
      >
        <Info size={16} className="shrink-0 text-[#005B96]" />
        <span className="flex-1">How this works</span>
        {open ? <ChevronDown size={15} className="text-[#005B96]" /> : <ChevronRight size={15} className="text-[#005B96]" />}
      </button>
      {open && <div className="px-4 pb-3 pl-[42px]">{children}</div>}
    </div>
  );
}
