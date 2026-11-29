"use client";

/** Multi-step approval progress under the approval panel: one row per stage
 *  (approvers, quorum, approvals so far, status). Renders nothing for a classic
 *  single-stage approval (ap.stages is null). */
import { CheckCircle2, Circle, Clock, XCircle } from "lucide-react";
import { roleName } from "../../changes/_approval";

const STATUS: Record<string, { cls: string; icon: typeof Circle; label: string }> = {
  approved: { cls: "text-emerald-600", icon: CheckCircle2, label: "Approved" },
  pending: { cls: "text-amber-600", icon: Clock, label: "Waiting for votes" },
  rejected: { cls: "text-rose-600", icon: XCircle, label: "Rejected" },
  waiting: { cls: "text-slate-400", icon: Circle, label: "Not started" },
};

export function ApprovalStages({ ap }: { ap: any }) {
  const stages: any[] = Array.isArray(ap?.stages) ? ap.stages : [];
  if (!stages.length) return null;
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-3">
      <div className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-400">Approval stages</div>
      <ol className="space-y-2">
        {stages.map((s) => {
          const st = STATUS[s.status] || STATUS.waiting;
          const Icon = st.icon;
          const who = [...(s.role_names || (s.role_codes || []).map(roleName)), ...(s.users || [])].join(", ");
          return (
            <li key={s.index} className="flex gap-2 text-[11.5px]">
              <Icon size={14} className={`mt-0.5 shrink-0 ${st.cls}`} />
              <div className="min-w-0">
                <div className="font-semibold text-slate-700">
                  Stage {s.index + 1} · <span className={st.cls}>{st.label}</span>
                </div>
                <div className="break-words text-slate-500">{who || "—"}</div>
                <div className="text-slate-400">{s.approve_count} of {s.quorum} {s.quorum === 1 ? "approval" : "approvals"}</div>
              </div>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
