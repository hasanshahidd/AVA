"use client";

/** The incident report for management or a regulator (port of Avacom incident-report ui/incident-report.tsx,
 *  model/useIncidentReport.ts, lib/export.ts): start it from a template, complete or AI-draft its fields, submit,
 *  have a second person approve it, export it for print/PDF and Word. Every change names the revision it was made
 *  on, so a change by someone else meanwhile is refused instead of written over. Writing takes
 *  helpdesk:tickets:edit; approving or returning takes helpdesk:processes:manage. */
import { useMemo, useState } from "react";
import { FileText, Sparkles } from "lucide-react";
import { apiClient } from "@/lib/api";
import { Btn, FormError, Input, Select, hdCall } from "../../_admin";
import { useHd } from "../../_ui";
import type { FieldValue, IncidentReportAnswer, ReportStage, ReportVersion } from "./_rca_report_types";
import { Block, CARD, Callout, Pill, TONE, rcaBase } from "./_rca_parts";
import { FieldEditor, Facts, dueBy, utc } from "./_rca_report_fields";
import { useWorkspaceTimeZone } from "../../../reports/TimeZoneSetting";

const STATUS: Record<string, [string, string]> = { draft: ["Draft", TONE.gray], in_review: ["In review", TONE.amber], approved: ["Approved", TONE.green] };
const PRINT_FRAME_LIFETIME_MS = 60_000;
const httpUrl = (u?: string) => (u && /^https?:\/\//i.test(u) ? u : null);

type Act = (name: string, method: "post" | "patch", path: string, body: unknown) => Promise<boolean>;

function downloadBlob(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), PRINT_FRAME_LIFETIME_MS);
}
/** Prints the server's page from a hidden frame; the sandbox has no allow-scripts, so nothing in it runs. */
function printHtml(html: string) {
  const frame = document.createElement("iframe");
  frame.setAttribute("aria-hidden", "true");
  frame.setAttribute("sandbox", "allow-modals allow-same-origin");
  Object.assign(frame.style, { position: "fixed", right: "0", bottom: "0", width: "0", height: "0", border: "0" });
  frame.srcdoc = html;
  frame.onload = () => { frame.contentWindow?.focus(); frame.contentWindow?.print(); setTimeout(() => frame.remove(), PRINT_FRAME_LIFETIME_MS); };
  document.body.appendChild(frame);
}

function StartControls({ answer, report, busy, onStart }: {
  answer: IncidentReportAnswer; report: ReportVersion | null; busy: boolean; onStart: (template: string, stage: ReportStage) => void;
}) {
  const [template, setTemplate] = useState(report?.template ?? answer.templates[0]?.key ?? "pir");
  const [stage, setStage] = useState<ReportStage>(report ? "final" : "initial");
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Select className="!w-auto" aria-label="Template" value={template} onChange={(e) => setTemplate(e.target.value)}>
        {answer.templates.map((t) => <option key={t.key} value={t.key}>{t.name}</option>)}
      </Select>
      <Select className="!w-auto" aria-label="Stage" value={stage} onChange={(e) => setStage(e.target.value as ReportStage)}>
        <option value="initial">Initial report</option><option value="final">Final report</option>
      </Select>
      <Btn variant="primary" icon={<FileText size={14} />} disabled={busy} onClick={() => onStart(template, stage)}>
        {report ? `Start version ${report.version + 1}` : "Generate incident report"}
      </Btn>
    </div>
  );
}

function Exports({ name, report, onError }: { name: string; report: ReportVersion; onError: (m: string) => void }) {
  const [working, setWorking] = useState(false);
  const run = async (format: "html" | "docx") => {
    setWorking(true);
    try {
      const path = `${rcaBase(name)}/report/${report.version}/export`;
      if (format === "docx") {
        const res = await apiClient.get(path, { params: { format }, responseType: "blob" });
        downloadBlob(res.data as Blob, `incident-report-${name}-v${report.version}-${report.status}.docx`);
      } else {
        const res = await apiClient.get(path, { params: { format }, responseType: "text" });
        printHtml(String(res.data ?? ""));
      }
    } catch { onError("Could not export the report."); } finally { setWorking(false); }
  };
  return (
    <div className="flex gap-2">
      <Btn disabled={working} onClick={() => run("html")}>Print or save as PDF</Btn>
      <Btn disabled={working} onClick={() => run("docx")}>Word (.docx)</Btn>
    </div>
  );
}

function Decision({ report, me, busy, onApprove, onReturn }: {
  report: ReportVersion; me: string; busy: boolean; onApprove: (c: string) => void; onReturn: (c: string) => void;
}) {
  const tz = useWorkspaceTimeZone();
  const [comment, setComment] = useState("");
  const blocked = report.four_eyes && !!me && report.authors.some((a) => a.toLowerCase() === me);
  return (
    <div className={`${CARD} flex flex-col gap-2 p-4`} aria-label="Review">
      <p className="text-[13px] text-slate-500">
        Submitted by {report.submitted_by} on {utc(report.submitted_at, tz)}. Approving signs this version off as it is shown here; it can no longer change.
        {report.four_eyes ? ` Someone other than ${report.authors.join(", ")} must approve.` : " Four eyes is not enforced on this server."}
      </p>
      {blocked && <p className="text-[13px] font-medium text-amber-800">You wrote or changed this version: another manager approves it.</p>}
      <div className="flex flex-wrap gap-2">
        <Input className="min-w-[16rem] flex-1" aria-label="Review comment" placeholder="Comment" value={comment} onChange={(e) => setComment(e.target.value)} />
        <Btn variant="primary" disabled={busy || blocked} onClick={() => onApprove(comment)}>Approve</Btn>
        <Btn disabled={busy} onClick={() => onReturn(comment)}>Return to its authors</Btn>
      </div>
    </div>
  );
}

function ReportView({ name, answer, report, latest, act, busyName, canEdit, canDecide, me, onError }: {
  name: string; answer: IncidentReportAnswer; report: ReportVersion; latest: boolean; act: Act; busyName: string | null;
  canEdit: boolean; canDecide: boolean; me: string; onError: (m: string) => void;
}) {
  const tz = useWorkspaceTimeZone();
  const template = answer.templates.find((t) => t.key === report.template);
  // what the person typed and has not saved, and the revision it was typed on: held when a save is refused
  const [edits, setEdits] = useState<Record<string, FieldValue | null>>({});
  const [base, setBase] = useState<number | null>(null);
  const at = `${rcaBase(name)}/report/${report.version}`;
  const discard = () => { setEdits({}); setBase(null); };
  const save = async (stage?: ReportStage, revision: number = base ?? report.revision) => {
    if (await act("save", "patch", at, { revision, fields: edits, ...(stage ? { stage } : {}) })) discard();
  };
  const change = (key: string, value: FieldValue | null) => { setBase((c) => c ?? report.revision); setEdits((c) => ({ ...c, [key]: value })); };
  const editable = latest && canEdit && report.status === "draft";
  const dirty = Object.keys(edits).length;
  const conflict = dirty > 0 && base !== null && base !== report.revision;
  const busy = busyName !== null;
  const labels = useMemo(() => new Map(template?.sections.flatMap((s) => s.fields.map((f) => [f.key, f.label] as [string, string])) ?? []), [template]);
  if (!template) return <Callout tone="red" title={`Unknown report template ${report.template}`} />;
  const [statusText, statusCls] = STATUS[report.status] ?? [report.status, TONE.gray];
  const due = dueBy(template, report);
  const guidance = template.guidance[report.stage];
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="min-w-0">
          <h3 className="text-[16px] font-semibold text-slate-800">{template.name}<span className="block text-[13px] font-normal text-slate-400">Version {report.version} · {report.stage} report</span></h3>
          <p className="mt-1 flex flex-wrap items-center gap-2 text-[12.5px] text-slate-500">
            <Pill cls={statusCls}>{statusText}</Pill>
            Started by {report.created_by} on {utc(report.created_at, tz)}{report.approved_by ? `; approved by ${report.approved_by} on ${utc(report.approved_at, tz)}` : ""}.
          </p>
        </div>
        <Exports name={name} report={report} onError={onError} />
      </div>

      {(guidance || due) && (
        <div className={`${CARD} px-4 py-3 text-[13px]`}>
          {guidance && <p className="text-slate-500">{guidance}</p>}
          {due && report.status !== "approved" && (
            <p className="mt-1.5 font-medium text-slate-700">{due.hours} hours from the first alert: {utc(due.at, tz)}. <span className="font-normal text-slate-400">({due.basis}; a reminder, not a ruling on when the clock starts.)</span></p>
          )}
        </div>
      )}
      {report.status === "draft" && report.review_comment && <Callout title="Returned by the reviewer">{report.review_comment}</Callout>}
      {editable && (report.missing.length > 0 || report.unreviewed.length > 0) && (
        <Callout tone="blue" title="Before it can be submitted">
          {report.missing.length > 0 && <span className="block">Fill in: {report.missing.map((k) => labels.get(k) ?? k).join(", ")}.</span>}
          {report.unreviewed.length > 0 && <span className="block">Edit or accept the AI&apos;s text: {report.unreviewed.map((k) => labels.get(k) ?? k).join(", ")}.</span>}
        </Callout>
      )}
      {editable && conflict && (
        <Callout title="Someone changed this draft while you were typing">
          <span className="block">Your changes are still in the fields. Read what changed, then save yours over it or discard them.</span>
          <span className="mt-2 flex gap-2">
            <Btn variant="primary" disabled={busy} onClick={() => save(undefined, report.revision)}>Save mine over it</Btn>
            <Btn disabled={busy} onClick={discard}>Discard my changes</Btn>
          </span>
        </Callout>
      )}
      {editable && (
        <div className={`${CARD} sticky top-0 z-10 flex flex-wrap items-center gap-2 p-3 shadow-sm`} aria-label="Report actions">
          <Select className="!w-auto" aria-label="Stage of this version" value={report.stage} disabled={busy} onChange={(e) => save(e.target.value as ReportStage)}>
            <option value="initial">Initial report</option><option value="final">Final report</option>
          </Select>
          {answer.ai_available && (
            <Btn icon={<Sparkles size={14} />} busy={busyName === "draft"} disabled={busy || dirty > 0}
              title={dirty ? "Save your changes first" : "Drafts the narrative sections no person wrote, from the masked facts"}
              onClick={() => act("draft", "post", `${at}/draft`, { revision: report.revision })}>Draft with AI</Btn>
          )}
          <Btn disabled={busy || dirty > 0} onClick={() => act("facts", "post", `${at}/facts`, { revision: report.revision })}>Read the facts again</Btn>
          <span className="flex-1" />
          {dirty > 0 && <span className="text-[12px] text-amber-800">{dirty} unsaved change{dirty === 1 ? "" : "s"}</span>}
          <Btn disabled={busy || dirty === 0 || conflict} onClick={() => save()}>Save</Btn>
          <Btn variant="primary" disabled={busy || dirty > 0 || report.missing.length > 0 || report.unreviewed.length > 0}
            onClick={() => act("submit", "post", `${at}/submit`, { revision: report.revision })}>Submit for review</Btn>
        </div>
      )}
      {latest && canDecide && report.status === "in_review" && (
        <Decision report={report} me={me} busy={busy}
          onApprove={(c) => act("approve", "post", `${at}/approve`, { revision: report.revision, comment: c || null })}
          onReturn={(c) => act("return", "post", `${at}/return`, { comment: c || null })} />
      )}
      {!canEdit && <p className="text-[13px] text-slate-400">Read only: agents with edit rights complete the report and managers approve it.</p>}

      {template.sections.map((s) => (
        <Block key={s.key} title={s.title} intro={s.intro || undefined}>
          {s.facts.map((b) => <Facts key={b} block={b} report={report} />)}
          {s.fields.map((f) => (
            <FieldEditor key={f.key} field={f} stored={report.fields[f.key]} stage={report.stage}
              value={f.key in edits ? (edits[f.key] ?? undefined) : report.fields[f.key]?.value}
              editable={editable} dirty={f.key in edits} busy={busy || f.key in edits}
              onChange={(v) => change(f.key, v)} onAccept={() => act("accept", "post", `${at}/accept`, { revision: report.revision, keys: [f.key] })} />
          ))}
        </Block>
      ))}

      <footer className="flex flex-col gap-1 text-[11.5px] text-slate-400">
        <p>{template.disclaimer}</p>
        {template.sources.length > 0 && (
          <p>Sources:{" "}
            {template.sources.map((src, i) => {
              const href = httpUrl(src.url);
              return <span key={src.url}>{i > 0 && "; "}{href ? <a className="underline" href={href} target="_blank" rel="noreferrer noopener">{src.title}</a> : src.title}</span>;
            })}
          </p>
        )}
      </footer>
    </div>
  );
}

export function IncidentReport({ name, canEdit, canDecide }: { name: string; canEdit: boolean; canDecide: boolean }) {
  const base = `${rcaBase(name)}/report`;
  const { data: answer, error, reload } = useHd<IncidentReportAnswer>(base);
  const { data: meData } = useHd<any>("/auth/me");
  const me = (meData?.user?.email || "").toLowerCase();
  const [shown, setShown] = useState<number | null>(null);
  const latestVersion = answer?.latest?.version ?? null;
  const olderPath = shown !== null && shown !== latestVersion ? `${base}/${shown}` : null;
  const [older, setOlder] = useState<ReportVersion | null>(null);
  const [busyName, setBusyName] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [okMsg, setOkMsg] = useState<string | null>(null);

  const act: Act = async (label, method, path, body) => {
    setBusyName(label); setErr(null); setOkMsg(null);
    const r = await hdCall(method, path, body);
    setBusyName(null);
    if (!r.ok) setErr(r.error || "Something went wrong.");
    else if (label === "draft") setOkMsg("Drafted: read each section, then edit or accept it.");
    else if (label === "submit") setOkMsg("Submitted for review.");
    reload();
    return r.ok;
  };
  const showVersion = async (v: number) => {
    setShown(v); setOlder(null);
    if (v === latestVersion) return;
    try { setOlder((await apiClient.get(`${base}/${v}`)).data as ReportVersion); } catch { setErr("Could not load that version."); }
  };

  let body: React.ReactNode;
  if (error) body = <Callout tone="red" title="Could not load the incident report" />;
  else if (!answer) body = <p className="text-[13px] text-slate-400">Loading the incident report…</p>;
  else if (!answer.latest) {
    body = (
      <div className={`${CARD} flex flex-col items-start gap-3 p-4`}>
        <p className="text-[13px] text-slate-500">
          {canEdit
            ? "Draft the ticket's report for management or a regulator from what CAIVA knows: its times, the root cause analysis and the approved fix. People complete it, a second manager approves it, and it exports for print, PDF and Word."
            : "The ticket's incident report shows here once an agent starts it."}
        </p>
        {canEdit && <StartControls answer={answer} report={null} busy={busyName !== null} onStart={(template, stage) => act("start", "post", base, { template, stage })} />}
      </div>
    );
  } else {
    const latest = answer.latest;
    const viewing = olderPath ? older : latest;
    body = (
      <div className="flex flex-col gap-4">
        {answer.versions.length > 1 && (
          <nav aria-label="Versions" className="flex flex-wrap items-center gap-2 text-[13px]">
            <span className="text-slate-400">Versions:</span>
            {answer.versions.map((v) => (
              <Btn key={v.version} variant={v.version === (viewing?.version ?? latest.version) ? "primary" : "ghost"} onClick={() => showVersion(v.version)}>
                {`${v.version} · ${v.stage} · ${(STATUS[v.status]?.[0] ?? v.status).toLowerCase()}`}
              </Btn>
            ))}
          </nav>
        )}
        {latest.status === "approved" && canEdit && !olderPath && (
          <div className={`${CARD} flex flex-wrap items-center justify-between gap-3 p-3`}>
            <p className="text-[13px] text-slate-500">Version {latest.version} is approved and can no longer change. A later version starts from it, with the facts read again.</p>
            <StartControls answer={answer} report={latest} busy={busyName !== null} onStart={(template, stage) => act("start", "post", base, { template, stage })} />
          </div>
        )}
        {viewing
          ? <ReportView key={viewing.version} name={name} answer={answer} report={viewing} latest={viewing.version === latest.version}
              act={act} busyName={busyName} canEdit={canEdit} canDecide={canDecide} me={me} onError={setErr} />
          : <p className="text-[13px] text-slate-400">Loading version {shown}…</p>}
      </div>
    );
  }
  return (
    <Block title="Incident report">
      <FormError msg={err} />
      {okMsg && <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-[12.5px] text-emerald-700">{okMsg}</div>}
      {body}
    </Block>
  );
}
