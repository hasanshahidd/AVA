"use client";

/** Cause chains (port of Avacom correlation-section.tsx): code's chains (C1..) built from when each anomaly began
 *  against a baseline, with the AI's verdict on each; or the chains the AI built (CC1..) from those onsets. */
import { useId, useMemo, useState } from "react";
import { CircleCheck, CircleX, Contrast, Sparkles } from "lucide-react";
import type {
  CauseChain, Correlation, CorrelationChain, CorrelationOnset, CorrelationReview, CorrelationStep,
  EvidenceBundle, EvidencePattern, MetricOnset,
} from "./_rca_types";
import { Block, CARD, Citations, EvidenceChip, TONE, formatLag, formatNumber, moduleName, useCitationLabels, timeAt, evidenceName, readableTemplate } from "./_rca_parts";

const BASELINE = { day: "against the same window a day earlier", hour: "against the hour before the window" } as const;
const STEPS_SHOWN = 6; // a long chain shows its first steps until asked for the rest
const NO_UNIT = new Set(["count", "number", "1"]);
const VERDICT = {
  confirmed: { label: "Confirmed", Icon: CircleCheck, cls: TONE.green },
  partly: { label: "Partly confirmed", Icon: Contrast, cls: TONE.amber },
  rejected: { label: "Rejected", Icon: CircleX, cls: TONE.red },
} as const;

const isMetricOnset = (o: CorrelationOnset): o is MetricOnset => o.kind === "threshold" || o.kind === "change";

function measured(value: number, unit: string | null) {
  const n = formatNumber(value);
  if (!unit || NO_UNIT.has(unit.toLowerCase())) return n;
  return unit === "%" ? `${n}%` : `${n} ${unit}`;
}

/** "volume.used_pct rose from 62.1% to 99.1%; above its threshold of 90% from 23:42:38". */
function metricChange(o: MetricOnset): string {
  const { metric, unit, baseline, peak, threshold, crossed_at } = o;
  if (o.kind === "threshold" && threshold !== null) {
    const from = baseline !== null ? `, up from ${measured(baseline, unit)}` : "";
    return `${metric} reached its threshold of ${measured(threshold, unit)}${from}; peak ${measured(peak, unit)}`;
  }
  const crossed = threshold !== null && crossed_at ? `; above its threshold of ${measured(threshold, unit)} from ${timeAt(crossed_at)}` : "";
  if (baseline === null) return `${metric} left its usual level; peak ${measured(peak, unit)}${crossed}`;
  return `${metric} ${peak >= baseline ? "rose" : "fell"} from ${measured(baseline, unit)} to ${measured(peak, unit)}${crossed}`;
}

function rootLabel(o: CorrelationOnset | undefined, fallback: string): string {
  if (!o) return fallback;
  const where = o.host ?? o.service;
  const sev = !isMetricOnset(o) && o.severity ? `${o.severity.toLowerCase()} ` : "";
  const what = isMetricOnset(o) ? o.metric : `${o.kind === "new pattern" ? "a new" : "a more frequent"} ${sev}log line`;
  return where ? `${what} on ${where}` : what;
}

function WhatChanged({ onset, pattern, labels }: { onset: CorrelationOnset; pattern?: EvidencePattern; labels: Map<string, string> }) {
  const chip = <EvidenceChip id={onset.evidence} labels={labels} />;
  if (isMetricOnset(onset)) return <span className="text-[13px] text-slate-700">{metricChange(onset)} {chip}</span>;
  const what = onset.kind === "new pattern" ? `New ${onset.severity ? `${onset.severity.toLowerCase()} ` : ""}log line` : "Log line more frequent than in the baseline";
  return (
    <>
      <span className="text-[13px] text-slate-700">{what}, <span className="tabular-nums">×{onset.count}</span> {chip}</span>
      {pattern?.template && <code className="line-clamp-2 break-words font-mono text-[11.5px] text-slate-400" title={readableTemplate(pattern.template)}>{readableTemplate(pattern.template)}</code>}
    </>
  );
}

const Num = ({ n, first }: { n: number; first: boolean }) => (
  <span className={`grid h-6 w-6 shrink-0 place-items-center rounded-full text-[11px] font-bold ${first ? "bg-[#005B96] text-white" : "bg-slate-100 text-slate-700"}`}>{n}</span>
);

function StepRow({ step, number, onset, after, last, pattern, labels }: {
  step: CorrelationStep; number: number; onset?: CorrelationOnset; after?: number; last: boolean; pattern?: EvidencePattern; labels: Map<string, string>;
}) {
  const where = onset ? [onset.host, onset.service].filter(Boolean).join(" · ") : "";
  return (
    <li className="grid grid-cols-[1.5rem_1fr] gap-x-3">
      <span className="flex flex-col items-center" aria-hidden>
        <Num n={number} first={number === 1} />
        {!last && <span className="w-px flex-1 bg-slate-300" />}
      </span>
      <div className={`flex min-w-0 flex-col gap-1 ${last ? "" : "pb-4"}`}>
        <span className="sr-only">Step {number}: </span>
        {onset ? (
          <>
            <span className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-slate-400">
              <span className="font-mono tabular-nums text-slate-700">{timeAt(onset.at)}</span>
              <span className="rounded-full bg-[#005B96]/10 px-2 font-semibold text-[#005B96]">{moduleName(onset.module)}</span>
              {where && <span>{where}</span>}
              {onset.before_window && <span className="text-amber-800" title="It began in the hour before the ticket's window">began before the window</span>}
            </span>
            <WhatChanged onset={onset} pattern={pattern} labels={labels} />
          </>
        ) : <span className="text-[13px] text-slate-400">{step.onset}</span>}
        {step.after && (
          <span className="text-[12px] text-slate-400">
            After step {after ?? step.after}{step.why ? `: ${step.why}` : ""}
            {step.lag_s === null ? "" : step.lag_s === 0 ? ", at the same time" : `, ${formatLag(step.lag_s)} later`}
          </span>
        )}
      </div>
    </li>
  );
}

function ChainCard({ chain, review, reviewed, onsets, patterns, labels }: {
  chain: CorrelationChain; review?: CorrelationReview; reviewed: boolean;
  onsets: Map<string, CorrelationOnset>; patterns: Map<string, EvidencePattern>; labels: Map<string, string>;
}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const numbers = new Map(chain.steps.map((s, i) => [s.onset, i + 1]));
  const { earliest, alerts, upstream, size } = chain.parts;
  const folded = !open && chain.steps.length > STEPS_SHOWN + 2;
  const steps = folded ? chain.steps.slice(0, STEPS_SHOWN) : chain.steps;
  const v = review ? VERDICT[review.verdict] : null;
  return (
    <article aria-labelledby={`${id}-t`} className={`${CARD} flex flex-col gap-3 p-4`}>
      <header className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h4 id={`${id}-t`} className="flex items-center gap-2 text-[14px] font-semibold text-slate-800">
            <span className="rounded-full bg-slate-800 px-2 text-[11px] font-bold text-white">{evidenceName(chain.id)}</span>
            <span className="min-w-0">Starts with {rootLabel(onsets.get(chain.root), chain.root)}</span>
          </h4>
          <p className="mt-1 flex flex-wrap items-center gap-1 text-[12.5px] text-slate-500">
            {chain.alerts > 0 && <>Explains {chain.explains.length} of {chain.alerts} alert{chain.alerts === 1 ? "" : "s"}{chain.explains.map((a) => <EvidenceChip key={a} id={a} labels={labels} />)}<span aria-hidden>·</span></>}
            <span className="cursor-help" title={`How early it starts ${earliest.toFixed(2)}, alerts it explains ${alerts.toFixed(2)}, services that depend on it ${upstream.toFixed(2)}, size of the change ${size.toFixed(2)}`}>
              score {chain.score.toFixed(2)}
            </span>
          </p>
        </div>
        {reviewed && (v
          ? <span className={`inline-flex shrink-0 items-center gap-1 rounded-full px-2.5 py-0.5 text-[11.5px] font-semibold ${v.cls}`}><v.Icon size={13} aria-hidden />{v.label}</span>
          : <span className={`shrink-0 rounded-full px-2.5 py-0.5 text-[11.5px] font-semibold ${TONE.gray}`}>No verdict</span>)}
      </header>
      {review && (
        <div className="flex flex-col gap-0.5 rounded-lg bg-[#005B96]/5 px-3 py-2">
          <span className="flex items-center gap-1.5 text-[12px] font-semibold text-[#005B96]"><Sparkles size={13} aria-hidden /> AI verdict</span>
          <p className="text-[13px] text-slate-700">{review.reason || VERDICT[review.verdict]?.label}<Citations claim={review} labels={labels} /></p>
        </div>
      )}
      <ol id={`${id}-s`} aria-label={`Steps of ${evidenceName(chain.id)}`} className="flex flex-col">
        {steps.map((step, i) => {
          const onset = onsets.get(step.onset);
          return <StepRow key={step.onset} step={step} number={i + 1} onset={onset} after={step.after ? numbers.get(step.after) : undefined}
            last={i === steps.length - 1} pattern={onset && !isMetricOnset(onset) ? patterns.get(onset.evidence) : undefined} labels={labels} />;
        })}
      </ol>
      {chain.steps.length > STEPS_SHOWN + 2 && (
        <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} aria-controls={`${id}-s`}
          className="self-start rounded-full bg-slate-100 px-3 py-1 text-[12px] font-semibold text-slate-700 hover:bg-slate-200">
          {open ? "Show fewer steps" : `Show ${chain.steps.length - STEPS_SHOWN} more step${chain.steps.length - STEPS_SHOWN === 1 ? "" : "s"}`}
        </button>
      )}
      {!folded && (chain.more_steps ?? 0) > 0 && <p className="text-[12px] text-slate-400">{chain.more_steps} later step{chain.more_steps === 1 ? "" : "s"} not shown.</p>}
    </article>
  );
}

function aiLine(chains: number, reviewed: number | null, writing: boolean, comparison: boolean) {
  if (comparison) return "The AI did not see them: it built its own.";
  if (reviewed === null) return writing ? "The AI is writing the analysis." : "The AI did not check them.";
  if (reviewed === chains) return chains === 1 ? "The AI gave it a verdict." : "The AI gave each a verdict.";
  return reviewed ? `The AI gave a verdict on ${reviewed} of ${chains}.` : "The AI gave no verdict on them.";
}

/** Code's chains (C1..), each as its steps in time order, with the AI's verdict. `reviews`: null when no report yet. */
export function CorrelationSection({ correlation, evidence, reviews, labels: given, writing = false, comparison = false }: {
  correlation: Correlation; evidence: EvidenceBundle; reviews: CorrelationReview[] | null;
  labels?: Map<string, string>; writing?: boolean; comparison?: boolean;
}) {
  const own = useCitationLabels(given ? null : evidence, null);
  const labels = given ?? own;
  const onsets = useMemo(() => new Map(correlation.onsets.map((o) => [o.id, o])), [correlation]);
  const patterns = useMemo(() => new Map(evidence.patterns.map((p) => [p.id, p])), [evidence]);
  if (!correlation.baseline && !correlation.chains.length) return null; // the correlation did not run
  const verdicts = new Map((reviews ?? []).map((r) => [r.id, r]));
  const reviewed = reviews ? correlation.chains.filter((c) => verdicts.has(c.id)).length : null;
  const ref = correlation.baseline?.reference;
  const dated = ref ? `dated each anomaly ${BASELINE[ref]}` : "dated each anomaly without a baseline";
  const linked = correlation.topology_services === 0 ? "" : " or along the service topology";
  const ai = correlation.chains.length ? ` ${aiLine(correlation.chains.length, reviewed, writing, comparison)}` : "";
  const body = correlation.chains.length === 0 ? (
    <p className={`${CARD} p-4 text-[13px] text-slate-400`}>
      {correlation.onsets.length ? "No anomaly led to another, so there is no chain to show." : "Nothing stood out against the baseline, so there is no chain to show."}
    </p>
  ) : correlation.chains.map((c) => (
    <ChainCard key={c.id} chain={c} review={verdicts.get(c.id)} reviewed={reviews !== null} onsets={onsets} patterns={patterns} labels={labels} />
  ));
  const intro = `Before the AI read anything, code ${dated} and linked those on a shared host or service${linked}.${ai} Times in the workspace time zone, with UTC alongside.`;
  if (comparison) return <div className="flex flex-col gap-2"><p className="text-[12.5px] text-slate-500">{intro}</p>{body}</div>;
  return <Block title="Cause chains" intro={intro}>{body}</Block>;
}

function BuiltChainCard({ chain, onsets, labels }: { chain: CauseChain; onsets: Map<string, CorrelationOnset>; labels: Map<string, string> }) {
  const first = chain.steps[0];
  const root = first?.onset ? onsets.get(first.onset) : undefined;
  return (
    <article className={`${CARD} flex flex-col gap-3 p-4`}>
      <header className="min-w-0">
        <h4 className="flex items-center gap-2 text-[14px] font-semibold text-slate-800">
          <span className="rounded-full bg-slate-800 px-2 text-[11px] font-bold text-white">{evidenceName(chain.id)}</span>
          <span className="min-w-0">Starts with {rootLabel(root, first?.event || "evidence no onset dates")}</span>
        </h4>
        {chain.explains.length > 0 && (
          <p className="mt-1 flex flex-wrap items-center gap-1 text-[12.5px] text-slate-500">Explains{chain.explains.map((a) => <EvidenceChip key={a} id={a} labels={labels} />)}</p>
        )}
      </header>
      {chain.reason && (
        <div className="flex flex-col gap-0.5 rounded-lg bg-[#005B96]/5 px-3 py-2">
          <span className="flex items-center gap-1.5 text-[12px] font-semibold text-[#005B96]"><Sparkles size={13} aria-hidden /> Why the AI links them</span>
          <p className="text-[13px] text-slate-700">{chain.reason}</p>
        </div>
      )}
      <ol aria-label={`Steps of ${evidenceName(chain.id)}`} className="flex flex-col gap-3">
        {chain.steps.map((step, i) => {
          const where = [step.host, step.service].filter(Boolean).join(" · ");
          return (
            <li key={i} className="grid grid-cols-[1.5rem_1fr] gap-x-3">
              <span aria-hidden><Num n={i + 1} first={i === 0} /></span>
              <div className="flex min-w-0 flex-col gap-1">
                <span className="sr-only">Step {i + 1}: </span>
                {step.at && (
                  <span className="flex flex-wrap items-center gap-x-2 text-[12px] text-slate-400">
                    <span className="font-mono tabular-nums text-slate-700">{timeAt(step.at)}</span>{where && <span>{where}</span>}
                  </span>
                )}
                <p className="text-[13px] text-slate-700">{step.event}<Citations claim={step} labels={labels} /></p>
                {step.why && <p className="text-[12px] text-slate-400">{step.why}</p>}
              </div>
            </li>
          );
        })}
      </ol>
    </article>
  );
}

/** The chains the AI built (CC1..). Code's chains, which the AI did not see, stay one click away for comparison. */
export function CauseChainsSection({ chains, evidence, labels }: { chains: CauseChain[]; evidence: EvidenceBundle | null; labels: Map<string, string> }) {
  const correlation = evidence?.correlation;
  const onsets = useMemo(() => new Map((correlation?.onsets ?? []).map((o) => [o.id, o])), [correlation]);
  return (
    <Block title="Cause chains" intro="The AI built these from when code dated each anomaly and what depends on what. Code checked each citation and the order of the times. Times in the workspace time zone, with UTC alongside.">
      {chains.length === 0
        ? <p className={`${CARD} p-4 text-[13px] text-slate-400`}>The AI built no cause chain.</p>
        : chains.map((c) => <BuiltChainCard key={c.id} chain={c} onsets={onsets} labels={labels} />)}
      {evidence && correlation && correlation.chains.length > 0 && (
        <details className={`${CARD} p-4`}>
          <summary className="cursor-pointer text-[13px] font-semibold text-slate-700">Code&apos;s chains, for comparison</summary>
          <div className="mt-3"><CorrelationSection correlation={correlation} evidence={evidence} labels={labels} reviews={null} comparison /></div>
        </details>
      )}
    </Block>
  );
}
