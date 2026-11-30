"use client";

/**
 * Settings → Portal → Announcements (r15): the banners on the requester portal home.
 *   GET    /helpdesk/announcements       every announcement with its state (scheduled / active / ended)
 *   POST   /helpdesk/announcements       create        PUT/DELETE /helpdesk/announcements/{id}
 * The open record is in the URL (?open=<id> / ?open=new), so Back closes the dialog and stays on the tab.
 */
import { useState } from "react";
import { Megaphone, Pencil } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { RichView } from "@/components/editor/RichView";
import { RichEditor } from "@/components/editor/RichEditor";
import { useOpenRecord } from "@/lib/useQueryParam";
import { ErrorBanner, Loading, Table, useHd } from "../_ui";
import { Btn, Field, FormError, Input, Modal, NewBtn, Section, Select, hdCall, useConfirmDelete } from "../_admin";
import { EmptyCta } from "../_kit";
import { HowThisWorks } from "../_how";
import { fromLocalInput, fmtLocal, toLocalInput, windowError } from "../_datetime";
import { SEVERITY_LABEL, SEVERITY_STYLE, type Severity } from "../portal/_announcement_style";

type Row = {
  id: number; title: string; body: string; severity: Severity; starts_at: string; ends_at: string;
  state: "scheduled" | "active" | "ended"; department_id: number | null; audience: string;
};
const STATE: Record<Row["state"], [string, string]> = {
  active: ["Showing now", "bg-emerald-50 text-emerald-700 border-emerald-200"],
  scheduled: ["Scheduled", "bg-sky-50 text-sky-700 border-sky-200"],
  ended: ["Ended", "bg-slate-50 text-slate-500 border-slate-200"],
};

export function AnnouncementsSection() {
  const { hasPermission } = usePermissions();
  const canManage = hasPermission("helpdesk:settings:manage");
  const { data, loading, error, reload } = useHd<{ announcements: Row[] }>("/helpdesk/announcements");
  const rows = data?.announcements;
  const rec = useOpenRecord(rows);
  const del = useConfirmDelete();

  return (
    <Section title="Announcements" description="Shown as a banner at the top of the portal home while active. Requesters can close a banner; it stays closed for them."
      action={canManage ? <NewBtn label="New announcement" onClick={() => rec.open("new")} /> : undefined}>
      <HowThisWorks id="hd-announcements">
        An announcement shows on the requester portal home from its start time until its end time. Outages show in red,
        warnings in amber and information in blue, outages first. Pick a department to show it only to requesters whose
        profile department matches it; leave it on Everyone for all requesters. When a requester closes the banner it
        stays closed for them on every device. Editing an announcement does not reopen closed banners.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      {loading && !rows ? <Loading what="announcements" />
        : !rows?.length ? (
          <EmptyCta icon={Megaphone} title="No announcements yet"
            hint="Tell requesters about an outage, planned maintenance or news. It appears on the portal home while it is active."
            action={canManage ? <Btn variant="primary" onClick={() => rec.open("new")}>New announcement</Btn> : undefined} />
        ) : (
          <Table head={["Announcement", "Severity", "Audience", "Shows", "State", ""]}>
            {rows.map((a) => (
              <tr key={a.id} className="align-top hover:bg-[#F9FAFC]">
                <td className="px-4 py-2.5">
                  <div className="text-[13px] font-semibold text-[#0F172A]">{a.title}</div>
                  {a.body && <RichView value={a.body} className="line-clamp-2 text-[12px] text-[#64748B]" />}
                </td>
                <td className="px-4 py-2.5">
                  <span className={`inline-flex rounded-full border px-2 py-0.5 text-[11.5px] font-semibold ${SEVERITY_STYLE[a.severity].chip}`}>{SEVERITY_LABEL[a.severity]}</span>
                </td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{a.audience}</td>
                <td className="px-4 py-2.5 text-[12px] text-[#475569]">{fmtLocal(a.starts_at)}<br />to {fmtLocal(a.ends_at)}</td>
                <td className="px-4 py-2.5">
                  <span className={`inline-flex whitespace-nowrap rounded-full border px-2 py-0.5 text-[11.5px] font-semibold ${STATE[a.state][1]}`}>{STATE[a.state][0]}</span>
                </td>
                <td className="px-4 py-2.5">
                  {canManage && (
                    <div className="flex justify-end gap-1.5">
                      <Btn onClick={() => rec.open(a.id)} icon={<Pencil size={13} />}>Edit</Btn>
                      <Btn variant="danger" busy={del.pending === String(a.id)}
                        onClick={() => del.run(String(a.id), a.title, () => hdCall("delete", `/helpdesk/announcements/${a.id}`), reload)}>Delete</Btn>
                    </div>
                  )}
                </td>
              </tr>
            ))}
          </Table>
        )}
      {canManage && (rec.isNew || rec.row) && (
        <AnnouncementForm row={rec.row ?? null} onClose={rec.close} onSaved={() => { rec.close(); reload(); }} />
      )}
    </Section>
  );
}

function AnnouncementForm({ row, onClose, onSaved }: { row: Row | null; onClose: () => void; onSaved: () => void }) {
  const depts = useHd<{ departments: { id: number; name: string; enabled?: boolean }[] }>("/helpdesk/departments");
  const now = new Date();
  const [title, setTitle] = useState(row?.title ?? "");
  const [body, setBody] = useState(row?.body ?? "");
  const [severity, setSeverity] = useState<Severity>(row?.severity ?? "info");
  const [start, setStart] = useState(row ? toLocalInput(row.starts_at) : toLocalInput(now.toISOString()));
  const [end, setEnd] = useState(row ? toLocalInput(row.ends_at) : toLocalInput(new Date(now.getTime() + 864e5).toISOString()));
  const [dept, setDept] = useState(row?.department_id ? String(row.department_id) : "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const save = async () => {
    const s = fromLocalInput(start), e = fromLocalInput(end);
    if (!title.trim()) return setErr("Give the announcement a title.");
    if (!s || !e) return setErr("Pick when the announcement starts and ends.");
    const bad = windowError(s, e, "end time");
    if (bad) return setErr(bad);
    setBusy(true); setErr(null);
    const payload = { title: title.trim(), body: body || null, severity, starts_at: s, ends_at: e, department_id: dept ? Number(dept) : null };
    const r = row ? await hdCall("put", `/helpdesk/announcements/${row.id}`, payload) : await hdCall("post", "/helpdesk/announcements", payload);
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "The announcement was not saved. Please try again.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title={row ? "Edit announcement" : "New announcement"}
      subtitle="Shown on the requester portal home between its start and end time."
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" busy={busy} onClick={save}>{row ? "Save changes" : "Publish"}</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <Field label="Title" required><Input value={title} onChange={(e) => setTitle(e.target.value)} maxLength={160} autoFocus placeholder="e.g. Email is down in Tower B" /></Field>
        <Field label="Message" hint="Keep it short: what is affected, what to do meanwhile, when it will be fixed.">
          <RichEditor value={body} onChange={setBody} minHeight={110} maxChars={2000} compact ariaLabel="Announcement message" />
        </Field>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Severity" required>
            <Select value={severity} onChange={(e) => setSeverity(e.target.value as Severity)}>
              {(Object.keys(SEVERITY_LABEL) as Severity[]).map((k) => <option key={k} value={k}>{SEVERITY_LABEL[k]}</option>)}
            </Select>
          </Field>
          <Field label="Audience" required>
            <Select value={dept} onChange={(e) => setDept(e.target.value)}>
              <option value="">Everyone</option>
              {(depts.data?.departments ?? []).filter((d) => d.enabled !== false || String(d.id) === dept)
                .map((d) => <option key={d.id} value={String(d.id)}>{d.name}</option>)}
            </Select>
          </Field>
          <Field label="Starts" required><Input type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} /></Field>
          <Field label="Ends" required><Input type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)} /></Field>
        </div>
      </div>
    </Modal>
  );
}
