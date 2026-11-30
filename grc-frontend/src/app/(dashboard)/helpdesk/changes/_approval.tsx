"use client";

/**
 * CAB / approval read surface on the ticket detail (flow #4): state, quorum progress,
 * the roles that must be among the approvers and every vote cast, so an agent sees the
 * board's decision, not just the Approve/Reject buttons. Roles are shown by name
 * (backend approvals.approval_detail resolves ROLE-* codes through Governance → Roles).
 */
import { CheckCircle2, Circle, ShieldCheck } from "lucide-react";

const STATE_LABEL: Record<string, string> = {
  pending: "Pending", approved: "Approved", rejected: "Rejected", cancelled: "Cancelled",
};
const STATE_TONE: Record<string, string> = {
  pending: "bg-amber-50 text-amber-700",
  approved: "bg-emerald-50 text-emerald-700",
  rejected: "bg-rose-50 text-rose-600",
};
const DECISION: Record<string, [string, string]> = {
  approve: ["Approved", "text-emerald-600"],
  reject: ["Rejected", "text-rose-600"],
  abstain: ["Abstained", "text-slate-400"],
};
// fallback only: the API sends role names; these cover a response from an older backend
const ROLE_FALLBACK: Record<string, string> = { "ROLE-CHGMGR": "Change Manager", "ROLE-SVCOWN": "Service Owner" };
export const roleName = (code: string) =>
  ROLE_FALLBACK[code] || code.replace(/^ROLE-/, "").replace(/[-_]+/g, " ").toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase());

type Role = { code: string; name: string; met?: boolean };

/** "Change Manager and Service Owner" / "A, B and C". */
const joinNames = (names: string[]) =>
  names.length <= 1 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;

export function ApprovalPanel({ ap }: { ap: any }) {
  const state = String(ap?.state || "pending").toLowerCase();
  const q = Math.max(1, Number(ap?.required_quorum) || 1);
  const approved = Number(ap?.approve_count) || 0;
  const rejected = Number(ap?.reject_count) || 0;
  const votes: any[] = Array.isArray(ap?.votes) ? ap.votes : [];
  const roles: Role[] = Array.isArray(ap?.required_roles)
    ? ap.required_roles
    : (Array.isArray(ap?.required_role_codes) ? ap.required_role_codes : []).map((c: string) => ({ code: c, name: roleName(c) }));
  const kindLabel = ap?.kind === "ecab" ? "Emergency CAB" : ap?.kind === "cab" ? "CAB approval" : "Approval";
  const needed = Math.max(0, q - approved);
  return (
    <div className="rounded-xl border border-slate-200 bg-slate-50/60 p-3">
      <div className="mb-2 flex items-center justify-between">
        <span className="inline-flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-slate-500">
          <ShieldCheck size={13} /> {kindLabel}
        </span>
        <span className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${STATE_TONE[state] || "bg-slate-100 text-slate-600"}`}>
          {STATE_LABEL[state] || state.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase())}
        </span>
      </div>
      <div className="mb-2">
        <div className="mb-1 flex justify-between text-[11px] text-slate-500">
          <span>Approvals</span>
          <span className="font-medium">{approved} of {q} approvals{rejected ? ` · ${rejected} rejected` : ""}</span>
        </div>
        <div className="h-1.5 overflow-hidden rounded-full bg-slate-200">
          <div className="h-full rounded-full bg-emerald-500" style={{ width: `${Math.min(100, (approved / q) * 100)}%` }} />
        </div>
        {state === "pending" && (
          <p className="mt-1.5 text-[11px] text-slate-500">
            Needs {q} approval{q === 1 ? "" : "s"}{roles.length ? `, including the ${joinNames(roles.map((r) => r.name))}` : ""}
            {needed ? ` · ${needed} more to go` : ""}.
          </p>
        )}
      </div>
      {roles.length > 0 && (
        <ul className="mb-2 space-y-0.5">
          {roles.map((r) => (
            <li key={r.code} className="flex items-center gap-1.5 text-[11.5px] text-slate-600">
              {r.met ? <CheckCircle2 size={12} className="text-emerald-600" /> : <Circle size={12} className="text-slate-300" />}
              {r.name}
              <span className="text-slate-400">{r.met ? "has approved" : "approval required"}</span>
            </li>
          ))}
        </ul>
      )}
      {votes.length === 0 ? (
        <p className="text-[11.5px] text-slate-400">No votes yet.</p>
      ) : (
        <ul className="space-y-1">
          {votes.map((v, i) => {
            const [label, tone] = DECISION[(v.decision || "").toLowerCase()] || [v.decision || "—", "text-slate-400"];
            const role = v.role_name || (v.role ? roleName(v.role) : "");
            return (
              <li key={i} className="flex items-center justify-between gap-2 text-[11.5px]">
                <span className="min-w-0 truncate text-slate-600" title={v.approver}>{v.approver_name || v.approver}{role ? ` · ${role}` : ""}</span>
                <span className={`shrink-0 font-semibold ${tone}`}>{label}</span>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
