"use client";

/** Shared bits of the RCA panel (port of Avacom incident-analysis ui/parts.tsx, citations.tsx, lib/format.ts,
 *  lib/utc.ts): times (workspace zone with UTC alongside), row cards, tiles, caveats, pills and the evidence-id chips with hover labels. */
import { useMemo, type ReactNode } from "react";
import { BadgeCheck, ShieldX } from "lucide-react";
import { utcDate } from "../../_ui";
import { humanize } from "@/lib/hdFormat";
import { fmtWithUtc, zoneLabel } from "../../../reports/dates";
import { useWorkspaceTimeZone } from "../../../reports/TimeZoneSetting";
import type { CitedClaim, EvidenceBundle, RcaReport, RcaReportMeta } from "./_rca_types";

export const rcaBase = (name: string) => `/helpdesk/tickets/${encodeURIComponent(name)}/rca`;

// r10: the analysis is written in UTC (the AI is told so); the panel shows the workspace zone with UTC alongside,
// as the incident report does. RcaPanel sets the zone once (useRcaZone) for every time it renders.
let zone: string | undefined;
export function useRcaZone(): void { zone = useWorkspaceTimeZone(); }
const time = (d: Date, timeZone?: string) =>
  new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }).format(d);
const parse = (v?: string | null) => { const d = utcDate(v); return isNaN(d.getTime()) ? null : d; };
/** "02:12:00 GMT+5 (21:12:00 UTC)"; the value itself when it is not a time. */
export const timeAt = (v?: string | null) => {
  const d = parse(v);
  if (!d) return v || "—";
  const label = zoneLabel(d, zone);
  return label === "GMT" ? `${time(d, "UTC")} UTC` : `${time(d, zone)} ${label} (${time(d, "UTC")} UTC)`;
};
/** "30 Nov 2026, 02:40 GMT+5 (29 Nov, 21:40 UTC)"; the value itself when it is not a time. */
export const whenAt = (v?: string | null) => { const d = parse(v); return d ? fmtWithUtc(d, zone) : v || "—"; };
/** r12: a UTC time written into text (the AI writes "2026-11-25 at 11:08:28 UTC") in the house style above. */
export const localTimes = (text?: string | null): string =>
  (text || "").replace(/\b(\d{4}-\d{2}-\d{2})(?:T|\s+at\s+|\s+)(\d{2}:\d{2}(?::\d{2})?)(?:\.\d+)?(?:Z|\s?UTC)/g,
    (_m, d: string, t: string) => whenAt(`${d}T${t}Z`));
// r12: what the masking counted, as people read it: "22 email addresses", not "22 email"
const MASKED: Record<string, string> = { email: "email address", "ip address": "IP address", iban: "IBAN", "api key": "API key", "url credentials": "URL credential" };
export const maskedList = (counts: [string, number][]): string =>
  counts.map(([k, n]) => { const w = MASKED[k] ?? k; return `${n} ${w}${n === 1 ? "" : w.endsWith("ss") ? "es" : "s"}`; }).join(", ");

const MODULE_NAMES: Record<string, string> = { solarwinds: "SolarWinds", dynatrace: "Dynatrace", appdynamics: "AppDynamics", msn: "MSN", helpdesk: "Help Desk" };
export const moduleName = (m: string) => MODULE_NAMES[(m || "").toLowerCase()] ?? humanize(m);
/** r10: an event-log pattern as people read it: "Ticket #N: changed status to …", not "<num>" / "<*>". */
const SLOTS: Record<string, string> = { "<*>": "…", "<num>": "N", "<ip>": "[address]", "<time>": "[time]", "<uuid>": "[id]", "<hex>": "[id]", "<mac>": "[MAC address]" };
export const readableTemplate = (t: string) => t.replace(/<\*>|<(?:num|ip|time|uuid|hex|mac)>/g, (m) => SLOTS[m] ?? m);
export const cameFrom = (source: string, module?: string | null) =>
  module && module !== source ? `${moduleName(module)} via ${moduleName(source)}` : moduleName(source);
/** Whole numbers as they are, others to one decimal, or two below 1. */
export const formatNumber = (v: number) => (Number.isInteger(v) ? String(v) : String(Number(v.toFixed(Math.abs(v) < 1 ? 2 : 1))));
/** "40 s", "3 min", "2 min 20 s", "1 h 5 min". */
export function formatLag(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${total} s`;
  const minutes = Math.floor(total / 60);
  if (minutes < 60) return total % 60 ? `${minutes} min ${total % 60} s` : `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  return minutes % 60 ? `${hours} h ${minutes % 60} min` : `${hours} h`;
}
export const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

// ── layout ──────────────────────────────────────────────────────────────────
export const CARD = "rounded-xl border border-slate-200 bg-white";
export const ROW = "border-b border-slate-100 py-3 last:border-b-0";

/** A white card holding rows split by hairlines; give each row the `ROW` classes. */
export function Rows({ children, as: As = "ul" }: { children: ReactNode; as?: "ul" | "ol" }) {
  return <As className={`${CARD} flex flex-col px-4 py-1`}>{children}</As>;
}

/** A section's heading and the grey line under it. */
export function Block({ title, intro, action, children }: { title: string; intro?: ReactNode; action?: ReactNode; children?: ReactNode }) {
  return (
    <section aria-label={title} className="flex flex-col gap-2">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h3 className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">{title}</h3>
          {intro && <p className="mt-0.5 text-[12.5px] text-slate-500">{intro}</p>}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}

/** A small tile: a muted label over its value. */
export function Tile({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className={`${CARD} flex flex-col gap-1 p-3`}>
      <span className="text-[11.5px] text-slate-400">{label}</span>
      <div className="text-[13px] text-slate-700">{children}</div>
    </div>
  );
}

/** What the analysis or its evidence cannot say, as a list on an amber card. */
export function Caveats({ title, items }: { title: string; items: string[] }) {
  return (
    <section aria-label={title} className="flex flex-col gap-1.5 rounded-xl border border-amber-200 bg-amber-50 p-3 text-amber-900">
      <p className="text-[13px] font-semibold">{title}</p>
      <ul className="ml-4 list-disc text-[13px]">{items.map((item, i) => <li key={i}>{item}</li>)}</ul>
    </section>
  );
}

/** A coloured callout: red for failures, amber for warnings, blue for notes. */
export function Callout({ tone = "amber", title, children }: { tone?: "red" | "amber" | "blue"; title: string; children?: ReactNode }) {
  const cls = { red: "border-rose-200 bg-rose-50 text-rose-800", amber: "border-amber-200 bg-amber-50 text-amber-900", blue: "border-sky-200 bg-sky-50 text-sky-900" }[tone];
  return (
    <div className={`rounded-xl border px-3 py-2.5 text-[13px] ${cls}`} role={tone === "red" ? "alert" : undefined}>
      <p className="font-semibold">{title}</p>
      {children && <div className="mt-1">{children}</div>}
    </div>
  );
}

/** A quiet pill for a fact about a claim or a step; `cls` gives it a tone. */
export function Pill({ children, cls, title }: { children: ReactNode; cls?: string; title?: string }) {
  return (
    <span title={title} className={`inline-flex items-center gap-1 rounded-full px-2 text-[11px] font-medium leading-5 ${cls ?? "border border-slate-200 text-slate-500"}`}>
      {children}
    </span>
  );
}

export const TONE = {
  green: "bg-emerald-50 text-emerald-700", amber: "bg-amber-50 text-amber-800", red: "bg-rose-50 text-rose-700",
  blue: "bg-sky-50 text-sky-700", gray: "bg-slate-100 text-slate-500", violet: "bg-violet-50 text-violet-700",
} as const;
export const RISK_TONE = { low: TONE.green, medium: TONE.amber, high: TONE.red } as const;
export const CONFIDENCE_TONE = { high: TONE.green, medium: TONE.amber, low: TONE.gray } as const;

// ── citations ───────────────────────────────────────────────────────────────
/** What each citation id stands for, to show on hover. */
export function useCitationLabels(evidence: EvidenceBundle | null | undefined, meta: RcaReportMeta | null | undefined) {
  return useMemo(() => {
    const labels = new Map<string, string>();
    evidence?.alerts?.forEach((a) => labels.set(a.id, `Alert: ${a.name}`));
    evidence?.patterns?.forEach((p) => labels.set(p.id, `×${p.count} ${p.template}`));
    evidence?.metrics?.forEach((m) => labels.set(m.id, `${m.metric} on ${m.host ?? m.service ?? m.source}: ${m.first.value} → ${m.last.value}`));
    evidence?.records?.forEach((r) => labels.set(r.id, `${r.timestamp} ${r.host ?? ""} ${r.message}`));
    meta?.past_incidents?.forEach((i) => labels.set(i.id, `Past incident: ${i.name ?? i.incident_id}`));
    return labels;
  }, [evidence, meta]);
}

const TOOL_LABELS: Record<string, string> = { query_logs: "logs", query_metrics: "metrics", topology: "topology", past_incident: "a past incident" };

/** The citation labels with what the report itself names: hypotheses (H..), drill-down calls (D..), chains. */
export function useReportLabels(labels: Map<string, string>, report: RcaReport) {
  return useMemo(() => {
    const all = new Map(labels);
    report.hypotheses?.forEach((h) => all.set(h.id, `Hypothesis: ${h.statement}`));
    report.looked_at?.forEach((c) => all.set(c.id, `Asked for ${TOOL_LABELS[c.tool] ?? c.tool}${c.reason ? `: ${c.reason}` : ""}`));
    report.correlation_review?.forEach((r) => all.set(r.id, `${evidenceName(r.id)}: ${r.reason}`));
    report.cause_chains?.forEach((c) => all.set(c.id, `${evidenceName(c.id)}: ${c.reason}`));
    return all;
  }, [labels, report]);
}

// What each evidence-id prefix stands for (backend rca/: evidence.py A/E/P, metrics.py M,
// analysis.py I, correlation.py C/O, drilldown.py D, hints.py L, leads.py Q, report.py H).
const EVIDENCE_KIND: Record<string, string> = {
  A: "Alert", E: "Log", P: "Log pattern", M: "Metric", I: "Past incident", C: "Cause chain",
  O: "Onset", D: "Check", L: "Analyst note", Q: "Question", H: "Hypothesis",
};

/** "A1" -> "Alert 1", "E20" -> "Log 20"; an id of any other shape is shown as it is. */
export function evidenceName(id: string): string {
  const m = /^([A-Z])(\d+)$/.exec(id);
  return m && EVIDENCE_KIND[m[1]] ? `${EVIDENCE_KIND[m[1]]} ${m[2]}` : id;
}

/** One evidence id as a small chip named for people ("Alert 1"), with what it stands for on hover; `inverse` for the blue cause card. */
export function EvidenceChip({ id, labels, inverse = false }: { id: string; labels: Map<string, string>; inverse?: boolean }) {
  const label = labels.get(id);
  const look = inverse ? "border-white/30 text-white/90" : "border-slate-200 bg-slate-50 text-slate-500";
  return (
    <span title={label ?? "Not in the evidence shown to you"}
      className={`mx-0.5 inline-block whitespace-nowrap rounded-full border px-1.5 text-[11px] leading-4 tabular-nums ${look} ${label ? "cursor-help" : "opacity-70"}`}>
      {evidenceName(id)}
    </span>
  );
}

export function Chips({ ids, labels, inverse }: { ids?: string[]; labels: Map<string, string>; inverse?: boolean }) {
  if (!ids?.length) return null;
  return <span className="ml-1 inline-flex flex-wrap items-center gap-1 align-middle">{ids.map((id) => <EvidenceChip key={id} id={id} labels={labels} inverse={inverse} />)}</span>;
}

/** The evidence ids a claim cites, with "unsupported" and the verified / failed-integrity marks. */
export function Citations({ claim, labels, inverse = false }: { claim: CitedClaim; labels: Map<string, string>; inverse?: boolean }) {
  return (
    <span className="ml-1 inline-flex flex-wrap items-center gap-1 align-middle">
      {(claim.citations ?? []).map((id) => <EvidenceChip key={id} id={id} labels={labels} inverse={inverse} />)}
      {!claim.supported && (
        <span title="Unsupported: the AI cited no evidence for this" aria-label="unsupported"
          className={`grid h-4 w-4 cursor-help place-items-center rounded-full border border-dashed text-[10px] leading-none ${inverse ? "border-white/40 text-white/80" : "border-slate-300 text-slate-400"}`}>
          ?
        </span>
      )}
      {claim.verified === true && <span title="Rests on verified, tamper-evident audit records"><BadgeCheck size={14} className={inverse ? "text-emerald-300" : "text-emerald-600"} /></span>}
      {claim.verified === false && <span title="Cites records that failed their integrity check"><ShieldX size={14} className={inverse ? "text-rose-300" : "text-rose-600"} /></span>}
    </span>
  );
}
