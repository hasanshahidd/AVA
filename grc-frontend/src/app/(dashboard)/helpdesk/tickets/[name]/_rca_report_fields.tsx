"use client";

/** The incident report's read-only fact blocks and its editable fields (port of Avacom incident-report
 *  ui/fact-blocks.tsx, field-editor.tsx, lib/format.ts). A report goes to a regulator: times show in the workspace zone with UTC alongside. */
import type { ChangeEvent, ReactNode } from "react";
import { Sparkles } from "lucide-react";
import { Btn } from "../../_admin";
import { utcDate } from "../../_ui";
import type { FactBlock, FieldValue, PreventiveAction, ReportStage, ReportTemplate, ReportVersion, StoredField, TemplateField } from "./_rca_report_types";
import { CARD, Pill, TONE } from "./_rca_parts";
import { fmtWithUtc } from "../../../reports/dates";
import { useWorkspaceTimeZone } from "../../../reports/TimeZoneSetting";
import { humanize } from "@/lib/hdFormat";

const parse = (v?: string | null) => { const d = utcDate(v); return isNaN(d.getTime()) ? null : d; };
/** "30 Nov 2026, 02:40 GMT+5 (29 Nov, 21:40 UTC)" in the workspace zone, as the .docx / printed report
 *  writes it; the value itself when it is not a time. */
export const utc = (v: string | null | undefined, tz?: string) => { const d = parse(v); return d ? fmtWithUtc(d, tz) : v || "—"; };
/** "2 h 05 min", "12 min", "40 s", as the export writes them. */
function duration(s: number | null | undefined): string {
  if (s === null || s === undefined) return "—";
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60), h = Math.floor(m / 60);
  if (h >= 48) return `${Math.floor(h / 24)} d ${h % 24} h`;
  return h ? `${h} h ${String(m % 60).padStart(2, "0")} min` : `${m} min`;
}
/** When the template's reporting window for the version's stage ends, counted from the first alert. */
export function dueBy(t: ReportTemplate, r: ReportVersion): { at: string; basis: string; hours: number } | null {
  const due = t.due[r.stage];
  const start = parse(r.facts?.incident?.started_at ?? r.facts?.incident?.opened_at);
  if (!due || !start) return null;
  return { at: new Date(start.getTime() + due.hours * 3600 * 1000).toISOString(), basis: due.basis, hours: due.hours };
}
const toLocalInput = (v?: string) => { const d = parse(v); return d ? d.toISOString().slice(0, 16) : ""; };
const fromLocalInput = (v: string) => (v ? `${v}Z` : null);

// ── fact blocks: read from the ticket, never edited ─────────────────────────
const SOURCE = { incident: "Ticket", rca: "Root cause", fix: "Fix", delivery: "RCA sent" } as const;
const HYPOTHESIS: Record<string, [string, string]> = { confirmed: ["Confirmed", TONE.green], likely: ["Open", TONE.amber], ruled_out: ["Ruled out", TONE.gray] };
const STATUS = { draft: "Draft", in_review: "In review", approved: "Approved" } as const;

function Pairs({ rows }: { rows: [string, ReactNode][] }) {
  const shown = rows.filter(([, v]) => v !== null && v !== undefined && v !== "");
  if (!shown.length) return null;
  return (
    <dl className={`${CARD} grid grid-cols-[minmax(9rem,32%)_1fr] text-[13px]`}>
      {shown.map(([label, value]) => (
        <div key={label} className="contents [&:last-child>*]:border-b-0 [&>*]:border-b [&>*]:border-slate-100">
          <dt className="px-4 py-2 text-slate-400">{label}</dt>
          <dd className="min-w-0 break-words px-4 py-2 text-slate-700">{value}</dd>
        </div>
      ))}
    </dl>
  );
}
function List({ title, items }: { title: string; items: ReactNode[] }) {
  if (!items.length) return null;
  return (
    <div className={`${CARD} px-4 py-3`}>
      <h4 className="mb-1.5 text-[12.5px] font-medium text-slate-400">{title}</h4>
      <ul className="flex list-disc flex-col gap-1.5 pl-4 text-[13px] text-slate-700">{items.map((it, i) => <li key={i}>{it}</li>)}</ul>
    </div>
  );
}
const muted = (text: string) => <p className="text-[13px] text-slate-400">{text}</p>;
const by = (who: string | null) => (who ? ` by ${who}` : "");

export function Facts({ block, report }: { block: FactBlock; report: ReportVersion }) {
  const tz = useWorkspaceTimeZone();
  const at = (v?: string | null) => utc(v, tz);
  const { incident, durations, rca, fix, deliveries = [], timeline = [] } = report.facts || ({} as ReportVersion["facts"]);
  if (!incident) return null;
  switch (block) {
    case "incident":
      return <Pairs rows={[["Ticket", incident.name], ["Severity", humanize(incident.severity)], ["Status", incident.status], ["Category", humanize(rca?.category)],
        ["Component at fault", rca?.component], ["Summary by the team", incident.summary]]} />;
    case "times":
      return <Pairs rows={[
        ["First alert", at(incident.started_at)], ["Opened in CAIVA", at(incident.opened_at)],
        ["Acknowledged", incident.acknowledged_at ? at(incident.acknowledged_at) + by(incident.acknowledged_by) : "Not recorded"],
        incident.cancelled_at ? [`${incident.status || "Cancelled"} at`, at(incident.cancelled_at)]
          : ["Resolved", incident.resolved_at ? at(incident.resolved_at) + by(incident.resolved_by) : "Not resolved"],
        ["Time to acknowledge", duration(durations?.to_acknowledge_s)],
        ["Time to resolve", incident.cancelled_at ? "Not applicable: closed without a resolution" : duration(durations?.to_resolve_s)],
        ["Duration from the first alert", duration(durations?.outage_s)],
      ]} />;
    case "services":
      return <Pairs rows={[["Services", incident.services.join(", ") || "—"], ["Hosts", incident.hosts.join(", ") || "—"], ["Detected by", incident.sources.join(", ") || "—"]]} />;
    case "technical_impact":
      return rca?.impact ? <Pairs rows={[["Technical impact (root cause analysis)", rca.impact]]} /> : null;
    case "cause":
      if (!rca) return muted("There is no root cause analysis of this ticket yet.");
      return (
        <>
          <Pairs rows={[["Probable cause", rca.cause], ["Confidence", <>{humanize(rca.confidence) || "Unknown"}{rca.claimed_confidence && <span className="text-slate-400"> (the AI claimed {rca.claimed_confidence})</span>}</>]]} />
          <List title="Basis of the confidence" items={rca.confidence_basis} />
          {!rca.supported && <p className="text-[13px] font-medium text-amber-800">The probable cause cites no evidence: treat it as a hypothesis.</p>}
        </>
      );
    case "hypotheses":
      return <List title="Causes considered" items={(rca?.hypotheses ?? []).map((h) => {
        const [label, cls] = HYPOTHESIS[h.status] ?? HYPOTHESIS.likely;
        return <span key={h.statement}>{h.statement} <Pill cls={cls}>{label}</Pill></span>;
      })} />;
    case "findings":
      return <List title="Findings" items={rca?.findings ?? []} />;
    case "related":
      return <List title="Related past tickets" items={(rca?.related ?? []).map((r) => `${r.name}: ${r.reason}`)} />;
    case "blind_spots":
      return <List title="What the analysis could not see" items={(rca?.blind_spots ?? []).map((s) => `${s.area.charAt(0).toUpperCase()}${s.area.slice(1)}: ${s.text}`)} />;
    case "timeline":
      if (!timeline.length) return muted("No dated events.");
      return (
        <ol aria-label="Timeline" className={`${CARD} flex flex-col px-4 py-1 text-[13px]`}>
          {timeline.map((e, i) => (
            <li key={i} className="grid grid-cols-[18rem_1fr_auto] gap-3 border-b border-slate-100 py-2 last:border-b-0">
              <span className="tabular-nums text-slate-400">{at(e.at)}</span>
              <span className="min-w-0 break-words text-slate-700">{e.event}</span>
              <span className="text-[12px] text-slate-400">{SOURCE[e.source] ?? e.source}</span>
            </li>
          ))}
        </ol>
      );
    case "fix":
      if (!fix) return muted("No fix was prepared or approved in CAIVA for this ticket.");
      return (
        <>
          <Pairs rows={[["Fix", fix.status], ["Prepared by", `${fix.prepared_by}, ${at(fix.prepared_at)}`],
            [fix.status === "rejected" ? "Rejected by" : "Approved by", fix.decided_by ? `${fix.decided_by}, ${at(fix.decided_at)}` : "Not decided"],
            ["Change ticket", fix.change_ticket], ["Audit trail", fix.audit_trail]]} />
          <List title="Steps" items={fix.steps.map((s) => `${s.number}. ${s.action}${s.host ? ` (${s.host})` : ""}: ${s.status}${by(s.done_by)}${s.finished_at ? `, ${at(s.finished_at)}` : ""}${s.simulated ? " (simulated)" : ""}`)} />
        </>
      );
    case "deliveries":
      return deliveries.length
        ? <List title="Where the root cause analysis was sent" items={deliveries.map((d) => `${at(d.sent_at)}: ${d.route} (${d.channel}), ${d.status}, ${d.trigger === "manual" ? `by ${d.sent_by}` : "automatic"}`)} />
        : muted("The root cause analysis was not sent from CAIVA.");
    case "signoff":
      return <Pairs rows={[
        ["Version", `${report.version} (${report.stage} report)`], ["Status", STATUS[report.status]],
        ["Started by", `${report.created_by}, ${at(report.created_at)}`], ["Changed by", report.editors.join(", ")],
        ["Submitted for review by", report.submitted_by ? `${report.submitted_by}, ${at(report.submitted_at)}` : null],
        ["Approved by", report.approved_by ? `${report.approved_by}, ${at(report.approved_at)}` : "Not approved"],
        [report.approved_by ? "Approval comment" : "Review comment", report.review_comment],
        ["Facts read from CAIVA", at(report.facts.read_at)],
        ["Document fingerprint (sha256)", report.approved_digest ? <code className="break-all text-[12px]">{report.approved_digest}</code> : null],
      ]} />;
    default:
      return null;
  }
}

// ── field editor ────────────────────────────────────────────────────────────
const INPUT = "w-full rounded-[9px] border border-[#E2E5EC] bg-white px-3 py-2 text-[13px] text-[#0F172A] outline-none focus:border-[#005B96] focus:ring-2 focus:ring-[#005B96]/15";
const ACTION_STATUSES: PreventiveAction["status"][] = ["open", "in progress", "done"];
const EMPTY_ACTION: PreventiveAction = { action: "", owner: "", due: "", status: "open" };
const money = (v: number, unit: string) => `${unit} ${v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`.trim();

function ActionsTable({ actions, onChange }: { actions: PreventiveAction[]; onChange?: (next: PreventiveAction[]) => void }) {
  const change = (n: number, part: Partial<PreventiveAction>) => onChange?.(actions.map((a, i) => (i === n ? { ...a, ...part } : a)));
  return (
    <div className="flex flex-col gap-2">
      <table className="w-full text-[13px]">
        <thead>
          <tr className="text-left text-[12px] text-slate-400">
            <th className="py-1 pr-2 font-medium">Action</th><th className="w-44 py-1 pr-2 font-medium">Owner</th>
            <th className="w-36 py-1 pr-2 font-medium">Due</th><th className="w-32 py-1 pr-2 font-medium">Status</th>{onChange && <th className="w-16" />}
          </tr>
        </thead>
        <tbody>
          {actions.map((a, n) => onChange ? (
            <tr key={n}>
              <td className="py-1 pr-2"><input className={INPUT} aria-label={`Action ${n + 1}`} value={a.action} onChange={(e) => change(n, { action: e.target.value })} /></td>
              <td className="py-1 pr-2"><input className={INPUT} aria-label={`Owner of action ${n + 1}`} value={a.owner} onChange={(e) => change(n, { owner: e.target.value })} /></td>
              <td className="py-1 pr-2"><input className={INPUT} type="date" aria-label={`Due date of action ${n + 1}`} value={a.due} onChange={(e) => change(n, { due: e.target.value })} /></td>
              <td className="py-1 pr-2">
                <select className={INPUT} aria-label={`Status of action ${n + 1}`} value={a.status} onChange={(e) => change(n, { status: e.target.value as PreventiveAction["status"] })}>
                  {ACTION_STATUSES.map((s) => <option key={s}>{s}</option>)}
                </select>
              </td>
              <td className="py-1"><Btn variant="subtle" onClick={() => onChange(actions.filter((_, i) => i !== n))}>Remove</Btn></td>
            </tr>
          ) : (
            <tr key={n} className="border-t border-slate-100">
              <td className="py-1.5 pr-2">{a.action}</td><td className="py-1.5 pr-2">{a.owner || "—"}</td>
              <td className="py-1.5 pr-2 tabular-nums">{a.due || "—"}</td><td className="py-1.5 pr-2">{humanize(a.status)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {onChange && <div><Btn onClick={() => onChange([...actions, { ...EMPTY_ACTION }])}>Add action</Btn></div>}
    </div>
  );
}

/** The value as the export prints it, for whoever only reads the report. */
function Shown({ field, value }: { field: TemplateField; value: FieldValue | undefined }) {
  const tz = useWorkspaceTimeZone();
  if (value === undefined || value === null || value === "" || (Array.isArray(value) && !value.length)) return <p className="text-[13px] italic text-slate-400">Not provided</p>;
  if (field.kind === "actions") return <ActionsTable actions={value as PreventiveAction[]} />;
  const text = field.kind === "money" ? money(value as number, field.unit)
    : field.kind === "number" ? `${(value as number).toLocaleString("en-US")} ${field.unit}`.trim()
    : field.kind === "datetime" ? utc(value as string, tz)
    : field.kind === "multi" ? (value as string[]).join(", ")
    : String(value);
  return <p className="whitespace-pre-line text-[13px] text-slate-700">{text}</p>;
}

function FieldInput({ field, value, onChange }: { field: TemplateField; value: FieldValue | undefined; onChange: (v: FieldValue | null) => void }) {
  const id = `report-field-${field.key}`;
  const text = (e: ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) => onChange(e.target.value);
  switch (field.kind) {
    case "long":
      return <textarea id={id} className={INPUT} rows={5} value={(value as string) ?? ""} onChange={text} />;
    case "number":
    case "money":
      return (
        <div className="flex max-w-xs items-center gap-2">
          <input id={id} className={INPUT} type="number" min={0} step={field.kind === "money" ? "0.01" : "1"}
            value={value === undefined || value === null ? "" : String(value)} onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))} />
          {field.unit && <span className="text-[13px] text-slate-400">{field.unit}</span>}
        </div>
      );
    case "date":
      return <input id={id} className={`${INPUT} max-w-xs`} type="date" value={(value as string) ?? ""} onChange={text} />;
    case "datetime":
      return (
        <div className="flex max-w-sm items-center gap-2">
          <input id={id} className={INPUT} type="datetime-local" value={toLocalInput(value as string)} onChange={(e) => onChange(fromLocalInput(e.target.value))} />
          <span className="text-[13px] text-slate-400">UTC</span>
        </div>
      );
    case "choice":
      return (
        <select id={id} className={`${INPUT} max-w-md`} value={(value as string) ?? ""} onChange={text}>
          <option value="">Choose…</option>
          {field.choices.map((c) => <option key={c}>{c}</option>)}
        </select>
      );
    case "multi": {
      const chosen = (value as string[]) ?? [];
      return (
        <fieldset id={id} className="flex flex-wrap gap-x-4 gap-y-1.5" aria-label={field.label}>
          {field.choices.map((c) => (
            <label key={c} className="flex items-center gap-1.5 text-[13px] text-slate-700">
              <input type="checkbox" checked={chosen.includes(c)} onChange={(e) => onChange(e.target.checked ? [...chosen, c] : chosen.filter((x) => x !== c))} />{c}
            </label>
          ))}
        </fieldset>
      );
    }
    case "actions":
      return <ActionsTable actions={(value as PreventiveAction[]) ?? []} onChange={onChange} />;
    default:
      return <input id={id} className={INPUT} value={(value as string) ?? ""} onChange={text} />;
  }
}

/** Who wrote the field: a person, the AI (until someone accepts or edits it), or the AI and then a person. */
function Origin({ stored, editable, busy, onAccept }: { stored?: StoredField; editable: boolean; busy: boolean; onAccept: () => void }) {
  if (!stored) return null;
  if (stored.origin === "ai") {
    return (
      <span className="flex items-center gap-2">
        <Pill cls={TONE.violet}><Sparkles size={11} /> AI draft, not reviewed</Pill>
        {editable && <Btn variant="subtle" disabled={busy} onClick={onAccept}>Accept</Btn>}
      </span>
    );
  }
  if (stored.origin === "accepted") return <span className="text-[12px] text-slate-400">AI draft, accepted by {stored.accepted_by}</span>;
  return <span className="text-[12px] text-slate-400">by {stored.by}</span>;
}

export function FieldEditor({ field, stored, value, stage, editable, dirty, busy, onChange, onAccept }: {
  field: TemplateField; stored?: StoredField; value: FieldValue | undefined; stage: ReportStage;
  editable: boolean; dirty: boolean; busy: boolean; onChange: (v: FieldValue | null) => void; onAccept: () => void;
}) {
  const required = field.required.includes(stage);
  return (
    <div className={`${CARD} flex flex-col gap-1.5 px-4 py-3`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <label htmlFor={`report-field-${field.key}`} className="text-[13px] font-medium text-slate-700">
          {field.label}
          {required && <span className="text-amber-700" title={`Required for the ${stage} report`}> *</span>}
          {dirty && <span className="ml-2 text-[12px] font-normal text-amber-800">unsaved</span>}
        </label>
        <Origin stored={stored} editable={editable} busy={busy} onAccept={onAccept} />
      </div>
      {field.help && editable && <p className="text-[12px] text-slate-400">{field.help}</p>}
      {editable ? <FieldInput field={field} value={value} onChange={onChange} /> : <Shown field={field} value={value} />}
    </div>
  );
}
