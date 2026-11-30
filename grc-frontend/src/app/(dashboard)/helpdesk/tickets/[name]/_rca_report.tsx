"use client";

/** The RCA as the panel shows it (port of Avacom report-section.tsx, trust-sections.tsx, investigation-section.tsx),
 *  in the parts the RCA tab's sub-tabs show (rd-rca-kb D): Summary (the probable cause with its graded confidence,
 *  impact and owner, the AI summary), Fix (the suggested steps), Evidence (what it shows, the timeline),
 *  Investigation (hypotheses, leads, cause chains, how the AI investigated, blind spots) and History (related
 *  past tickets). */
import Link from "next/link";
import { ChevronRight, CircleCheck, CircleHelp, CircleX, Info, Sparkles, Wrench } from "lucide-react";
import type { BlindSpot, ConfidenceBasis, ConfidenceLevel, EvidenceBundle, Hypothesis, LookedAt, RcaReport, RcaReportMeta } from "./_rca_types";
import { BLIND_SPOT_AREAS } from "./_rca_types";
import {
  Block, CARD, Caveats, Chips, Citations, EvidenceChip, Pill, RISK_TONE, ROW, Rows, TONE, Tile,
  plural, useCitationLabels, useReportLabels, whenAt, timeAt, evidenceName, localTimes, maskedList,
} from "./_rca_parts";
import { CauseChainsSection, CorrelationSection } from "./_rca_chains";
import { LeadsSection } from "./_rca_leads";
import { humanize } from "@/lib/hdFormat";

const CONFIDENCE_DOT = { high: "bg-emerald-300", medium: "bg-amber-300", low: "bg-white/50" } as const;
// a command that chains, downloads, deletes or runs as root deserves a second look
const NEEDS_CARE = /[|;&`$<>]|\b(curl|wget|rm|dd|mkfs|chmod|chown|kill|shutdown|reboot|sudo)\b/;
const KIND_NAMES = { alerts: "alerts", metrics: "metric series", logs: "event logs" } as const;
const listed = (items: string[]) => (items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`);

/** Why the cause has the confidence it has: what code found in its citations, and what holds it below high. */
function ConfidenceBasisView({ basis, graded, labels }: { basis: ConfidenceBasis; graded: ConfidenceLevel; labels: Map<string, string> }) {
  const limits = basis.reasons.filter((r) => r.limit);
  const notes = basis.reasons.filter((r) => !r.limit);
  const group = (label: string, ids?: string[]) =>
    ids && ids.length > 0 ? <span className="ml-1 inline-flex flex-wrap items-center gap-1">{label}<Chips ids={ids} labels={labels} inverse /></span> : null;
  return (
    <div role="region" aria-label="How the confidence was graded" className="flex flex-col gap-2 border-t border-white/15 pt-3 text-[12.5px] text-white/85">
      <p>
        {basis.kinds.length > 0 ? `Rests on ${listed(basis.kinds.map((k) => KIND_NAMES[k] ?? k))}.` : "Rests on no evidence the AI was given."}
        {group("Confirmed as", basis.confirmed_by)}
        {group("Ruled out with evidence:", basis.ruled_out)}
        {group("Fetched to check it:", basis.drilldown)}
      </p>
      {limits.length > 0 && (
        <div>
          <p className="font-semibold text-white">Why not {graded === "low" ? "higher" : "high"}</p>
          <ul className="ml-4 list-disc">{limits.map((r) => <li key={r.code}>{r.text}<Chips ids={r.ids} labels={labels} inverse /></li>)}</ul>
        </div>
      )}
      {notes.map((r) => <p key={r.code} className="text-[12px] text-white/90">{r.text}<Chips ids={r.ids} labels={labels} inverse /></p>)}
    </div>
  );
}

/** The probable cause on the solid blue card: the one thing that matters most. */
function CauseCard({ cause, labels }: { cause: RcaReport["probable_cause"]; labels: Map<string, string> }) {
  const claimed = cause.claimed_confidence !== cause.confidence ? cause.claimed_confidence : undefined;
  return (
    <section aria-label="Probable cause" className="flex flex-col gap-3 rounded-xl bg-[#005B96] p-4 text-white">
      <div className="flex items-center justify-between gap-3">
        <span className="text-[11px] font-semibold uppercase tracking-wide text-white/80">Probable cause</span>
        <span className="inline-flex flex-wrap items-center justify-end gap-2">
          {claimed && (
            <span title={`The AI said ${claimed} confidence; code graded it ${cause.confidence} from the evidence it cited`}
              aria-label={`The AI said ${claimed}`} className="inline-flex cursor-help text-white/70"><Info size={14} /></span>
          )}
          <span className="inline-flex items-center gap-1.5 rounded-full border border-white/25 px-2.5 py-0.5 text-[12px] font-medium"
            title={cause.confidence_basis ? "Graded by code from the evidence the AI cited" : cause.confidence_reason}>
            <span className={`h-1.5 w-1.5 rounded-full ${CONFIDENCE_DOT[cause.confidence] ?? CONFIDENCE_DOT.low}`} aria-hidden />
            {cause.confidence} confidence
          </span>
        </span>
      </div>
      <p className="text-[17px] font-semibold leading-snug">{localTimes(cause.statement)}<Citations claim={cause} labels={labels} inverse /></p>
      <p className="text-[13px] text-white/75">{cause.confidence_reason}</p>
      {cause.confidence_basis && (
        <details className="group">
          <summary className="flex cursor-pointer list-none items-center gap-1 text-[12px] font-semibold text-white/85 hover:text-white">
            <ChevronRight size={13} className="transition-transform group-open:rotate-90" aria-hidden />
            {cause.confidence === "high" ? "How the confidence was graded" : `Why ${cause.confidence}, not ${cause.confidence === "low" ? "higher" : "high"}`}
          </summary>
          <div className="mt-2"><ConfidenceBasisView basis={cause.confidence_basis} graded={cause.confidence} labels={labels} /></div>
        </details>
      )}
    </section>
  );
}

function SuggestedFix({ report, labels }: { report: RcaReport; labels: Map<string, string> }) {
  if (!report.fix_steps.length) return null;
  return (
    <section aria-label="Suggested fix" className={`${CARD} overflow-hidden`}>
      <div className="flex items-start gap-3 border-b border-slate-100 bg-[#005B96]/5 px-4 py-3">
        <span className="mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-full bg-[#005B96] text-white"><Wrench size={14} /></span>
        <div className="min-w-0 flex-1">
          <h3 className="text-[14px] font-semibold text-slate-800">Suggested fix</h3>
          <p className="text-[12.5px] text-slate-500">Review each step before running it. CAIVA runs nothing until a fix plan is approved.</p>
        </div>
        <span className="shrink-0 pt-1 text-[12px] tabular-nums text-slate-400">{plural(report.fix_steps.length, "step")}</span>
      </div>
      <ol className="flex flex-col px-4 py-1">
        {report.fix_steps.map((step, i) => (
          <li key={i} className={`${ROW} flex gap-3`}>
            <span className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-slate-800 text-[11px] font-bold text-white">{i + 1}</span>
            <div className="min-w-0 flex-1">
              <p className="text-[13px] leading-relaxed text-slate-700">{step.action}<Citations claim={step} labels={labels} /></p>
              <div className="mt-1.5 flex flex-wrap gap-1">
                <Pill>{humanize(step.kind)}</Pill>
                <Pill cls={RISK_TONE[step.risk] ?? TONE.red}>{step.risk} risk</Pill>
                {step.host && <Pill>on {step.host}</Pill>}
              </div>
              {step.command && (
                <>
                  <pre className="mt-2 overflow-x-auto rounded-lg bg-slate-900 p-3 text-[12px] text-slate-100">{step.command}</pre>
                  {NEEDS_CARE.test(step.command) && (
                    <p className="mt-1 text-[12px] text-amber-800">Check this command line by line: it chains commands, downloads, deletes or needs root.</p>
                  )}
                </>
              )}
            </div>
          </li>
        ))}
      </ol>
    </section>
  );
}

const STATUS = {
  confirmed: { label: "Confirmed", Icon: CircleCheck, cls: TONE.green },
  likely: { label: "Likely", Icon: CircleHelp, cls: TONE.amber },
  ruled_out: { label: "Ruled out", Icon: CircleX, cls: TONE.gray },
} as const;

function gradeNote(h: Hypothesis, basis: ConfidenceBasis | null): string | null {
  if (basis?.other_confirmed?.includes(h.id)) return "Confirmed beside the cause: high needs one confirmed explanation, with contributing factors in it.";
  if (h.status !== "ruled_out") return null;
  if (h.evidence_against.length === 0) return "Marked ruled out with no evidence cited against it, so the grade does not count it.";
  if (basis && !basis.ruled_out.includes(h.id)) return "Not counted as ruled out: that takes metric series or event logs about what it names, showing something the cause does not rest on.";
  return null;
}

function EvidenceList({ label, ids, labels }: { label: string; ids: string[]; labels: Map<string, string> }) {
  return (
    <span className="inline-flex flex-wrap items-center gap-1">
      <span className="text-slate-400">{label}</span>
      {ids.length ? ids.map((id) => <EvidenceChip key={id} id={id} labels={labels} />) : <span className="text-slate-300">none cited</span>}
    </span>
  );
}

function HypothesesSection({ hypotheses, basis, labels }: { hypotheses: Hypothesis[]; basis: ConfidenceBasis | null; labels: Map<string, string> }) {
  if (!hypotheses.length) return null;
  return (
    <Block title="Hypotheses the AI weighed"
      intro="Each possible cause, with the evidence for and against it. A rival counts as ruled out only with metric series or event logs of its own about what it names.">
      <Rows>
        {hypotheses.map((h) => {
          const s = STATUS[h.status] ?? STATUS.likely;
          const note = gradeNote(h, basis);
          return (
            <li key={h.id} className={`${ROW} flex flex-col gap-1.5 text-[13px]`}>
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-[11px] text-slate-400">{evidenceName(h.id)}</span>
                <span className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11.5px] font-semibold ${s.cls}`}><s.Icon size={13} aria-hidden />{s.label}</span>
                {h.id === basis?.leading && <span className="text-[11.5px] font-semibold text-[#005B96]">the probable cause</span>}
              </div>
              <p className={h.status === "ruled_out" ? "text-slate-400" : "text-slate-700"}>{h.statement}</p>
              <div className="flex flex-wrap gap-x-4 gap-y-1 text-[12px]">
                <EvidenceList label="For" ids={h.evidence_for} labels={labels} />
                <EvidenceList label="Against" ids={h.evidence_against} labels={labels} />
              </div>
              {!!h.leads?.length && <p className="text-[12px] text-slate-500">Follows a lead from people: {h.leads.join(", ")}</p>}
              {h.rests_on_leads && <p className="text-[12px] text-amber-700">Rests on leads from people alone, so it is not confirmed by evidence.</p>}
              {h.claimed_status && (
                <p className="text-[12px] text-amber-700">
                  The AI called it {h.claimed_status === "ruled_out" ? "ruled out" : h.claimed_status} on leads from people alone; a lead settles nothing, so it stays likely.
                </p>
              )}
              {note && <p className="text-[12px] text-amber-700">{note}</p>}
            </li>
          );
        })}
      </Rows>
    </Block>
  );
}

const AREA_NAMES: Record<string, string> = { logs: "Logs", metrics: "Metrics", changes: "Changes", topology: "Topology", traces: "Traces", other: "Other" };

function BlindSpotsSection({ spots }: { spots: BlindSpot[] }) {
  const areas = BLIND_SPOT_AREAS.map((area) => ({ area: area as string, items: spots.filter((s) => s.area === area) })).filter((a) => a.items.length);
  const unknown = spots.filter((s) => !BLIND_SPOT_AREAS.includes(s.area));
  if (unknown.length) areas.push({ area: "other", items: unknown });
  return (
    <Block title="Blind spots" intro="What the analysis could not see. Code notes a source that failed, a limit reached or something not set up; the AI notes what the evidence leaves open.">
      {areas.length === 0 ? <p className="text-[13px] text-slate-400">None noted.</p> : (
        <Rows>
          {areas.map(({ area, items }) => (
            <li key={area} className={`${ROW} grid gap-1 text-[13px] sm:grid-cols-[6rem_1fr] sm:gap-3`}>
              <span className="font-semibold text-slate-700">{AREA_NAMES[area] ?? area}</span>
              <ul className="flex flex-col gap-1">
                {items.map((s, i) => (
                  <li key={i} className="flex items-start justify-between gap-3 text-slate-600">
                    <span>{s.text}</span>
                    <Pill cls={TONE.gray} title={s.by === "code" ? "Found by code from the sources and limits" : "Noted by the AI"}>{s.by === "code" ? "code" : "AI"}</Pill>
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </Rows>
      )}
    </Block>
  );
}

const TOOL_NAMES: Record<string, string> = { query_logs: "Logs", query_metrics: "Metrics", topology: "Topology", past_incident: "Past incident" };
const CALL_STATUS: Record<string, [string, string]> = {
  ok: ["answered", TONE.green], repeat: ["same as before", TONE.gray], skipped: ["not run", TONE.gray],
  refused: ["refused", TONE.amber], failed: ["failed", TONE.red],
};
const CALL_DOT: Record<string, string> = { ok: "bg-emerald-500", repeat: "bg-slate-300", skipped: "bg-slate-300", refused: "bg-amber-400", failed: "bg-rose-500" };
/** What a query asked for, on one line: "hosts db-core-01 · start 18 Oct, 06:30:00". */
const asked = (args: Record<string, unknown>) => Object.entries(args)
  .filter(([, v]) => v !== null && v !== "" && !(Array.isArray(v) && v.length === 0))
  .map(([k, v]) => `${k} ${Array.isArray(v) ? v.join(", ") : k === "start" || k === "end" ? whenAt(String(v)) : String(v)}`)
  .join(" · ");

/** One line when no follow-up question brought anything back, saying why and what to do (owner item D3). */
export function nothingReturned(calls: LookedAt[], evidence: EvidenceBundle | null): string | null {
  if (!calls.length || calls.some((c) => c.status === "ok" && c.records > 0)) return null;
  const named = !!(evidence?.entities.hosts.length || evidence?.entities.services.length);
  return `${plural(calls.length, "follow-up question")}, none returned data: ${named
    ? "the sources hold nothing for what was asked. Add a hint about where to look and analyse again."
    : "the ticket names no host or service. Add the affected CI or a hint and analyse again."}`;
}

function InvestigationSection({ calls, reduced, labels, evidence }: { calls: LookedAt[]; reduced: boolean; labels: Map<string, string>; evidence: EvidenceBundle | null }) {
  const rounds = new Set(calls.map((c) => c.round)).size;
  const none = nothingReturned(calls, evidence);
  const list = calls.length > 0 && (
        <Rows as="ol">
          {calls.map((c) => {
            const [label] = CALL_STATUS[c.status] ?? [c.status];
            const question = c.arguments ? asked(c.arguments) : "";
            return (
              <li key={c.id} className={`${ROW} flex gap-3 text-[13px]`}>
                <span className="w-7 shrink-0 font-mono text-[11px] leading-6 text-slate-400">{c.id}</span>
                <div className="flex min-w-0 flex-1 flex-col gap-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className={`h-2 w-2 shrink-0 cursor-help rounded-full ${CALL_DOT[c.status] ?? "bg-slate-300"}`} title={`This question was ${label}`} aria-label={label} />
                    <span className="font-semibold text-slate-700">{TOOL_NAMES[c.tool] ?? c.tool}</span>
                    {c.tool !== "past_incident" && c.tool !== "topology" && <span className="text-[12px] text-slate-400">{plural(c.records, "record")}</span>}
                    <span className="text-[12px] text-slate-400">round {c.round}</span>
                  </div>
                  {c.reason && <p className="text-slate-600">{c.reason}</p>}
                  {question && <p className="break-words font-mono text-[11.5px] text-slate-400">{question}</p>}
                  {!!c.evidence?.length && <span className="inline-flex flex-wrap items-center gap-1 text-[12px]"><span className="text-slate-400">Showed</span><Chips ids={c.evidence} labels={labels} /></span>}
                  {c.note && <p className="text-[12px] text-slate-400">{c.note}</p>}
                </div>
              </li>
            );
          })}
        </Rows>
  );
  return (
    <Block title="How the AI investigated" intro={<>
      {calls.length === 0
        ? "The AI wrote the analysis from the evidence collected, without asking the sources for more."
        : none ?? `Before it wrote the analysis, the AI asked the evidence sources ${plural(calls.length, "question")} in ${plural(rounds, "round")}, in this order.`}
      {reduced && calls.length > 0 && " What each one asked for and returned is shown to people who may query the evidence sources."}
    </>}>
      {none ? (
        <details className="group">
          <summary className="flex cursor-pointer list-none items-center gap-1 text-[12px] font-semibold text-[#005B96]">
            <ChevronRight size={13} className="transition-transform group-open:rotate-90" aria-hidden /> Show the {plural(calls.length, "question")}
          </summary>
          <div className="mt-2">{list}</div>
        </details>
      ) : list}
    </Block>
  );
}

type ReportProps = { report: RcaReport; meta: RcaReportMeta | null; evidence: EvidenceBundle | null };

const useLabels = ({ report, meta, evidence }: ReportProps) => useReportLabels(useCitationLabels(evidence, meta), report);

/** Summary: the cause card with the Impact and Owner tiles, and the AI summary. */
export function SummaryPart(props: ReportProps) {
  const { report } = props;
  const labels = useLabels(props);
  return (
    <>
      <div className="grid gap-2.5 lg:grid-cols-[1.4fr_1fr] [&>*]:min-w-0">
        <CauseCard cause={report.probable_cause} labels={labels} />
        <div className="flex flex-col gap-2.5">
          <Tile label="Impact">{report.impact || "Not stated"}</Tile>
          <Tile label="Owner">
            <span className="font-semibold">{report.owner?.team || "Not named"}</span>
            {report.owner?.reason && <span className="mt-0.5 block text-[12px] text-slate-500">{report.owner.reason}</span>}
          </Tile>
        </div>
      </div>
      <section aria-label="Summary" className="flex flex-col gap-1.5 rounded-xl bg-[#005B96]/5 p-4">
        <span className="flex items-center gap-1.5 text-[12px] font-semibold text-[#005B96]"><Sparkles size={13} aria-hidden /> AI summary</span>
        <p className="text-[13.5px] leading-relaxed text-slate-700">{localTimes(report.summary)}</p>
      </section>
    </>
  );
}

/** Fix: the suggested steps with their risk. */
export function FixStepsPart(props: ReportProps) {
  const labels = useLabels(props);
  return <SuggestedFix report={props.report} labels={labels} />;
}

/** Evidence: what the evidence shows and the timeline. */
export function FindingsPart(props: ReportProps) {
  const { report } = props;
  const labels = useLabels(props);
  return (
    <>
      {report.findings.length > 0 && (
        <Block title="What the evidence shows">
          <Rows>{report.findings.map((f, i) => <li key={i} className={`${ROW} text-[13px] text-slate-700`}>{f.claim}<Citations claim={f} labels={labels} /></li>)}</Rows>
        </Block>
      )}
      {report.timeline.length > 0 && (
        <Block title="Timeline">
          <ol aria-label="What happened, as the analysis reads it" className={`${CARD} flex flex-col gap-0 px-4 py-2`}>
            {report.timeline.map((item, i) => (
              <li key={i} className="grid grid-cols-[4.5rem_1fr] gap-3 border-l-2 border-[#005B96]/20 py-1.5 pl-3">
                <time dateTime={item.time} className="font-mono text-[12px] tabular-nums text-slate-400">{timeAt(item.time)}</time>
                <span className="text-[13px] text-slate-700">{item.event}<Citations claim={item} labels={labels} /></span>
              </li>
            ))}
          </ol>
        </Block>
      )}
    </>
  );
}

/** Investigation: the hypotheses weighed, the leads, the cause chains, how the AI investigated and its blind spots. */
export function InvestigationPart(props: ReportProps) {
  const { report, evidence } = props;
  const labels = useLabels(props);
  return (
    <>
      {report.hypotheses && <HypothesesSection hypotheses={report.hypotheses} basis={report.probable_cause.confidence_basis ?? null} labels={labels} />}
      {report.lead_review && <LeadsSection reviews={report.lead_review} labels={labels} />}
      {/* a report where the AI built the chains shows them; any other, code's chains with the AI's verdicts */}
      {report.cause_chains ? (
        <CauseChainsSection chains={report.cause_chains} evidence={evidence} labels={labels} />
      ) : evidence?.correlation ? (
        <CorrelationSection correlation={evidence.correlation} evidence={evidence} labels={labels} reviews={report.correlation_review ?? []} />
      ) : null}
      {report.looked_at && <InvestigationSection calls={report.looked_at} reduced={!!report.looked_at_reduced} labels={labels} evidence={evidence} />}
      {report.blind_spots && <BlindSpotsSection spots={report.blind_spots} />}
      {!report.blind_spots && report.gaps.length > 0 && <Caveats title="What the analysis could not establish" items={report.gaps} />}
    </>
  );
}

/** History: the past tickets the RCA found related. */
export function RelatedPart({ report }: { report: RcaReport }) {
  if (!report.related_incidents.length) return null;
  return (
    <Block title="Related past tickets">
      <Rows>
        {report.related_incidents.map((r) => (
          <li key={r.id} className={`${ROW} flex flex-col text-[13px]`}>
            <Link href={`/helpdesk/tickets/${encodeURIComponent(r.incident_id)}`} className="self-start font-medium text-[var(--color-base)] hover:underline">
              #{r.incident_id}{r.name ? ` · ${r.name}` : ""}
            </Link>
            <span className="text-slate-500">{r.reason}</span>
          </li>
        ))}
      </Rows>
    </Block>
  );
}

/** Who wrote it, when, and what was masked. */
export function ReportMetaLine({ meta }: { meta: RcaReportMeta | null }) {
  if (!meta) return null;
  const redacted = Object.entries(meta.redactions ?? {});
  return (
    <p className="text-[11.5px] text-slate-400">
      Written by CAIVA AI at {whenAt(meta.generated_at)} from the evidence collected.
      {redacted.length > 0 && ` Masked before sending: ${maskedList(redacted)}.`}
      {meta.citations_dropped.length > 0 && ` ${meta.citations_dropped.length} citations to unknown evidence were removed.`}
    </p>
  );
}
