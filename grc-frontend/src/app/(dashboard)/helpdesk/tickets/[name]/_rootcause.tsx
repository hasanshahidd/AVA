"use client";

/** The "Root cause" tab, as the work happens (owner G6 + 30 Nov):
 *    problem:  ① Analyse (the AI RCA, its sub-tabs and evidence) → ② Approve (fills the record; hand-typed text is never
 *              overwritten without asking) → ③ Problem record (the official ITIL record, always editable by hand);
 *    incident: ① Analyse → ② Approve (feeds the incident report in Reports) → ③ Track as a problem (optional: raise or
 *              link a problem pre-filled from the approved RCA, for a recurring issue).
 *  Before an RCA has run, ② and ③ say what will happen. Sub-pages are URL-synced (?step=). Private file. */
import { useState } from "react";
import Link from "next/link";
import { ExternalLink, Search } from "lucide-react";
import { useHd } from "../../_ui";
import { Btn } from "../../_admin";
import { rcaBase } from "./_rca_parts";
import type { RcaAnswer } from "./_rca_types";
import { RcaPanel } from "./_rca";
import { ProblemRecord } from "./_problem";
import { LinkedRootCause } from "./_rca_linked";
import { FindRootCauseDialog } from "./_find_root_cause";
import { isEnded } from "./_rca_rules";
import { StepPages } from "./_steps";
import { SameCause } from "./_same_cause";

const box = (tone: "ok" | "now" | "later") => `rounded-lg border px-3 py-2.5 text-[12.5px] ${tone === "ok" ? "border-emerald-200 bg-emerald-50 text-emerald-800"
  : tone === "now" ? "border-amber-200 bg-amber-50 text-amber-900" : "border-dashed border-slate-300 bg-[#F9FAFC] text-slate-600"}`;

export function RootCauseTab({ t, major, name, canManage, onChanged, onNote, goStep }: {
  t: any; major?: any; name: string; canManage: boolean; onChanged: () => void; onNote: (m: string) => void;
  goStep: (step: string) => void;
}) {
  const { data } = useHd<RcaAnswer>(rcaBase(name));
  const { data: rc } = useHd<{ problems: { name: string; subject?: string | null }[] }>(`/helpdesk/tickets/${encodeURIComponent(name)}/root-cause`);
  const [tracking, setTracking] = useState(false);
  const a = data?.analysis;
  const ran = !!a && a.status === "done";
  const approved = !!a?.approved_by;
  const problem = (t.process || "incident") === "problem";
  const linked = rc?.problems || [];
  const ended = isEnded(t);

  const approve = (
    <div className={box(approved ? "ok" : ran ? "now" : "later")}>
      {approved ? <>Approved by <b>{a!.approved_by}</b>. {problem ? "The record (step 3) was filled from it; those fields are tagged \"From approved RCA\"." : "It now feeds this incident's report in Reports → Incident reports."}</>
        : ran ? (
          <span className="flex flex-wrap items-center gap-2">
            <span>A root-cause analysis is ready (draft). {problem ? "Approve it to fill this record automatically." : "Approve it to confirm the cause."}</span>
            <Btn variant="primary" onClick={() => goStep("analyse")}>Review RCA</Btn>
          </span>
        ) : <>Once step 1 has run, review the analysis and click <b>Approve RCA</b> on its summary.{problem ? " Approving fills the problem record; a field you typed by hand is only replaced if you say so." : ""}</>}
    </div>
  );

  const steps = [
    { key: "analyse", label: "Analyse", done: ran,
      sub: "The AI's draft analysis: it reads the ticket, linked incidents, alerts and recent changes, and shows the evidence for each finding.",
      body: <RcaPanel t={t} major={major} name={name} onChanged={onChanged} /> },
    { key: "approve", label: "Approve", done: approved,
      // r16 (owner: "who approves?"): approve_rca needs tickets:edit only; say so truthfully
      sub: problem ? "Any agent with edit rights can approve; the approver is recorded. Approving fills the problem record."
        : "Any agent with edit rights can approve; the approver is recorded. The approved cause feeds the incident report.",
      body: approve },
    problem ? {
      key: "record", label: "Problem record", done: !!t.root_cause,
      sub: "The official record (root cause, workaround, permanent fix, known error) that incidents, the knowledge base and reports use. Always editable by hand.",
      body: <ProblemRecord t={t} onChanged={onChanged} />,
    } : {
      key: "track", label: "Track as a problem", done: linked.length > 0,
      sub: "Optional, for a recurring issue: raise or link a problem, pre-filled from the approved RCA (root cause).",
      body: linked.length ? (
        <div className="space-y-2">
          <p className="m-0 text-[12.5px] text-slate-600">Tracked as problem {linked.map((p) => (
            <Link key={p.name} href={`/helpdesk/tickets/${encodeURIComponent(p.name)}`} className="font-semibold text-[#005B96] hover:underline">#{p.name} <ExternalLink size={11} className="inline" /></Link>))}. Its own analysis:</p>
          <LinkedRootCause name={name} canManage={canManage} onChanged={(m) => { onNote(m); onChanged(); }} />
        </div>
      ) : (
        <div className={box(approved ? "now" : "later")}>
          <span className="flex flex-wrap items-center gap-2">
            <span>{approved ? "If this keeps happening, track it as a problem: the problem starts with this approved root cause."
              : "After step 2 you can track it as a problem; the problem then starts with the approved root cause. You can also do it now, and the problem runs its own analysis."}</span>
            {canManage && !ended && <Btn variant={approved ? "primary" : "ghost"} icon={<Search size={14} />} onClick={() => setTracking(true)}>Track as a problem</Btn>}
          </span>
          {ended && <p className="m-0 mt-1 text-[12px]">This incident is closed or cancelled: view only.</p>}
        </div>
      ),
    },
  ];
  const initial = !ran ? "analyse" : !approved ? "approve" : steps[2].key;
  return (
    <>
      {approved && !ended && <SameCause name={name} onDone={(m) => { onNote(m); onChanged(); }} />}
      <StepPages aria="Root cause steps" steps={steps} initial={initial} />
      {tracking && <FindRootCauseDialog name={name} onClose={() => setTracking(false)}
        onDone={(m) => { setTracking(false); onNote(m); onChanged(); }} />}
    </>
  );
}
