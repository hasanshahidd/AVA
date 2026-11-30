"use client";

/** The RCA tab of an incident or a failed change (rd-rca-kb): its root cause lives on a Problem, so this shows that
 *  problem's analysis (status, summary, root cause, approval) with "Open problem"; one problem's RCA covers every
 *  ticket linked to it. With no problem yet it offers "Find root cause" (GET /helpdesk/tickets/{name}/root-cause).
 *  Private file: not a route. */
import { useEffect, useState } from "react";
import Link from "next/link";
import { ExternalLink, Search, Sparkles } from "lucide-react";
import { Btn } from "../../_admin";
import { useHd } from "../../_ui";
import { RichView } from "@/components/editor/RichView";
import { CARD, Callout, Pill, TONE, useRcaZone, whenAt } from "./_rca_parts";
import { FindRootCauseDialog } from "./_find_root_cause";

const POLL_MS = 4000;
type Analysis = {
  status: "running" | "done" | "failed"; title?: string | null; summary?: string | null; cause?: string | null;
  confidence?: string | null; finished_at?: string | null; approved_by?: string | null; approved_at?: string | null;
  approved_root_cause?: string | null; error?: string | null;
};
type Answer = {
  rules: { mode: string; tab: boolean; find: boolean; why: string | null };
  problem: { name: string; subject?: string | null; status?: string | null; root_cause?: string | null; linked: number; analysis: Analysis | null } | null;
};

const Label = ({ children }: { children: React.ReactNode }) => (
  <div className="mb-1 text-[10.5px] font-bold uppercase tracking-[.07em] text-slate-400">{children}</div>
);

export function LinkedRootCause({ name, canManage, onChanged }: { name: string; canManage: boolean; onChanged: (msg: string) => void }) {
  useRcaZone(); // times in the workspace zone, as the RCA panel shows them
  const { data, error, reload } = useHd<Answer>(`/helpdesk/tickets/${encodeURIComponent(name)}/root-cause`);
  const [finding, setFinding] = useState(false);
  const a = data?.problem?.analysis;
  useEffect(() => {
    if (a?.status !== "running") return;
    const t = setInterval(reload, POLL_MS);
    return () => clearInterval(t);
  }, [a?.status, reload]);

  if (error) return <Callout tone="red" title="Could not load the root cause">{error}</Callout>;
  if (!data) return <p className="text-[13px] text-slate-400">Loading the root cause…</p>;
  const p = data.problem;
  const dialog = finding && (
    <FindRootCauseDialog name={name} onClose={() => setFinding(false)}
      onDone={(m) => { setFinding(false); reload(); onChanged(m); }} />
  );

  if (!p) {
    return (
      <div className={`${CARD} flex flex-col items-center gap-3 px-4 py-8 text-center`}>
        <Search size={26} className="text-[#005B96]/40" />
        <p className="m-0 text-[14px] font-semibold text-slate-700">No root cause analysis yet</p>
        <p className="m-0 max-w-lg text-[12.5px] text-slate-500">
          The root cause is found on a problem: raise one from this ticket, or link it to an open problem that already
          holds similar tickets, and the AI analyses it there. Its result shows here.
        </p>
        {data.rules.find && canManage ? <Btn variant="primary" icon={<Search size={14} />} onClick={() => setFinding(true)}>Find root cause</Btn>
          : <p className="m-0 text-[12px] text-slate-400">{data.rules.why || "A problem manager can find the root cause."}</p>}
        {dialog}
      </div>
    );
  }

  const cause = a?.approved_root_cause || a?.cause;
  return (
    <div className={`${CARD} flex flex-col gap-4 p-4`}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wide text-slate-400"><Sparkles size={13} /> Root cause from problem #{p.name}</div>
          <h2 className="mt-1 text-[16px] font-semibold leading-snug text-slate-800" title={p.subject || undefined}>{p.subject || `Problem #${p.name}`}</h2>
          <p className="m-0 text-[12px] text-slate-500">{[p.status, `covers ${p.linked} linked ticket${p.linked === 1 ? "" : "s"}`].filter(Boolean).join(" · ")}</p>
        </div>
        <Link href={`/helpdesk/tickets/${encodeURIComponent(p.name)}?tab=rca`}
          className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#005B96]/25 bg-white px-3 text-[12.5px] font-medium text-[#005B96] hover:bg-[#F5F9FC]">
          <ExternalLink size={14} /> Open problem
        </Link>
      </div>
      {!a ? (
        <Callout title="The problem has no analysis yet">Open the problem and run the root cause analysis there.</Callout>
      ) : a.status === "running" ? (
        <Callout tone="blue" title="The analysis is running">It collects the evidence and writes the RCA; this updates by itself.</Callout>
      ) : a.status === "failed" ? (
        <Callout tone="red" title="The analysis failed">{a.error || "Open the problem and analyse again."}</Callout>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2 text-[12.5px] text-slate-500">
            {a.approved_by ? <><Pill cls={TONE.green}>Approved</Pill> by {a.approved_by} on {whenAt(a.approved_at)}</>
              : <><Pill cls={TONE.amber}>Draft — awaiting approval on the problem</Pill> analysed {whenAt(a.finished_at)}</>}
            {a.confidence && <Pill cls={TONE.gray}>{a.confidence} confidence</Pill>}
          </div>
          {(a.title || a.summary) && (
            <div><Label>Summary</Label>
              {a.title && <p className="m-0 text-[13.5px] font-semibold text-slate-800">{a.title}</p>}
              {a.summary && <p className="m-0 mt-0.5 text-[13px] text-slate-600">{a.summary}</p>}
            </div>
          )}
          {cause && (
            <div><Label>{a.approved_root_cause ? "Root cause (approved)" : "Probable root cause"}</Label>
              <div className="rounded-lg bg-slate-50 px-3 py-2 text-[13px] text-slate-700"><RichView value={cause} /></div>
            </div>
          )}
        </>
      )}
    </div>
  );
}
