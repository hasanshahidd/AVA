"use client";

/**
 * Help Desk — Releases (night-e, ITIL release management lite). A release bundles
 * changes deployed together; it is ready when every linked change is approved or
 * scheduled. Backend: GET/POST /helpdesk/releases.
 */
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { ArrowLeft, CalendarDays, Rocket } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { ErrorBanner, Loading, PageHeader, Table, useHd } from "../_ui";
import { Btn, NewBtn } from "../_admin";
import { ReadyBadge, ReleaseForm, ReleaseStatus, fmtWhen } from "./_shared";
import { HowThisWorks } from "../_how";
import { ExportButtons } from "../_export";

const LINK = "inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-[#E2E5EC] bg-white px-3 text-[12.5px] font-semibold text-[#334155] hover:bg-[#F6F7FB]";

export default function ReleasesPage() {
  const { data, loading, error, reload } = useHd<{ releases: any[] }>("/helpdesk/releases");
  const { hasPermission } = usePermissions();
  const canManage = hasPermission("helpdesk:processes:manage");
  const router = useRouter();
  const [creating, setCreating] = useState(false);
  const rows = data?.releases || [];

  return (
    <div className="flex flex-col gap-4 text-[#0F172A]">
      <PageHeader icon={Rocket} title="Releases" subtitle="Group changes that are deployed together and track whether they're ready"
        actions={<>
          <Link href="/helpdesk/changes" className={LINK}><ArrowLeft size={14} /> Changes</Link>
          <Link href="/helpdesk/changes/calendar" className={LINK}><CalendarDays size={14} /> Calendar</Link>
          <ExportButtons name="releases" rows={rows} cols={[["Release", (r) => r.name], ["Version", (r) => r.version], ["Status", (r) => r.status], ["Planned start", (r) => r.planned_start], ["Planned end", (r) => r.planned_end], ["Changes", (r) => r.readiness?.total ?? 0], ["Ready", (r) => (r.readiness?.ready ? "Yes" : "No")], ["Release manager", (r) => r.release_manager]]} />
          {canManage && <NewBtn label="New release" onClick={() => setCreating(true)} />}
        </>} />

      <HowThisWorks>
        A release bundles the changes that are deployed together in one window. Start with <b>New release</b>: give it a
        name, version and planned window. Open it and add the changes that ship with it; a change can belong to one
        release only. The release turns <b>ready</b> once every change in it is approved or scheduled through its own CAB
        workflow, and only a ready release can be moved to In progress or Deployed: the server refuses it otherwise and
        names the changes holding it back. Releases appear on the change calendar, and each change shows its release.
        Creating and editing releases needs the process-manage permission; everyone else can follow them here. <b>CSV</b> and <b>Excel</b> download every release listed here.
      </HowThisWorks>

      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="releases" /> : rows.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-300 bg-white py-14 text-center">
          <Rocket size={28} className="mx-auto mb-3 text-slate-300" />
          <p className="m-0 font-medium text-slate-600">Plan your first release</p>
          <p className="m-0 mt-1 text-sm text-slate-400">Bundle the changes going out in the same window, e.g. a monthly core-banking release.</p>
          {canManage && <div className="mt-4"><Btn variant="primary" onClick={() => setCreating(true)}>New release</Btn></div>}
        </div>
      ) : (
        <Table head={["Release", "Version", "Status", "Planned window", "Changes", "Readiness", "Release manager"]}>
          {rows.map((r) => (
            <tr key={r.id} className="hover:bg-[#F9FAFC]">
              <td className="px-4 py-2.5"><Link href={`/helpdesk/releases/${r.id}`} className="font-medium text-[#0F172A] hover:text-[#005B96]">{r.name}</Link></td>
              <td className="px-4 py-2.5 font-mono text-[12px] text-[#475569]">{r.version || "—"}</td>
              <td className="px-4 py-2.5"><ReleaseStatus status={r.status} /></td>
              <td className="px-4 py-2.5 text-[12px] text-[#475569]">{r.planned_start ? `${fmtWhen(r.planned_start)} → ${fmtWhen(r.planned_end) || "?"}` : "—"}</td>
              <td className="px-4 py-2.5 text-[12.5px] tabular-nums text-[#475569]">
                {r.readiness?.total ? <Link href={`/helpdesk/releases/${r.id}`} className="font-medium text-[#005B96] hover:underline" title="Open the release to see its changes">{r.readiness.total}</Link> : 0}
              </td>
              <td className="px-4 py-2.5"><ReadyBadge readiness={r.readiness} /></td>
              <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{r.release_manager || "—"}</td>
            </tr>
          ))}
        </Table>
      )}
      {creating && <ReleaseForm row={null} onClose={() => setCreating(false)} onSaved={(id) => { setCreating(false); id ? router.push(`/helpdesk/releases/${id}`) : reload(); }} />}
    </div>
  );
}
