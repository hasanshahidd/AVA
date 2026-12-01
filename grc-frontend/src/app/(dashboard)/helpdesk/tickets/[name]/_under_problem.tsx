"use client";

/** r16 (prod #108): an incident linked to an open problem says so at the top of its Conversation: "Under problem #109
 *  · Root cause known · Workaround: …" with a link, and once the problem is a known error, "Use the workaround in a
 *  reply" (opens the reply composer with it; nothing is sent). Reads GET /tickets/{n}/root-cause (its `problem`).
 *  Nothing shows when the incident is under no problem. Private file: not a route. */
import Link from "next/link";
import { Bug } from "lucide-react";
import { useHd } from "../../_ui";
import { Btn } from "../../_admin";

type Problem = { name: string; subject?: string | null; root_cause?: string | null; workaround?: string | null; known_error?: boolean };

const text = (html?: string | null) => (html || "").replace(/<[^>]+>/g, " ").replace(/&nbsp;/g, " ").replace(/\s+/g, " ").trim();

export function UnderProblem({ name, canReply, onUse }: { name: string; canReply: boolean; onUse: (html: string) => void }) {
  const { data } = useHd<{ problem: Problem | null }>(`/helpdesk/tickets/${encodeURIComponent(name)}/root-cause`);
  const p = data?.problem;
  if (!p) return null;
  const wa = text(p.workaround);
  return (
    <section aria-label="Linked problem" className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-xl border border-[#E2E5EC] bg-white px-4 py-2.5 text-[12.5px] text-slate-700">
      <Bug size={14} className="text-slate-400" />
      <span>Under problem</span>
      <Link href={`/helpdesk/tickets/${encodeURIComponent(p.name)}`} className="font-semibold text-[#005B96] hover:underline" title={p.subject || undefined}>#{p.name}</Link>
      <span className="text-slate-400">·</span>
      <span>{text(p.root_cause) ? "Root cause known" : "Root cause not known yet"}</span>
      {p.known_error && <><span className="text-slate-400">·</span><span className="font-medium text-emerald-700">Known error</span></>}
      {wa && <><span className="text-slate-400">·</span><span className="min-w-0 flex-1 truncate" title={wa}>Workaround: {wa}</span></>}
      {p.known_error && wa && canReply && (
        <Btn onClick={() => onUse(`<p>A known workaround for this issue:</p>${p.workaround}`)}>Use the workaround in a reply</Btn>
      )}
    </section>
  );
}
