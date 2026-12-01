"use client";

/**
 * Help Desk — Release detail (night-e): the release's window, status, manager and
 * notes, its readiness, and the changes in it (add / remove). Backend:
 * GET/PUT /helpdesk/releases/{id}, POST/DELETE /helpdesk/releases/{id}/changes.
 */
import Link from "next/link";
import { useParams } from "next/navigation";
import { useMemo, useState } from "react";
import { ArrowLeft, GitPullRequest, Pencil, Plus, Rocket, Trash2 } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { ErrorBanner, Loading, PageHeader, PropRow, Table, useHd } from "../../_ui";
import { Btn, FormError, Modal, Section, hdCall } from "../../_admin";
import { ApprovalBadge } from "../../changes/_actions";
import { ReadyBadge, ReleaseForm, ReleaseStatus, fmtWhen } from "../_shared";
import { HowThisWorks } from "../../_how";
import { BackLink } from "../../_back";
import { RichView } from "@/components/editor/RichView";
import { humanize } from "@/lib/hdFormat";

export default function ReleaseDetailPage() {
  const { id } = useParams<{ id: string }>();
  const { data, loading, error, reload } = useHd<any>(`/helpdesk/releases/${encodeURIComponent(id)}`);
  const { hasPermission } = usePermissions();
  const canManage = hasPermission("helpdesk:processes:manage");
  const [editing, setEditing] = useState(false);
  const [adding, setAdding] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  if (loading && !data) return <Loading what="the release" />;
  if (error || !data?.release) return <ErrorBanner msg={error || "Release not found."} />;
  const r = data.release;
  const changes: any[] = data.changes || [];
  const blocking = new Set<string>(r.readiness?.blocking || []);

  const remove = async (name: string) => {
    setBusy(name); setErr(null);
    const res = await hdCall("delete", `/helpdesk/releases/${r.id}/changes/${name}`);
    setBusy(null);
    res.ok ? reload() : setErr(res.error || "Couldn't remove the change.");
  };

  return (
    <div className="flex flex-col gap-4 text-[#0F172A]">
      <PageHeader icon={Rocket} title={`${r.name}${r.version ? ` ${r.version}` : ""}`} subtitle="Release"
        actions={<>
          <BackLink fallback="/helpdesk/releases" label="Releases" className="inline-flex items-center gap-1 text-[12.5px] font-medium text-[#005B96] hover:underline"><ArrowLeft size={14} /></BackLink>
          {canManage && <Btn icon={<Pencil size={14} />} onClick={() => setEditing(true)}>Edit</Btn>}
        </>} />

      <HowThisWorks>
        Start with <b>Add changes</b> to pick the open change requests that ship in this release; a change can belong to one
        release only. Readiness turns green when every change is approved or scheduled through its own approval workflow; rows
        still holding it back are shaded. Use <b>Edit</b> to set the window and move the status: only a ready release can go to
        In progress or Deployed. Removing a change (bin icon) takes it out of the release but keeps the change itself.
      </HowThisWorks>

      <div className="grid gap-4 lg:grid-cols-[1fr_320px]">
        <Section title="Changes in this release"
          description="Every change must be approved or scheduled (through its own CAB workflow) before the release can start."
          action={canManage && <Btn variant="primary" icon={<Plus size={14} />} onClick={() => setAdding(true)}>Add changes</Btn>}>
          <FormError msg={err} />
          {changes.length === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-300 bg-white py-12 text-center">
              <GitPullRequest size={26} className="mx-auto mb-2 text-slate-300" />
              <p className="m-0 font-medium text-slate-600">Add the changes that ship in this release</p>
              <p className="m-0 mt-1 text-sm text-slate-400">Pick existing change requests; raise new ones from Changes → New change.</p>
            </div>
          ) : (
            <Table head={["#", "Change", "Approval", "Type", "Planned window", ""]}>
              {changes.map((c) => (
                <tr key={c.name} className={blocking.has(c.name) ? "bg-amber-50/40" : "hover:bg-[#F9FAFC]"}>
                  <td className="px-4 py-2.5 font-mono text-[11px] text-[#94A3B8]">#{c.name}</td>
                  <td className="px-4 py-2.5"><Link href={`/helpdesk/tickets/${encodeURIComponent(c.name)}`} className="font-medium hover:text-[#005B96]">{c.subject || "(no subject)"}</Link></td>
                  <td className="px-4 py-2.5"><ApprovalBadge state={c.approval_state} /></td>
                  <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{humanize(c.change_type) || "—"}</td>
                  <td className="px-4 py-2.5 text-[12px] text-[#475569]">{c.planned_start ? `${fmtWhen(c.planned_start)} → ${fmtWhen(c.planned_end) || "?"}` : "—"}</td>
                  <td className="px-4 py-2.5 text-right">
                    {canManage && (
                      <button aria-label={`Remove change #${c.name}`} disabled={busy === c.name} onClick={() => remove(c.name)}
                        className="grid h-7 w-7 place-items-center rounded-lg text-rose-500 hover:bg-rose-50 disabled:opacity-40"><Trash2 size={14} /></button>
                    )}
                  </td>
                </tr>
              ))}
            </Table>
          )}
        </Section>

        <div className="space-y-2 self-start rounded-xl border border-slate-200 bg-white p-4">
          <PropRow label="Status"><ReleaseStatus status={r.status} /></PropRow>
          <PropRow label="Readiness"><ReadyBadge readiness={r.readiness} /></PropRow>
          <PropRow label="Planned start">{fmtWhen(r.planned_start) || "—"}</PropRow>
          <PropRow label="Planned end">{fmtWhen(r.planned_end) || "—"}</PropRow>
          <PropRow label="Release manager">{r.release_manager || "—"}</PropRow>
          <PropRow label="Created by">{r.created_by || "—"}</PropRow>
          {r.notes && <RichView value={r.notes} className="border-t border-slate-100 pt-2"><div className="whitespace-pre-wrap border-t border-slate-100 pt-2 text-[12.5px] text-[#475569]">{r.notes}</div></RichView>}
          {!r.readiness?.ready && (
            <p className="m-0 border-t border-slate-100 pt-2 text-[11.5px] text-slate-500">
              {r.readiness?.total ? `Waiting on change${blocking.size === 1 ? "" : "s"} #${Array.from(blocking).join(", #")} to be approved or scheduled.` : "Add at least one change."}
            </p>
          )}
        </div>
      </div>

      {editing && <ReleaseForm row={r} onClose={() => setEditing(false)} onSaved={() => { setEditing(false); reload(); }} />}
      {adding && <AddChanges rid={r.id} available={data.available_changes || []} onClose={() => { setAdding(false); reload(); }} onSaved={() => { setAdding(false); reload(); }} />}
    </div>
  );
}

function AddChanges({ rid, available, onClose, onSaved }: { rid: number; available: any[]; onClose: () => void; onSaved: () => void }) {
  const [q, setQ] = useState("");
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const rows = useMemo(() => {
    const n = q.trim().toLowerCase().replace(/^#/, "");
    return n ? available.filter((c) => c.name.includes(n) || String(c.subject || "").toLowerCase().includes(n)) : available;
  }, [available, q]);
  const toggle = (name: string) => setPicked((s) => { const x = new Set(s); x.has(name) ? x.delete(name) : x.add(name); return x; });

  const save = async () => {
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/releases/${rid}/changes`, { ticket_ids: Array.from(picked).map(Number) });
    setBusy(false);
    if (!r.ok) return setErr(r.error || "Couldn't add the changes.");
    const skipped = r.data?.skipped || [];
    skipped.length ? setErr(skipped.map((s: any) => `#${s.name}: ${s.error}`).join("; ")) : onSaved();
  };

  return (
    <Modal open wide onClose={() => !busy && onClose()} title="Add changes to the release"
      subtitle="Open changes that aren't in another release. Closed, cancelled and rejected changes aren't listed."
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" busy={busy} disabled={!picked.size} onClick={save}>Add {picked.size || ""} change{picked.size === 1 ? "" : "s"}</Btn></>}>
      <FormError msg={err} />
      <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search subject or #id…" aria-label="Search changes"
        className="mb-3 w-full rounded-[9px] border border-[#E2E5EC] bg-white px-3 py-2 text-[13px] outline-none focus:border-[#005B96]" />
      {rows.length === 0 ? (
        <p className="py-6 text-center text-[12.5px] text-slate-500">{available.length ? "No changes match." : "Every open change is already in a release. Raise a new change from Changes → New change."}</p>
      ) : (
        <div className="divide-y divide-slate-100 rounded-lg border border-slate-200">
          {rows.map((c) => (
            <label key={c.name} className="flex cursor-pointer items-center gap-3 px-3 py-2 hover:bg-[#F9FAFC]">
              <input type="checkbox" checked={picked.has(c.name)} onChange={() => toggle(c.name)} />
              <span className="font-mono text-[11px] text-[#94A3B8]">#{c.name}</span>
              <span className="min-w-0 flex-1 truncate text-[13px]">{c.subject || "(no subject)"}</span>
              <ApprovalBadge state={c.approval_state} />
            </label>
          ))}
        </div>
      )}
    </Modal>
  );
}
