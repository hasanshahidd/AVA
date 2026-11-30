"use client";

/** Knowledge base tabs (owner #22: one KB entry in the sidebar): Articles | To review (N), the AI drafts from
 *  resolved tickets waiting for review (?tab=review, KB authors only). */
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { BookOpen, Sparkles } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { useHd } from "../_ui";

/** `waiting`: the review tab's own fresh count (so the badge drops the moment a draft is published or
 *  discarded); otherwise the tabs fetch it themselves. */
export function KbTabs({ waiting: fresh }: { waiting?: number } = {}) {
  const review = useSearchParams()?.get("tab") === "review";
  const canAuthor = usePermissions().hasPermission("helpdesk:kb:author");
  const { data } = useHd<{ counts?: { review?: number } }>("/helpdesk/kb/captured?view=review");
  const waiting = (fresh ?? data?.counts?.review) || 0;
  const tab = (href: string, active: boolean, children: React.ReactNode) => (
    <Link href={href} aria-current={active ? "page" : undefined}
      className={`inline-flex items-center gap-1.5 border-b-2 px-3 pb-2 text-[13px] font-medium ${active
        ? "border-[var(--color-base)] text-[var(--color-base)]" : "border-transparent text-slate-500 hover:text-slate-700"}`}>
      {children}
    </Link>
  );
  if (!canAuthor) return null; // one tab only: no tab row
  return (
    <div className="flex gap-1 border-b border-slate-200">
      {tab("/helpdesk/kb", !review, <><BookOpen size={14} /> Articles</>)}
      {tab("/helpdesk/kb?tab=review", review, <>
        <Sparkles size={14} /> To review
        <span title={`${waiting} AI draft${waiting === 1 ? "" : "s"} from resolved tickets waiting for review`}
          className={`rounded-full px-1.5 text-[11px] font-semibold ${waiting > 0 ? "bg-[var(--color-base)] text-white" : "bg-slate-100 text-slate-500"}`}>{waiting}</span>
      </>)}
    </div>
  );
}
