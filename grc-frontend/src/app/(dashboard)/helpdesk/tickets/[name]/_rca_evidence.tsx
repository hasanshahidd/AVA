"use client";

/** The evidence bundle the analysis read (port of Avacom evidence-section.tsx and metric-series.tsx): its window,
 *  counts, entities, sources, caveats, performance metrics and event-log patterns with example records. */
import { useMemo, useState } from "react";
import { BadgeCheck, ChevronDown, ChevronRight, ShieldX } from "lucide-react";
import type { EvidenceBundle, EvidencePattern, EvidenceRecord, EvidenceSeries } from "./_rca_types";
import { Block, CARD, Caveats, Pill, ROW, Rows, TONE, Tile, cameFrom, formatNumber, moduleName, whenAt, timeAt, evidenceName, readableTemplate } from "./_rca_parts";
import { humanize } from "@/lib/hdFormat";

const SEVERITY_TONE: Record<string, string> = {
  emergency: TONE.red, alert: TONE.red, critical: TONE.red, error: TONE.red, high: "bg-orange-50 text-orange-700",
  warning: TONE.amber, medium: TONE.amber, notice: TONE.blue, info: TONE.blue, informational: TONE.blue, low: TONE.gray, debug: TONE.gray,
};
const Severity = ({ value }: { value: string | null }) =>
  value ? <Pill cls={SEVERITY_TONE[value.toLowerCase()] ?? TONE.gray}>{humanize(value.toLowerCase())}</Pill> : <span className="text-slate-300">—</span>;

/** A record is verified when the source's signed checkpoints and integrity check covered it. */
function VerifiedMark({ verified }: { verified: boolean | null }) {
  if (verified === true) return <span className="inline-flex items-center gap-1 text-emerald-600" title="Tamper-evident and verified"><BadgeCheck size={13} /> verified</span>;
  if (verified === false) return <span className="inline-flex items-center gap-1 text-rose-600" title="Failed its integrity check"><ShieldX size={13} /> not verified</span>;
  return null;
}

function EntityChips({ label, values }: { label: string; values: string[] }) {
  if (!values?.length) return null;
  return (
    <div className="flex flex-wrap items-center gap-1">
      <span className="w-16 text-[12.5px] text-slate-400">{label}</span>
      {values.map((v) => <Pill key={v} cls={TONE.gray}>{v}</Pill>)}
    </div>
  );
}

const W = 96, H = 24;
/** The trend as a small line; the threshold, when there is one, as a dashed line. */
function Sparkline({ trend, threshold }: { trend: number[]; threshold: number | null }) {
  if (!trend || trend.length < 2) return null;
  const values = threshold === null ? trend : [...trend, threshold];
  const low = Math.min(...values);
  const span = Math.max(...values) - low || 1;
  const y = (v: number) => H - 2 - ((v - low) / span) * (H - 4);
  const points = trend.map((v, i) => `${(i / (trend.length - 1)) * W},${y(v)}`).join(" ");
  return (
    <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} aria-hidden="true" className="shrink-0 text-[#005B96]">
      {threshold !== null && <line x1={0} x2={W} y1={y(threshold)} y2={y(threshold)} stroke="#f59e0b" strokeDasharray="3 2" />}
      <polyline points={points} fill="none" stroke="currentColor" strokeWidth={1.5} />
    </svg>
  );
}

function MetricSeriesList({ series }: { series: EvidenceSeries[] }) {
  if (!series.length) return null;
  return (
    <Block title="Performance metrics">
      <Rows>
        {series.map((m) => (
          <li key={m.id} className={`${ROW} flex flex-wrap items-center gap-x-3 gap-y-1`}>
            <span className="font-mono text-[11px] text-slate-400">{evidenceName(m.id)}</span>
            <span className="text-[13px] font-medium text-slate-700">{m.metric}{m.unit ? ` (${m.unit})` : ""}</span>
            <span className="text-[12px] text-slate-400">{[m.host, m.service, cameFrom(m.source, m.module)].filter(Boolean).join(" · ")}</span>
            <Sparkline trend={m.trend} threshold={m.threshold} />
            <span className="text-[12px] tabular-nums text-slate-700">
              {formatNumber(m.first.value)} → {formatNumber(m.last.value)}, high {formatNumber(m.max.value)} at {timeAt(m.max.at)}
              {m.crossed_at ? `, reached ${formatNumber(m.threshold ?? 0)} at ${timeAt(m.crossed_at)}` : ""}
            </span>
          </li>
        ))}
      </Rows>
    </Block>
  );
}

function RecordRow({ r }: { r: EvidenceRecord }) {
  return (
    <div className="grid grid-cols-[3rem_9rem_1fr] gap-2 border-t border-slate-100 py-1.5 text-[12px]">
      <span className="font-mono text-slate-400">{evidenceName(r.id)}</span>
      <span className="text-slate-400">{whenAt(r.timestamp)}<br />{[r.host, r.user].filter(Boolean).join(" · ")}</span>
      <span>
        <span className="break-all font-mono text-slate-700">{r.message}</span>
        <span className="ml-2 text-slate-400">{cameFrom(r.source, r.module)}</span>
        <span className="ml-2"><VerifiedMark verified={r.verified} /></span>
      </span>
    </div>
  );
}

function PatternRow({ p, records }: { p: EvidencePattern; records: Map<string, EvidenceRecord> }) {
  const [open, setOpen] = useState(false);
  const examples = p.examples.map((id) => records.get(id)).filter(Boolean) as EvidenceRecord[];
  const { yes, no } = p.verified;
  // a host's own agent is a module named after the host: name the host once
  const from = p.modules?.length ? p.modules.filter((m) => !p.hosts.includes(m)).map(moduleName) : p.sources;
  const where = [p.hosts.join(", "), p.users.join(", "), from.join(", ")].filter(Boolean);
  return (
    <li className={ROW}>
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open}
        className="-mx-2 flex w-[calc(100%+1rem)] flex-col gap-1 rounded-lg px-2 py-1 text-left hover:bg-slate-50">
        <span className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-slate-400">
          {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          <span className="font-mono">{evidenceName(p.id)}</span>
          <span className="whitespace-nowrap">{timeAt(p.first_seen)}{p.count > 1 && p.last_seen !== p.first_seen ? ` – ${timeAt(p.last_seen)}` : ""}</span>
          <span className="font-semibold tabular-nums text-slate-700">×{p.count}</span>
          <Severity value={p.severity} />
          {no > 0 ? <VerifiedMark verified={false} /> : yes === p.count ? <VerifiedMark verified /> : null}
          {where.length > 0 && <span>{where.join(" · ")}</span>}
        </span>
        <span className="break-words pl-6 font-mono text-[12px] text-slate-700">{p.template ? readableTemplate(p.template) : "(empty)"}</span>
      </button>
      {open && (
        <div className="pl-6 pt-1">
          {examples.length ? examples.map((r) => <RecordRow key={r.id} r={r} />) : <span className="text-[12px] text-slate-400">No example kept for this pattern.</span>}
        </div>
      )}
    </li>
  );
}

export function EvidenceSection({ evidence }: { evidence: EvidenceBundle }) {
  const records = useMemo(() => new Map((evidence.records ?? []).map((r) => [r.id, r])), [evidence]);
  const { stats } = evidence;
  const ok = evidence.sources.filter((s) => s.status === "ok").length;
  const masked = Object.entries(stats.masked ?? {});
  return (
    <Block title="Evidence" intro={<>
      {evidence.window ? `From ${whenAt(evidence.window.start)} to ${whenAt(evidence.window.end)}.` : "From the ticket's time window."}
      {stats.verified.yes > 0 ? ` ${stats.verified.yes} verified as untouched.` : ""}
      {masked.length > 0 ? ` Masked: ${masked.map(([k, n]) => `${n} ${k}`).join(", ")}.` : ""}
    </>}>
      <div className="grid grid-cols-2 gap-2.5 md:grid-cols-4">
        {([["Records", stats.records], ["Sources", `${ok} of ${evidence.sources.length}`], ["Metric series", (evidence.metrics ?? []).length], ["Event-log patterns", stats.patterns]] as const)
          .map(([label, value]) => <Tile key={label} label={label}><span className="text-[17px] font-bold tabular-nums tracking-tight">{value}</span></Tile>)}
      </div>
      <div className={`${CARD} flex flex-col gap-3 p-4`}>
        <div className="flex flex-col gap-1">
          <EntityChips label="Hosts" values={evidence.entities.hosts} />
          <EntityChips label="Services" values={evidence.entities.services} />
          <EntityChips label="Users" values={evidence.entities.users} />
        </div>
        {evidence.sources.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {evidence.sources.map((s) => (
              <Pill key={s.provider_id} cls={s.status === "ok" ? (s.truncated ? TONE.amber : TONE.green) : TONE.red}
                title={s.error ?? (s.truncated ? "Returned as many records as asked for: it may hold more" : "")}>
                {s.name ?? moduleName(s.provider_type)}: {s.status === "ok" ? `${s.records} records` : humanize(s.status)}
              </Pill>
            ))}
          </div>
        )}
      </div>
      {evidence.notes.length > 0 && <Caveats title="What this evidence cannot show" items={evidence.notes} />}
      <MetricSeriesList series={evidence.metrics ?? []} />
      {evidence.patterns.length > 0 && (
        <Block title="Event-log patterns" intro="Select one for its example records.">
          <Rows>{evidence.patterns.map((p) => <PatternRow key={p.id} p={p} records={records} />)}</Rows>
        </Block>
      )}
    </Block>
  );
}
