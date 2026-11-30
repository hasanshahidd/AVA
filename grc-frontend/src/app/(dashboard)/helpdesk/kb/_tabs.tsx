"use client";

/** Knowledge Base tabs (ai-kb): all articles | the AI drafts from resolved tickets waiting for review. */
import Link from "next/link";
import { usePathname } from "next/navigation";
import { BookOpen, Sparkles } from "lucide-react";
import { useHd } from "../_ui";

/** `waiting`: the page's own fresh count (the drafts page passes it so the badge drops the moment a draft is
 *  published or discarded); otherwise the tabs fetch it themselves. */
export function KbTabs({ waiting: fresh }: { waiting?: number } = {}) {
  const path = usePathname();
  const { data } = useHd<{ counts?: { review?: number } }>("/helpdesk/kb/captured?view=review");
  const waiting = (fresh ?? data?.counts?.review) || 0;
  const tab = (href: string, active: boolean, children: React.ReactNode) => (
    <Link href={href}
      className={`inline-flex items-center gap-1.5 border-b-2 px-3 pb-2 text-[13px] font-medium ${active
        ? "border-[var(--color-base)] text-[var(--color-base)]" : "border-transparent text-slate-500 hover:text-slate-700"}`}>
      {children}
    </Link>
  );
  return (
    <div className="flex gap-1 border-b border-slate-200">
      {tab("/helpdesk/kb", path === "/helpdesk/kb", <><BookOpen size={14} /> All articles</>)}
      {tab("/helpdesk/kb/captured", path === "/helpdesk/kb/captured", <>
        <Sparkles size={14} /> Captured from resolved tickets
        <span title={`${waiting} AI draft${waiting === 1 ? "" : "s"} waiting for review`}
          className={`rounded-full px-1.5 text-[11px] font-semibold ${waiting > 0 ? "bg-[var(--color-base)] text-white" : "bg-slate-100 text-slate-500"}`}>{waiting}</span>
      </>)}
    </div>
  );
}
