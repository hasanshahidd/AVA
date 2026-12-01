"use client";

/** AI root cause analysis on a Problem or a major incident (port of Avacom incident-analysis ui/incident-analysis.tsx
 *  and run-history.tsx). rd-rca-kb D: a one-line "What Run RCA did" strip with the next action (Approve RCA /
 *  Analyse again), then URL-synced sub-tabs (?rca=summary|fix|evidence|investigation|map|history) holding all of
 *  it: the cause and approval, the fix steps / plan / sending, the evidence, the investigation, the fault map, and the
 *  hints, similar tickets, earlier runs and send log. Approving fills the Problem record (rca_fill.py). The incident
 *  report lives in Reports → Incident reports. Running takes helpdesk:tickets:edit; reading helpdesk:tickets:view. */
import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { FileText, Sparkles } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { Btn, FormError, Modal, Textarea, hdCall } from "../../_admin";
import { timeAgo, useHd } from "../../_ui";
import type { AnalysisHistory, AnalysisRun, IncidentAnalysis, RcaAnswer } from "./_rca_types";
import { Block, CARD, Callout, CONFIDENCE_TONE, Pill, ROW, Rows, TONE, plural, rcaBase, useRcaZone, whenAt, localTimes } from "./_rca_parts";
import { humanize } from "@/lib/hdFormat";
import { FindingsPart, FixStepsPart, InvestigationPart, RelatedPart, ReportMetaLine, SummaryPart, nothingReturned } from "./_rca_report";
import { CorrelationSection } from "./_rca_chains";
import { EvidenceSection } from "./_rca_evidence";
import { LeadsInput } from "./_rca_leads";
import { FixSection } from "./_rca_fix";
import { ResolutionField, SimilarIncidents } from "./_rca_similar";
import { FaultMapBrief } from "./_rca_faultmap";
import { DeliverySection } from "./_rca_delivery";
import { RichEditor } from "@/components/editor/RichEditor";
import { RichView } from "@/components/editor/RichView";
import { useQueryParam } from "@/lib/useQueryParam";
import { splitFixSteps, workaroundFromNotes } from "../../_flows"; // r16: workaround vs permanent fix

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
function RunHistory({ name, latest, onNewRun, always = false }: { name: string; latest: IncidentAnalysis; onNewRun: () => void; always?: boolean }) {
  const { data, reload } = useHd<AnalysisHistory>(`${rcaBase(name)}/runs`);
  useEffect(() => { reload(); }, [latest.id, latest.status, reload]);
  const newest = data?.runs?.[0]?.id;
  useEffect(() => { if (newest && newest !== latest.id) onNewRun(); }, [newest, latest.id, onNewRun]);
  if (!data || (!always && data.runs.length < 2 && !data.pending)) return null;
  return (
    <Block title={always ? "Previous analyses" : "Runs"}>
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

type Record_ = { root_cause?: string | null; workaround?: string | null; problem_resolution?: string | null };
type FillKey = keyof Record_;
const FILL: { key: FillKey; label: string; hint: string }[] = [
  { key: "root_cause", label: "Root cause", hint: "As the AI wrote it; edit it if needed." },
  { key: "workaround", label: "Workaround", hint: "Optional: the temporary mitigation while the fix is pending." },
  { key: "problem_resolution", label: "Permanent fix", hint: "From the AI's fix steps; edit or clear it." },
];
const esc = (v: string) => v.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c] as string));
const plain = (html?: string | null) => (html || "").replace(/<[^>]*>/g, " ").replace(/&nbsp;/g, " ").trim();

/** Approving names the root cause; on a Problem it also fills the Problem record (root cause, workaround, permanent
 *  fix). A record field that already holds other text is only replaced when the analyst ticks "Replace" for it. */
function ApproveDialog({ name, a, record, onClose, onApproved }: {
  name: string; a: IncidentAnalysis; record: Record_ | null; onClose: () => void; onApproved: (msg: string) => void;
}) {
  // r16 (prod #109): temporary measures among the fix steps fill Workaround, the rest Permanent fix
  const { workaround, fix } = splitFixSteps(a.report?.fix_steps ?? []);
  const list = (xs: typeof fix) => xs.length ? `<ol>${xs.map((s) => `<li>${esc(s.action)}${s.host ? ` (on ${esc(s.host)})` : ""}</li>`).join("")}</ol>` : "";
  const [text, setText] = useState<Record<FillKey, string>>({
    root_cause: esc(a.report?.probable_cause?.statement || ""),
    workaround: list(workaround),
    problem_resolution: list(fix),
  });
  // r17 (prod #112): no workaround step, so offer the one an agent wrote in the ticket's description or notes
  const { data: tk } = useHd<any>(`/helpdesk/tickets/${encodeURIComponent(name)}`);
  const offered = useRef(false); // once: a field the analyst clears stays clear
  const offerNotes = !!record && !plain(record.workaround); // the record's own workaround wins: no Replace prompt
  useEffect(() => {
    if (offered.current || !offerNotes || workaround.length || !tk?.ticket) return;
    offered.current = true;
    const found = workaroundFromNotes([tk.ticket.description, ...(tk.conversation || [])
      .filter((m: any) => !/activity/i.test(m.type || "")).map((m: any) => m.content)]);
    if (found.length) setText((t) => (plain(t.workaround) ? t : { ...t, workaround: `<p>${found.map(esc).join(" ")}</p>` }));
  }, [tk, offerNotes, workaround.length]);
  const [replace, setReplace] = useState<FillKey[]>([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const fields = record ? FILL : FILL.slice(0, 1);
  const approve = async () => {
    setBusy(true); setErr(null);
    const body: Record<string, unknown> = { root_cause: text.root_cause.trim(), replace };
    if (record) for (const k of ["workaround", "problem_resolution"] as const) if (plain(text[k])) body[k] = text[k];
    const r = await hdCall("post", `${rcaBase(name)}/${encodeURIComponent(a.id)}/approve`, body);
    setBusy(false);
    if (!r.ok) { setErr(r.error || "Could not approve the RCA."); return; }
    const kept: string[] = r.data?.kept ?? [];
    const filled: string[] = r.data?.filled ?? [];
    const label = (k: string) => FILL.find((f) => f.key === k)?.label.toLowerCase() ?? k;
    onApproved(record
      ? `RCA approved.${filled.length ? ` The Problem record's ${filled.map(label).join(", ")} ${filled.length === 1 ? "is" : "are"} filled from it.` : ""}${kept.length ? ` Kept the record's own ${kept.map(label).join(", ")}.` : ""}`
      : "RCA approved.");
  };
  return (
    <Modal open wide={!!record} onClose={() => !busy && onClose()} title="Approve the root cause analysis"
      subtitle={record ? "Check each field, edit it if needed, then approve: it fills the Problem record." : "Check the root cause, edit it if needed, then approve."}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn>
        <Btn variant="primary" busy={busy} disabled={!plain(text.root_cause)} onClick={approve}>Approve RCA</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-4">
        {fields.map((f) => {
          const current = record?.[f.key];
          const clash = !!plain(current) && current !== text[f.key] && !!plain(text[f.key]);
          return (
            <div key={f.key}>
              <span className="mb-1 block text-[11.5px] font-semibold text-[#475569]">{f.label}</span>
              <RichEditor value={text[f.key]} onChange={(v) => setText((t) => ({ ...t, [f.key]: v }))} maxChars={10000} minHeight={f.key === "root_cause" ? 110 : 80} ariaLabel={f.label} />
              <p className="mt-1 text-[11.5px] text-slate-400">{f.hint}</p>
              {clash && (
                <div className="mt-1.5 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[12px] text-amber-900">
                  <p className="m-0 font-semibold">The Problem record already has a {f.label.toLowerCase()}:</p>
                  <div className="my-1 max-h-24 overflow-y-auto text-amber-800"><RichView value={current} /></div>
                  <label className="flex items-center gap-2">
                    <input type="checkbox" className="h-4 w-4 accent-[#005B96]" checked={replace.includes(f.key)}
                      onChange={(e) => setReplace((r) => (e.target.checked ? [...r, f.key] : r.filter((k) => k !== f.key)))} />
                    Replace it with the text above (unticked: the record keeps its own)
                  </label>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </Modal>
  );
}

function ApprovalState({ a }: { a: IncidentAnalysis }) {
  if (a.status !== "done" || !a.report) return null;
  return a.approved_by
    ? <p className="m-0 flex flex-wrap items-center gap-2 text-[12.5px] text-slate-500"><Pill cls={TONE.green}>Approved</Pill> by {a.approved_by} on {whenAt(a.approved_at)}</p>
    : <p className="m-0 flex flex-wrap items-center gap-2 text-[12.5px] text-slate-500"><Pill cls={TONE.amber}>Draft</Pill> waiting for an analyst to approve it</p>;
}

/** What Run RCA did, in one line (owner item D1), with the next action. */
function RunStrip({ a, action }: { a: IncidentAnalysis; action: React.ReactNode }) {
  const ev = a.evidence;
  const report = a.report;
  const calls = report?.looked_at ?? ev?.drilldown?.calls ?? [];
  const none = nothingReturned(calls, ev);
  let parts: string[];
  if (a.status === "running") parts = [ev ? "Writing the root cause analysis from the evidence collected…" : "Collecting the evidence from CAIVA's sources…"];
  else if (a.status === "failed") parts = [`The analysis failed${a.error ? `: ${a.error}` : ""}`];
  else {
    parts = [];
    if (ev) parts.push(`Read ${plural(ev.stats.records, "record")} from ${plural(ev.sources.length, "source")}`);
    if (calls.length) parts.push(`asked ${plural(calls.length, "follow-up question")}${none ? ", none returned data" : ""}`);
    parts.push(report ? `found 1 probable cause (${report.probable_cause.confidence} confidence)` : "wrote no root cause analysis");
    if (report) parts.push(a.approved_by ? `Approved by ${a.approved_by}` : "Draft, waiting for analyst approval");
  }
  const tone = a.status === "failed" ? "border-rose-200 bg-rose-50 text-rose-800"
    : a.status === "running" ? "border-sky-200 bg-sky-50 text-sky-900" : "border-[#005B96]/15 bg-[#005B96]/[0.04] text-slate-700";
  return (
    <div role="status" className={`flex flex-wrap items-center justify-between gap-3 rounded-xl border px-4 py-2.5 ${tone}`}>
      <p className="m-0 min-w-0 flex-1 text-[13px]">
        <span className="mr-1.5 font-semibold">What Run RCA did:</span>
        {parts.join(" · ")}
        {a.status !== "running" && a.finished_at && <span className="ml-1.5 text-[12px] text-slate-400">({timeAgo(a.finished_at)})</span>}
      </p>
      {action}
    </div>
  );
}

const RCA_TABS = ["summary", "fix", "evidence", "investigation", "map", "history"] as const;
type RcaTab = (typeof RCA_TABS)[number];
const RCA_TAB_LABEL: Record<RcaTab, string> = {
  summary: "Summary", fix: "Fix", evidence: "Evidence", investigation: "Investigation", map: "Fault map", history: "History & hints",
};

function Analysis({ name, t, canEdit, canDecide, onChanged }: { name: string; t: any; canEdit: boolean; canDecide: boolean; onChanged?: () => void }) {
  const base = rcaBase(name);
  const { data, error, reload } = useHd<RcaAnswer>(base);
  const [starting, setStarting] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [approving, setApproving] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [sub, setSub] = useQueryParam<RcaTab>("rca", "summary", RCA_TABS); // rd-rca-kb D2: in the URL, so Back is exact
  const analysis = data?.analysis ?? null;
  const running = analysis?.status === "running";
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(reload, POLL_MS);
    return () => clearInterval(timer);
  }, [running, reload]);
  // r17: a run that just finished tells the page, so the stepper's "Next:" moves on without a reload
  const wasRunning = useRef(false);
  useEffect(() => {
    if (wasRunning.current && !running) onChanged?.();
    wasRunning.current = running;
  }, [running, onChanged]);

  const start = async () => {
    setStarting(true); setErr(null); setNote(null);
    const r = await hdCall("post", base);
    setStarting(false);
    if (!r.ok) setErr(r.error || "Could not start the analysis.");
    reload();
    if (r.ok) onChanged?.(); // r17: the stepper's Next moves to "Review" as the run starts, not after a reload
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
  const analyse = canEdit ? (
    <Btn variant={analysis?.status === "done" && analysis.report && !analysis.approved_by ? "ghost" : "primary"} icon={<Sparkles size={14} />}
      busy={starting || running} disabled={aiOff} title={aiOff ? AI_OFF : undefined} onClick={start}>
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
          {analyse}
        </div>
        <SimilarIncidents name={name} />
        <ResolutionField name={name} canEdit={canEdit} />
      </div>
    );
  }

  const report = analysis.report;
  const canApprove = canEdit && analysis.status === "done" && !!report && !analysis.approved_by;
  const isProblem = (t?.process || "incident") === "problem";
  const record: Record_ | null = isProblem ? { root_cause: t.root_cause, workaround: t.workaround, problem_resolution: t.problem_resolution } : null;
  const next = canApprove
    ? <div className="flex flex-wrap gap-2"><Btn variant="primary" onClick={() => setApproving(true)}>Approve RCA</Btn>{analyse}</div>
    : analyse;
  const props = report ? { report, meta: analysis.report_meta, evidence: analysis.evidence } : null;
  const newer = running ? [] : data.newer_evidence ?? [];
  const counts: Partial<Record<RcaTab, number>> = {
    fix: report?.fix_steps.length, evidence: analysis.evidence?.stats.records, investigation: report?.hypotheses?.length,
  };
  const tabCls = (on: boolean) => `-mb-px inline-flex items-center gap-1 border-b-2 px-3 py-2 text-[12.5px] font-semibold ${on ? "border-[#005B96] text-[#005B96]" : "border-transparent text-slate-500 hover:text-slate-700"}`;

  return (
    <div className="flex flex-col gap-4">
      <RunStrip a={analysis} action={next} />
      {note && <p className="m-0 text-[12.5px] text-emerald-700" role="status">{note}</p>}
      {warnings}
      <div role="tablist" aria-label="Root cause analysis" className="flex flex-wrap gap-0.5 border-b border-slate-200">
        {RCA_TABS.map((k) => (
          <button key={k} role="tab" aria-selected={sub === k} className={tabCls(sub === k)} onClick={() => setSub(k)}>
            {RCA_TAB_LABEL[k]}
            {counts[k] ? <span className="rounded-full bg-slate-100 px-1.5 text-[11px] font-medium text-slate-500">{counts[k]}</span> : null}
          </button>
        ))}
      </div>

      {sub === "summary" && (
        <>
          <Headline a={analysis} action={null} />
          <div className="flex flex-wrap items-center justify-between gap-2">
            <ApprovalState a={analysis} />
            {/* owner item C: the incident report is written in Reports; offered once the RCA is approved */}
            {analysis.approved_by && canEdit && (
              <Link href={`/reports?tab=incident&ticket=${encodeURIComponent(name)}`} className="inline-flex items-center gap-1 text-[12.5px] font-semibold text-[#005B96] hover:underline">
                <FileText size={13} /> Create incident report
              </Link>
            )}
          </div>
          {newer.length > 0 && (
            <Callout title="Newer evidence since this analysis">
              <p>{newer.join("; ")}. This RCA was written before it arrived.</p>
              <p className="mt-1 text-[12px]">
                {data.switches?.rca_reanalyse_auto
                  ? "Automatic re-analysis is on: a linked incident, or a reply or note on a Problem, queues one; a due re-analysis shows under History & hints."
                  : "Automatic re-analysis is off (Help Desk Settings → AI root cause analysis): re-analyse by hand."}
              </p>
              {canEdit && <div className="mt-2"><Btn variant="primary" icon={<Sparkles size={14} />} busy={starting} disabled={aiOff} onClick={start}>Re-analyse</Btn></div>}
            </Callout>
          )}
          {analysis.status === "failed" && <Callout tone="red" title={analysis.error ?? "The analysis failed"} />}
          {props ? <SummaryPart {...props} /> : !running && <Callout title="No root cause analysis">{analysis.report_error || "Only the evidence was collected: see Evidence."}</Callout>}
          {running && <p className="text-[13px] text-slate-400">The summary shows here when the analysis finishes.</p>}
          {props && <ReportMetaLine meta={analysis.report_meta} />}
        </>
      )}

      {sub === "fix" && (
        <>
          {props && <FixStepsPart {...props} />}
          {!running && <FixSection name={name} hasSteps={(report?.fix_steps.length ?? 0) > 0} canEdit={canEdit} canDecide={canDecide} />}
          {!running && report && <DeliverySection name={name} canEdit={canEdit} part="send" />}
          {(running || !report?.fix_steps.length) && <p className="text-[13px] text-slate-400">{running ? "Fix steps show here when the analysis finishes." : "The analysis suggested no fix steps."}</p>}
        </>
      )}

      {sub === "evidence" && (
        <>
          {props && <FindingsPart {...props} />}
          {analysis.evidence ? <EvidenceSection evidence={analysis.evidence} /> : <p className="text-[13px] text-slate-400">{running ? "Collecting the evidence…" : "No evidence was collected."}</p>}
        </>
      )}

      {sub === "investigation" && (
        props ? <InvestigationPart {...props} />
          : analysis.evidence?.correlation?.chains.length ? (
            // without a report, code's cause chains still show, with no verdicts
            <CorrelationSection correlation={analysis.evidence.correlation} evidence={analysis.evidence} reviews={null} writing={running} />
          ) : <p className="text-[13px] text-slate-400">{running ? "The investigation shows here when the analysis finishes." : "The analysis recorded no investigation."}</p>
      )}

      {sub === "map" && (running ? <p className="text-[13px] text-slate-400">The fault map shows when the analysis finishes.</p>
        : <FaultMapBrief name={name} empty={<p className="text-[13px] text-slate-400">No fault map: the RCA named no component the CMDB knows. Link the affected CI to the ticket and analyse again.</p>} />)}

      {sub === "history" && (
        <>
          <LeadsInput name={name} analysis={analysis} mayWrite={canEdit} onReanalyze={start} reanalyzing={starting || running} />
          {!running && <SimilarIncidents name={name} />}
          {report && <RelatedPart report={report} />}
          <ResolutionField name={name} canEdit={canEdit} />
          <RunHistory name={name} latest={analysis} onNewRun={reload} always />
          {!running && <DeliverySection name={name} canEdit={canEdit} part="log" />}
        </>
      )}

      {approving && (
        <ApproveDialog name={name} a={analysis} record={record} onClose={() => setApproving(false)}
          onApproved={(msg) => { setApproving(false); setNote(msg); reload(); onChanged?.(); }} />
      )}
    </div>
  );
}

function Panel({ name, t, onChanged }: { name: string; t: any; onChanged?: () => void }) {
  const { hasPermission } = usePermissions();
  const canEdit = hasPermission("helpdesk:tickets:edit");
  const canDecide = canEdit && hasPermission("helpdesk:processes:manage");
  return (
    <div className={`${CARD} p-4`}>
      <div className="mb-3 flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wide text-slate-400"><Sparkles size={13} /> AI root cause analysis</div>
      <Analysis name={name} t={t} canEdit={canEdit} canDecide={canDecide} onChanged={onChanged} />
    </div>
  );
}

/** The RCA on a Problem or a declared major incident (other tickets have no RCA tab). */
export function RcaPanel({ t, major, name, onChanged }: { t: any; major?: any; name: string; onChanged?: () => void }) {
  useRcaZone(); // r10: every time in the panel shows the workspace zone with UTC alongside
  // owner 30 Nov: problems and every incident (major or not) run the full RCA themselves
  return ["problem", "incident"].includes(t?.process || "incident") || major?.is_major ? <Panel name={name} t={t} onChanged={onChanged} /> : null;
}
