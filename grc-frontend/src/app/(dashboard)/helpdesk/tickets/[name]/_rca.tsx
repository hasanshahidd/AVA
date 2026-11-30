"use client";

/** AI root cause analysis on a Problem or a major incident (port of Avacom incident-analysis ui/incident-analysis.tsx
 *  and run-history.tsx). Shows the latest analysis (polled while it runs), the RCA report, the on-call's
 *  questions and hints, the run history, the fix plan, similar past tickets, the evidence, and in a second tab the
 *  incident report. Running an analysis takes helpdesk:tickets:edit; reading only helpdesk:tickets:view. */
import { useEffect, useRef, useState } from "react";
import { Sparkles } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { Btn, FormError, Modal, Textarea, hdCall } from "../../_admin";
import { timeAgo, useHd } from "../../_ui";
import type { AnalysisHistory, AnalysisRun, IncidentAnalysis, RcaAnswer } from "./_rca_types";
import { Block, CARD, Callout, CONFIDENCE_TONE, Pill, ROW, Rows, TONE, rcaBase, useRcaZone, whenAt, localTimes } from "./_rca_parts";
import { humanize } from "@/lib/hdFormat";
import { ReportSection } from "./_rca_report";
import { CorrelationSection } from "./_rca_chains";
import { EvidenceSection } from "./_rca_evidence";
import { LeadsInput } from "./_rca_leads";
import { FixSection } from "./_rca_fix";
import { ResolutionField, SimilarIncidents } from "./_rca_similar";
import { FaultMapBrief } from "./_rca_faultmap";
import { IncidentReport } from "./_rca_incident_report";
import { DeliverySection } from "./_rca_delivery";
import { RichEditor } from "@/components/editor/RichEditor";
import { HowThisWorks } from "../../_how";
import { useQueryParam } from "@/lib/useQueryParam";

const POLL_MS = 4000;
const AI_OFF = "AI is not configured on the server";

/** The two lines of the headline: what the analysis found (or is doing), then a grey line that qualifies it. */
function headline(a: IncidentAnalysis): [string, string] {
  const r = a.report;
  if (a.status === "running") return a.evidence ? ["Writing the root cause analysis", "from the evidence collected"] : ["Collecting the evidence", "from CAIVA's evidence sources"];
  if (a.status === "failed") return ["The analysis failed", timeAgo(a.finished_at)];
  if (!r) return ["No root cause analysis", a.report_error ? "only the evidence was collected" : ""];
  return [r.title, [r.category && r.category !== "unknown" ? humanize(r.category) : null, r.component].filter(Boolean).join(" · ")];
}

function Headline({ a, action }: { a: IncidentAnalysis; action: React.ReactNode }) {
  const [first, second] = headline(a);
  const running = a.status === "running";
  return (
    <div className="flex flex-wrap items-end justify-between gap-3">
      <div className="min-w-0 max-w-3xl">
        <h2 className="text-[17px] font-semibold leading-snug text-slate-800">{first}{second && <span className="block text-[14px] font-normal text-slate-400"> {second}</span>}</h2>
        {running && a.trigger === "incident_changed" && a.reason && <p className="mt-1 text-[12.5px] text-slate-500">Analysing again: {localTimes(a.reason.text)}.</p>}
        {!running && (
          <p className="mt-1 text-[12.5px] text-slate-500">
            {a.status !== "failed" && (
              <>
                Analysed {timeAgo(a.finished_at)}
                {a.trigger === "incident_created" ? " when the major incident was declared" : ""}
                {a.trigger === "incident_changed" ? (a.reason ? ` again as the ticket changed: ${localTimes(a.reason.text)}` : " again as the ticket changed") : ""}
                {a.requested_by ? ` by ${a.requested_by}` : ""}.
                {a.same_as && <span className="ml-1.5">Same cause and confidence as the RCA before.</span>}
              </>
            )}
          </p>
        )}
      </div>
      {action}
    </div>
  );
}

function whyItRan(run: AnalysisRun): string {
  if (run.trigger === "incident_created") return "When the major incident was declared";
  if (run.trigger === "incident_changed") return run.reason ? `Re-analysed: ${localTimes(run.reason)}` : "Re-analysed as the ticket changed";
  return run.requested_by ? `Run by ${run.requested_by}` : "Run by hand";
}

/** The ticket's analysis runs, newest first; shown once there is more than one run or one is due. */
function RunHistory({ name, latest, onNewRun }: { name: string; latest: IncidentAnalysis; onNewRun: () => void }) {
  const { data, reload } = useHd<AnalysisHistory>(`${rcaBase(name)}/runs`);
  useEffect(() => { reload(); }, [latest.id, latest.status, reload]);
  const newest = data?.runs?.[0]?.id;
  useEffect(() => { if (newest && newest !== latest.id) onNewRun(); }, [newest, latest.id, onNewRun]);
  if (!data || (data.runs.length < 2 && !data.pending)) return null;
  return (
    <Block title="Runs">
      {data.pending && (
        <p className={`${CARD} px-4 py-3 text-[13px]`} role="status">
          <span className="font-medium text-slate-700">Re-analysis due at {whenAt(data.pending.due_at)}</span><span className="text-slate-500">: {localTimes(data.pending.reason)}.</span>
        </p>
      )}
      <Rows>
        {data.runs.map((run) => (
          <li key={run.id} className={`${ROW} flex flex-col gap-1 text-[13px]`}>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[12px] tabular-nums text-slate-400">{whenAt(run.created_at)}</span>
              <span className="font-medium text-slate-700">{whyItRan(run)}</span>
              {run.id === latest.id && <Pill cls={TONE.gray}>shown above</Pill>}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {run.status === "failed" && <Pill cls={TONE.red}>Failed</Pill>}
              {run.status === "running" && <Pill cls={TONE.blue}>Running</Pill>}
              {run.confidence && <Pill cls={CONFIDENCE_TONE[run.confidence]} title="The graded confidence in the probable cause">{run.confidence} confidence</Pill>}
              <span className="text-slate-600">{run.cause ?? run.title ?? (run.status === "done" ? "No root cause analysis" : "")}</span>
            </div>
            {run.same_as && <p className="text-[12px] text-slate-400">Same cause and confidence as the RCA before</p>}
          </li>
        ))}
      </Rows>
    </Block>
  );
}

/** An RCA is a draft until an agent approves it; approving names the root cause (on a Problem it becomes the
 *  ticket's Root cause field, so the page reloads too). */
function Approval({ name, a, canEdit, onApproved }: { name: string; a: IncidentAnalysis; canEdit: boolean; onApproved: () => void }) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  if (a.status !== "done" || !a.report) return null;
  if (a.approved_by) {
    return (
      <p className="flex flex-wrap items-center gap-2 text-[12.5px] text-slate-500">
        <Pill cls={TONE.green}>Approved</Pill> Approved by {a.approved_by} on {whenAt(a.approved_at)}
      </p>
    );
  }
  const approve = async () => {
    setBusy(true); setErr(null);
    const r = await hdCall("post", `${rcaBase(name)}/${encodeURIComponent(a.id)}/approve`, { root_cause: text.trim() });
    setBusy(false);
    if (!r.ok) { setErr(r.error || "Could not approve the RCA."); return; }
    setOpen(false);
    onApproved();
  };
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Pill cls={TONE.amber}>Draft — awaiting analyst approval</Pill>
      {canEdit && (
        <Btn variant="primary" onClick={() => { setText(a.report?.probable_cause?.statement || ""); setErr(null); setOpen(true); }}>Approve RCA</Btn>
      )}
      {open && (
        <Modal open onClose={() => setOpen(false)} title="Approve the root cause analysis" subtitle="Check the root cause, edit it if needed, then approve."
          footer={<><Btn onClick={() => setOpen(false)} disabled={busy}>Cancel</Btn>
            <Btn variant="primary" busy={busy} disabled={!text.trim()} onClick={approve}>Approve RCA</Btn></>}>
          <FormError msg={err} />
          <label className="block">
            <span className="mb-1 block text-[11.5px] font-semibold text-[#475569]">Root cause</span>
            <RichEditor value={text} onChange={setText} maxChars={10000} minHeight={130} ariaLabel="Root cause" />
          </label>
          <p className="mt-2 text-[12px] text-slate-500">On a Problem this becomes its Root cause.</p>
        </Modal>
      )}
    </div>
  );
}

function Analysis({ name, canEdit, canDecide, onChanged }: { name: string; canEdit: boolean; canDecide: boolean; onChanged?: () => void }) {
  const base = rcaBase(name);
  const { data, error, reload } = useHd<RcaAnswer>(base);
  const [starting, setStarting] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const analysis = data?.analysis ?? null;
  const running = analysis?.status === "running";
  useEffect(() => {
    if (!running) return;
    const t = setInterval(reload, POLL_MS);
    return () => clearInterval(t);
  }, [running, reload]);

  const start = async () => {
    setStarting(true); setErr(null);
    const r = await hdCall("post", base);
    setStarting(false);
    if (!r.ok) setErr(r.error || "Could not start the analysis.");
    reload();
  };
  // rd-ticket: "Run RCA" in the header, the AI menu or the Problem panel lands here with ?run=1: start once, then
  // drop the flag in place so a reload or Back never starts another run.
  const [runFlag, setRunFlag] = useQueryParam<string>("run", "");
  const fired = useRef(false);
  useEffect(() => {
    if (runFlag !== "1") { fired.current = false; return; } // re-armed for the next ask
    if (!data || fired.current) return;
    fired.current = true;
    setRunFlag(null, { replace: true });
    if (canEdit && data.ai_configured !== false && data.analysis?.status !== "running") start();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runFlag, data]);

  if (error) return <Callout tone="red" title="Could not load the analysis">{error}</Callout>;
  if (!data) return <p className="text-[13px] text-slate-400">Loading the analysis…</p>;

  const aiOff = data.ai_configured === false;
  const button = canEdit ? (
    <Btn variant="primary" icon={<Sparkles size={14} />} busy={starting || running} disabled={aiOff} title={aiOff ? AI_OFF : undefined} onClick={start}>
      {analysis ? "Analyse again" : "Run root-cause analysis"}
    </Btn>
  ) : null;
  const warnings = (
    <>
      {aiOff && <Callout title={AI_OFF}>An administrator sets up the AI provider on the server before an analysis can run.</Callout>}
      <FormError msg={err} />
    </>
  );

  if (!analysis) {
    return (
      <div className="flex flex-col gap-3">
        {warnings}
        <div className="flex flex-col items-center gap-3 rounded-xl border border-dashed border-[#E2E5EC] bg-[#F9FAFC] px-4 py-8 text-center">
          <Sparkles size={26} className="text-[#005B96]/40" />
          <p className="m-0 text-[14px] font-semibold text-slate-700">{canEdit ? "Run root-cause analysis" : "No root-cause analysis yet"}</p>
          <p className="m-0 max-w-lg text-[12.5px] text-slate-500">
            {canEdit
              ? "The AI collects what CAIVA's evidence sources recorded about this ticket's assets, services and users, and writes a draft root cause for you to check."
              : "The root cause analysis shows here once an agent has run it."}
          </p>
          <ol aria-label="How an RCA goes" className="m-0 flex list-none flex-wrap items-center justify-center gap-1.5 p-0 text-[11.5px] font-semibold text-slate-500">
            {["Run", "Review the draft", "Approve", "Incident report"].map((step, i) => (
              <li key={step} className="flex items-center gap-1.5">
                {i > 0 && <span aria-hidden className="text-slate-300">→</span>}
                <span className="rounded-full bg-white px-2 py-0.5 shadow-[0_0_0_1px_#E2E5EC]">{i + 1}. {step}</span>
              </li>
            ))}
          </ol>
          {button}
        </div>
        <SimilarIncidents name={name} />
        <ResolutionField name={name} canEdit={canEdit} />
      </div>
    );
  }

  const newer = running ? [] : data.newer_evidence ?? [];
  return (
    <div className="flex flex-col gap-4">
      <Headline a={analysis} action={button} />
      <Approval name={name} a={analysis} canEdit={canEdit} onApproved={() => { reload(); onChanged?.(); }} />
      {newer.length > 0 && (
        <Callout title="Newer evidence since this analysis">
          <p>{newer.join("; ")}. This RCA was written before it arrived.</p>
          <p className="mt-1 text-[12px]">
            {data.switches?.rca_reanalyse_auto
              ? "Automatic re-analysis is on: a linked incident, or a reply or note on a Problem, queues one; a due re-analysis shows under Runs below."
              : "Automatic re-analysis is off (Help Desk Settings → AI root cause analysis): re-analyse by hand."}
          </p>
          {canEdit && <div className="mt-2"><Btn variant="primary" icon={<Sparkles size={14} />} busy={starting} disabled={aiOff} onClick={start}>Re-analyse</Btn></div>}
        </Callout>
      )}
      {warnings}
      {analysis.status === "failed" && <Callout tone="red" title={analysis.error ?? "The analysis failed"} />}
      {analysis.report && <ReportSection report={analysis.report} meta={analysis.report_meta} evidence={analysis.evidence} />}
      {!running && analysis.report && <FaultMapBrief name={name} />}
      <LeadsInput name={name} analysis={analysis} mayWrite={canEdit} onReanalyze={start} reanalyzing={starting || running} />
      <RunHistory name={name} latest={analysis} onNewRun={reload} />
      {!running && analysis.report && <DeliverySection name={name} canEdit={canEdit} />}
      {!running && <FixSection name={name} hasSteps={(analysis.report?.fix_steps.length ?? 0) > 0} canEdit={canEdit} canDecide={canDecide} />}
      {!running && <SimilarIncidents name={name} />}
      <ResolutionField name={name} canEdit={canEdit} />
      {!running && analysis.report_error && <Callout title="No root cause analysis">{analysis.report_error}</Callout>}
      {/* without a report, code's cause chains still show, with no verdicts */}
      {!analysis.report && analysis.evidence?.correlation?.chains.length ? (
        <CorrelationSection correlation={analysis.evidence.correlation} evidence={analysis.evidence} reviews={null} writing={running} />
      ) : null}
      {analysis.evidence && <EvidenceSection evidence={analysis.evidence} />}
    </div>
  );
}

function Panel({ name, onChanged }: { name: string; onChanged?: () => void }) {
  const { hasPermission } = usePermissions();
  const canEdit = hasPermission("helpdesk:tickets:edit");
  const canDecide = canEdit && hasPermission("helpdesk:processes:manage");
  const [tab, setTab] = useQueryParam<"rca" | "report">("view", "rca", ["rca", "report"]); // rd-ticket: in the URL, so Back is exact
  const tabCls = (on: boolean) => `rounded-md px-2.5 py-1 text-[12.5px] font-semibold ${on ? "bg-[#005B96]/10 text-[#005B96]" : "text-slate-500 hover:bg-slate-50"}`;
  return (
    <div className={`${CARD} p-4`}>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <span className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wide text-slate-400"><Sparkles size={13} /> AI root cause analysis</span>
        <span className="ml-auto flex gap-1" role="tablist">
          <button role="tab" aria-selected={tab === "rca"} className={tabCls(tab === "rca")} onClick={() => setTab("rca")}>Root cause</button>
          <button role="tab" aria-selected={tab === "report"} className={tabCls(tab === "report")} onClick={() => setTab("report")}>Incident report</button>
        </span>
      </div>
      {tab === "rca" ? <Analysis name={name} canEdit={canEdit} canDecide={canDecide} onChanged={onChanged} /> : <IncidentReport name={name} canEdit={canEdit} canDecide={canDecide} />}
    </div>
  );
}

/** An ordinary incident gets the incident report alone: the root cause analysis runs on Problems and major incidents. */
function ReportOnly({ name }: { name: string }) {
  const { hasPermission } = usePermissions();
  const canEdit = hasPermission("helpdesk:tickets:edit");
  return (
    <div className={`${CARD} p-4`}>
      <div className="mb-3 flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wide text-slate-400"><Sparkles size={13} /> AI incident report</div>
      <div className="mb-3">
        <HowThisWorks id="hd-incident-report">
          Generate a report of this incident for management or a regulator. Pick a template and stage, then <b>Draft with AI</b>:
          the AI writes the narrative from the ticket&apos;s facts (times, actions, notes), with secrets, card numbers and email
          addresses masked before anything is sent. Edit or accept each section, submit it, and a second person approves it.
          Export it as a printable page (Save as PDF) or a Word file. A root cause analysis runs only on Problems and major
          incidents: raise a Problem if this keeps happening.
        </HowThisWorks>
      </div>
      <IncidentReport name={name} canEdit={canEdit} canDecide={canEdit && hasPermission("helpdesk:processes:manage")} />
    </div>
  );
}

/** The RCA on a Problem or a declared major incident; the incident report alone on any other incident. */
export function RcaPanel({ t, major, name, onChanged }: { t: any; major?: any; name: string; onChanged?: () => void }) {
  useRcaZone(); // r10: every time in the panel shows the workspace zone with UTC alongside
  // is_major lives on the detail payload's `major` block, not on `ticket`
  if (t?.process === "problem" || major?.is_major) return <Panel name={name} onChanged={onChanged} />;
  return (t?.process || "incident") === "incident" ? <ReportOnly name={name} /> : null;
}
