"use client";

/**
 * Problem process panel — root-cause / workaround / resolution editing, the
 * known-error flag, and incident linking. "Fill with AI" suggests the symptom, workaround, impact and urgency
 * from the ticket; "Run root-cause analysis" saves, then opens the ticket's RCA tab and starts a run. The conversation lives on the shared
 * ticket detail; this panel owns only the ITIL problem-management fields.
 *   PUT  /helpdesk/problems/{id}            symptom / root_cause / workaround / problem_resolution / impact / urgency
 *   POST /helpdesk/problems/{id}/known-error  {known_error:bool}
 *   POST /helpdesk/problems/{id}/link-incident   {incident_id:int}
 *   POST /helpdesk/problems/{id}/unlink-incident {incident_id:int}
 *   GET|POST /helpdesk/problems/{id}/known-issue[/publish|/unpublish]  r18: the known error on the portal (KB authors)
 */
import { useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Globe, Link2, Sparkles, Unlink } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { useHd } from "../_ui";
import { RichEditor } from "@/components/editor/RichEditor";
import { toEditorHtml } from "@/components/editor/content";
import { Modal, Field, Textarea, Select, Btn, Toggle, FormError, hdCall } from "../_admin";
import { AiSuggest } from "../_ai_assist";

const LEVEL_OPTIONS = ["", "low", "medium", "high"].map((l) => (
  <option key={l} value={l}>{l ? l[0].toUpperCase() + l.slice(1) : "— Select —"}</option>
));

/** linked_incident_ids is a JSON string ("[12,15]") or an array — tolerate both. */
export function linkedIds(v: unknown): number[] {
  if (Array.isArray(v)) return v.map(Number).filter((n) => !Number.isNaN(n));
  if (typeof v === "string" && v.trim()) {
    try {
      const a = JSON.parse(v);
      return Array.isArray(a) ? a.map(Number).filter((n) => !Number.isNaN(n)) : [];
    } catch {
      return [];
    }
  }
  return [];
}

export function ProblemPanel({ problem, onClose, onChanged }: { problem: any; onClose: () => void; onChanged: () => void }) {
  const incidents = useHd<{ tickets: any[] }>("/helpdesk/incidents");
  const [symptom, setSymptom] = useState(problem.symptom || "");
  const [impact, setImpact] = useState(problem.impact || "");
  const [urgency, setUrgency] = useState(problem.urgency || "");
  const [rootCause, setRootCause] = useState(problem.root_cause || "");
  const [workaround, setWorkaround] = useState(problem.workaround || "");
  const [resolution, setResolution] = useState(problem.problem_resolution || "");
  const [knownError, setKnownError] = useState(Boolean(problem.known_error));
  const [linked, setLinked] = useState<number[]>(linkedIds(problem.linked_incident_ids));
  const [pick, setPick] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [aiOpen, setAiOpen] = useState(false);
  const router = useRouter();
  const canRun = usePermissions().hasPermission("helpdesk:tickets:edit");

  // Reverse surface (Batch 4 linkage A): the change(s) raised from this problem,
  // read from the ticket detail's `related` block.
  const detail = useHd<any>(`/helpdesk/tickets/${encodeURIComponent(problem.name)}`);
  const relatedChanges: any[] = detail.data?.related?.changes || [];

  const id = encodeURIComponent(problem.name);
  const incList = incidents.data?.tickets || [];
  const byId = useMemo(() => {
    const m = new Map<number, any>();
    for (const t of incList) m.set(Number(t.name), t);
    return m;
  }, [incList]);
  const linkable = incList.filter((t) => !linked.includes(Number(t.name)));

  const persist = async (): Promise<boolean> => {
    setBusy(true); setErr(null);
    const upd = await hdCall("put", `/helpdesk/problems/${id}`, {
      symptom: symptom.trim() || null,
      impact: impact || null,
      urgency: urgency || null,
      root_cause: rootCause.trim() || null,
      workaround: workaround.trim() || null,
      problem_resolution: resolution.trim() || null,
    });
    if (!upd.ok) { setBusy(false); setErr(upd.error || "Could not save."); return false; }
    if (Boolean(problem.known_error) !== knownError) {
      const ke = await hdCall("post", `/helpdesk/problems/${id}/known-error`, { known_error: knownError });
      if (!ke.ok) { setBusy(false); setErr(ke.error || "Saved, but the known-error flag didn't update."); return false; }
    }
    setBusy(false);
    return true;
  };
  const save = async () => { if (await persist()) onChanged(); };
  // the RCA runs on the ticket page (its RCA tab reads ?run=1 once); save first so nothing typed here is lost
  const runRca = async () => { if (await persist()) { onChanged(); router.push(`/helpdesk/tickets/${id}?tab=rca&run=1`); } };

  const link = async () => {
    const incident_id = Number(pick);
    if (!incident_id) return;
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/problems/${id}/link-incident`, { incident_id });
    setBusy(false);
    if (!r.ok) { setErr(r.error || "Could not link that incident."); return; }
    setLinked((l) => [...l, incident_id]);
    setPick("");
  };

  const unlink = async (incident_id: number) => {
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/problems/${id}/unlink-incident`, { incident_id });
    setBusy(false);
    if (!r.ok) { setErr(r.error || "Could not unlink that incident."); return; }
    setLinked((l) => l.filter((x) => x !== incident_id));
  };

  return (
    <Modal
      open
      onClose={() => { if (!busy) onClose(); }}
      title={`Problem #${problem.name}`}
      subtitle={problem.subject || undefined}
      wide
      footer={
        <>
          <Btn variant="ghost" onClick={onClose} disabled={busy}>Close</Btn>
          {canRun && <Btn variant="ghost" icon={<Sparkles size={14} className="text-[#005B96]" />} onClick={runRca} disabled={busy}
            title="Saves this form, then finds the root cause from the evidence on the ticket's RCA tab">Save and run root-cause analysis</Btn>}
          <Btn variant="primary" onClick={save} busy={busy}>Save</Btn>
        </>
      }
    >
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <div className="rounded-[9px] border border-[#005B96]/15 bg-[#F5F9FC] px-3 py-2.5">
          <div className="flex items-center gap-2">
            <Sparkles size={14} className="shrink-0 text-[#005B96]" />
            <p className="m-0 flex-1 text-[12px] text-[#334155]">
              <b>Fill with AI</b> suggests the symptom, workaround, impact and urgency from this ticket. The root cause comes from the root-cause analysis.
            </p>
            <Btn variant={aiOpen ? "subtle" : "ghost"} icon={<Sparkles size={14} />} onClick={() => setAiOpen((v) => !v)}>{aiOpen ? "Hide" : "Fill with AI"}</Btn>
          </div>
          {aiOpen && (
            <div className="mt-2">
              <AiSuggest form="problem" ticket={problem.name} text={{ subject: problem.subject, description: problem.description, symptom, root_cause: rootCause }} fields={{ impact: [impact, setImpact], urgency: [urgency, setUrgency], symptom: [symptom, (v: string) => setSymptom(toEditorHtml(String(v ?? ""), "markdown"))], workaround: [workaround, (v: string) => setWorkaround(toEditorHtml(String(v ?? ""), "markdown"))] }} />
            </div>
          )}
        </div>
        <div className="flex items-center justify-between rounded-[9px] border border-[#E2E5EC] bg-[#F9FAFC] px-3 py-2.5">
          <div>
            <p className="m-0 text-[12.5px] font-semibold text-[#0F172A]">Known error</p>
            <p className="m-0 text-[11px] text-[#64748B]">Root cause understood, workaround available.</p>
          </div>
          <Toggle checked={knownError} onChange={setKnownError} />
        </div>
        <KnownIssuePortal id={id} unsaved={Boolean(problem.known_error) !== knownError || (problem.workaround || "") !== workaround} />

        <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
          <Field label="Impact" hint="Priority is re-derived from impact × urgency.">
            <Select value={impact} onChange={(e) => setImpact(e.target.value)}>{LEVEL_OPTIONS}</Select>
          </Field>
          <Field label="Urgency">
            <Select value={urgency} onChange={(e) => setUrgency(e.target.value)}>{LEVEL_OPTIONS}</Select>
          </Field>
        </div>

        <Field label="Symptom"><RichEditor value={symptom} onChange={setSymptom} minHeight={100} placeholder="What users observe — errors, behaviour, affected services." /></Field>
        <Field label="Root cause"><RichEditor value={rootCause} onChange={setRootCause} minHeight={100} placeholder="What is actually causing this?" /></Field>
        <Field label="Workaround"><RichEditor value={workaround} onChange={setWorkaround} minHeight={100} placeholder="Temporary mitigation while the fix is pending." /></Field>
        <Field label="Resolution"><RichEditor value={resolution} onChange={setResolution} minHeight={100} placeholder="Permanent fix / RCA outcome." /></Field>

        <div>
          <p className="mb-1 text-[11.5px] font-semibold text-[#475569]">Linked incidents</p>
          {linked.length === 0 ? (
            <p className="m-0 mb-2 text-[12px] text-[#94A3B8]">No incidents linked yet.</p>
          ) : (
            <ul className="m-0 mb-2 flex list-none flex-col gap-1 p-0">
              {linked.map((lid) => {
                const t = byId.get(lid);
                return (
                  <li key={lid} className="flex items-center gap-2 rounded-[9px] border border-[#E2E5EC] bg-white px-2.5 py-1.5 text-[12.5px]">
                    <Link href={`/helpdesk/tickets/${lid}`} className="font-mono text-[11px] text-[#005B96]">#{lid}</Link>
                    <span className="min-w-0 flex-1 truncate text-[#334155]">{t?.subject || "(incident)"}</span>
                    <button onClick={() => unlink(lid)} disabled={busy} className="inline-flex items-center gap-1 text-[11.5px] font-semibold text-rose-600 hover:text-rose-700 disabled:opacity-50">
                      <Unlink size={13} /> Unlink
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
          <div className="flex items-center gap-2">
            <Select value={pick} onChange={(e) => setPick(e.target.value)} className="flex-1">
              <option value="">— Select an incident —</option>
              {linkable.map((t) => (
                <option key={t.name} value={t.name}>#{t.name} · {t.subject || "(no subject)"}</option>
              ))}
            </Select>
            <Btn variant="ghost" icon={<Link2 size={14} />} onClick={link} disabled={busy || !pick}>Link</Btn>
          </div>
        </div>

        {relatedChanges.length > 0 && (
          <div>
            <p className="mb-1 text-[11.5px] font-semibold text-[#475569]">Changes raised from this problem</p>
            <ul className="m-0 flex list-none flex-col gap-1 p-0">
              {relatedChanges.map((c) => (
                <li key={c.name} className="flex items-center gap-2 rounded-[9px] border border-[#E2E5EC] bg-white px-2.5 py-1.5 text-[12.5px]">
                  <Link href={`/helpdesk/tickets/${c.name}`} className="font-mono text-[11px] text-[#005B96]">#{c.name}</Link>
                  <span className="min-w-0 flex-1 truncate text-[#334155]">{c.subject || "(change)"}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </Modal>
  );
}

type KnownIssueState = { published: boolean; on_portal: boolean; published_by?: string | null; published_at?: string | null; blocker?: string | null };

/** r18: publish this known error to the requester portal as a "Known issue" (title, service, workaround and last
 *  update only). One KB author's approval, as for portal articles; it leaves the portal when the problem ends. */
function KnownIssuePortal({ id, unsaved }: { id: string; unsaved: boolean }) {
  const canPublish = usePermissions().hasPermission("helpdesk:kb:author");
  const { data, reload } = useHd<KnownIssueState>(`/helpdesk/problems/${id}/known-issue`);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  if (!data) return null;
  const act = async (verb: "publish" | "unpublish") => {
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/problems/${id}/known-issue/${verb}`);
    setBusy(false);
    if (r.ok) reload(); else setErr(r.error || "Couldn't change it.");
  };
  const line = data.on_portal ? `On the portal as a known issue${data.published_by ? `, approved by ${data.published_by}` : ""}.`
    : data.published ? `Approved for the portal, but hidden: ${data.blocker}` : data.blocker || "Not on the portal.";
  return (
    <div className="flex items-center justify-between gap-3 rounded-[9px] border border-[#E2E5EC] bg-[#F9FAFC] px-3 py-2.5">
      <div className="min-w-0">
        <p className="m-0 inline-flex items-center gap-1.5 text-[12.5px] font-semibold text-[#0F172A]"><Globe size={13} /> Known issue on the portal</p>
        <p className="m-0 text-[11px] text-[#64748B]">{unsaved ? "Save your changes first." : line}</p>
        {err && <p className="m-0 text-[11px] text-rose-700">{err}</p>}
      </div>
      {canPublish && (data.published
        ? <Btn onClick={() => act("unpublish")} busy={busy}>Take off the portal</Btn>
        : <Btn variant="primary" onClick={() => act("publish")} busy={busy} disabled={unsaved || !!data.blocker}
            title="Requesters see the title, affected service, workaround and last update; nothing else">Publish to portal</Btn>)}
    </div>
  );
}
