"use client";

/** The ticket page's right rail (rd-ticket): properties as tidy editable rows, the SLA card, the affected CI with
 *  its security snapshot, a summary of related records (opens the Related tab), knowledge (suggested + attached)
 *  and contract coverage. Private file: not a route. */
import Link from "next/link";
import { ExternalLink, GitBranch, ShieldAlert } from "lucide-react";
import { ComboBoxInput } from "@/components/ui/ComboBoxInput";
import TicketContractsCard from "@/components/contracts/TicketContractsCard";
import { Chip, PRIORITY_CHIP } from "../../_ui";
import { AffectedCiPicker, inventoryUrl } from "../../_ci";
import { fmtDate } from "../../_dates";
import { Knowledge } from "./_knowledge";
import { TicketTags } from "./_tags";
import { RailFooter } from "./_workspace";
import { fmtDateTime } from "../../_dates";
import { SlaCard } from "./_sla";
import { confirmDialog } from "../../_confirm";
import { useMyEmail } from "../../_me";
import { RailRow } from "./_kit";
import { ImpactedCis } from "./_impacted";

const Head = ({ children }: { children: React.ReactNode }) => (
  <div className="mb-1.5 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">{children}</div>
);
const box = "rounded-xl border border-[#E2E5EC] bg-white p-3";

const n = (k: number, word: string) => `${k} ${word}${k === 1 ? "" : "s"}`;

export function TicketRail({ t, data, name, meta, agents, teams, departments, canEdit, act, assign, onResolve, goTab, reload, propsOnly }: {
  t: any; data: any; name: string; meta: any; agents: any[]; teams: any[]; departments: any[]; canEdit: boolean;
  act: (path: string, body: any, ok: string) => Promise<boolean>;
  assign: (agent?: string | null, team?: string | null) => void;
  onResolve: () => void; goTab: (tab: string) => void; reload: () => void; propsOnly?: boolean;
}) {
  const me = useMyEmail();
  // owner #23: the team's eligible agents (detail.assign, workable.py) when the ticket has a team, else every agent
  const eligible: { email: string; name: string }[] | null = data?.assign?.eligible ?? null;
  const people = (eligible
    ? eligible.map((e) => ({ value: e.email, label: e.name || e.email }))
    : agents.map((a) => ({ value: a.email || a.name || "", label: a.agent_name || a.email || a.name || "" })))
    .concat(t.agent && !(eligible ?? agents).some((a: any) => (a.email || a.name) === t.agent) ? [{ value: t.agent, label: t.agent }] : []);
  const priorities: string[] = meta?.priorities || [];
  const types: string[] = meta?.ticket_types || [];
  // r4: only this ticket's process statuses the workflow allows from here (the backend's own rule)
  const statuses: { name: string; resolves?: boolean }[] = data?.next_statuses || meta?.statuses || [];
  const rel = data?.related || {};
  const fam = data?.family || {};
  const relCount = (rel.incidents?.length || 0) + (rel.problems?.length || 0) + (rel.changes?.length || 0) + (rel.origin ? 1 : 0)
    + (fam.parent ? 1 : 0) + (fam.children?.length || 0);

  const properties = (
      <div className={box}>
        <Head>Properties</Head>
        <RailRow label="Status">
          {statuses.length > 0 && canEdit ? (
            <ComboBoxInput ariaLabel="Status" value={t.status || ""} allowCustom={false} placeholder="Select a status"
              options={statuses.map((s) => ({ value: s.name, label: s.name }))}
              onChange={(v) => {
                if (!v || v === t.status) return;
                // r9: resolving needs a code + notes, so a resolving pick opens Resolve (the server refuses it otherwise)
                if (statuses.find((s) => s.name === v)?.resolves && t.status_category !== "Resolved") { onResolve(); return; }
                // qa7 #16: cancelling ends the ticket (its SLA stops, no more work): ask first, in-app
                const s = statuses.find((x) => x.name === v) as { category?: string } | undefined;
                if (/cancel/i.test(v) || /cancel/i.test(s?.category || "")) {
                  void confirmDialog({ title: `Cancel #${t.name || name}?`, danger: true, confirmLabel: "Cancel ticket", cancelLabel: "Keep it open",
                    message: "The ticket is closed as cancelled: its SLA clock stops and it leaves the open queues. You can reopen it later if the workflow allows." })
                    .then((ok) => { if (ok) act("update", { status: v }, "Ticket cancelled."); });
                  return;
                }
                act("update", { status: v }, "Status updated.");
              }} />
          ) : <Chip value={t.status} />}
          {/^(pending|pending_approval)$/.test(t.approval_state || "") && t.status_category !== "Resolved" && (
            <div className="mt-1 text-[11px] text-slate-500" title="Resolve and Close come back once the approvers decide; Cancel always works">Locked until approved</div>
          )}
        </RailRow>
        <RailRow label="Priority">
          {priorities.length > 0 && canEdit ? (
            <ComboBoxInput ariaLabel="Priority" value={t.priority || ""} allowCustom={false} placeholder="Select a priority"
              options={priorities.map((p) => ({ value: p, label: p }))}
              onChange={(v) => { if (v && v !== t.priority) act("update", { priority: v }, "Priority updated; the SLA deadlines follow it."); }} />
          ) : <Chip value={t.priority} map={PRIORITY_CHIP} />}
        </RailRow>
        <RailRow label="Type">
          {types.length > 0 && canEdit ? (
            <ComboBoxInput ariaLabel="Ticket type" value={t.ticket_type || ""} allowCustom={false} placeholder="Not set"
              options={types.map((ty) => ({ value: ty, label: ty }))}
              onChange={(v) => act("update", { ticket_type: v }, "Type updated.")} />
          ) : (t.ticket_type || <span className="text-slate-400">Not set</span>)}
        </RailRow>
        <RailRow label="Department">
          <ComboBoxInput ariaLabel="Department" value={t.department_id ? String(t.department_id) : ""} allowCustom={false} displayLabelInsteadOfValue
            disabled={!canEdit || !departments.length} placeholder={departments.length ? "Not set" : "No departments"}
            options={departments.map((d) => ({ value: String(d.id), label: d.name }))}
            onChange={(v) => act("update", { department_id: v ? Number(v) : null }, "Department updated.")} />
        </RailRow>
        <RailRow label="Team">
          <ComboBoxInput ariaLabel="Team" value={t.team || ""} allowCustom={false} displayLabelInsteadOfValue
            disabled={!canEdit || !teams.length} placeholder={teams.length ? "Unassigned" : "No teams"}
            options={teams.filter((tm) => !tm.disabled).map((tm) => ({ value: tm.name, label: tm.team_name || tm.name }))}
            onChange={(v) => assign(undefined, v || null)} />
        </RailRow>
        <RailRow label="Assignee">
          {/* owner #23: clearly editable; with a team, only its members who can take tickets (workable.py);
              nobody eligible = say why instead of a dead grey field */}
          {canEdit && people.length === 0 && !t.agent ? (
            <p className="m-0 rounded-md border border-amber-200 bg-amber-50 px-2 py-1.5 text-[11.5px] leading-snug text-amber-800">
              {data?.assign?.reason || "No agent can take tickets yet: give someone the Help Desk agent role."}
              {data?.assign?.fix && <Link href={data.assign.fix.href} className="mt-1 block font-semibold text-[var(--color-base)] hover:underline">{data.assign.fix.label}</Link>}
            </p>
          ) : (
            <ComboBoxInput ariaLabel="Assignee" value={t.agent || ""} allowCustom={false} displayLabelInsteadOfValue
              disabled={!canEdit} placeholder={canEdit ? "Choose a person…" : "Not assigned yet"}
              options={people} onChange={(v) => assign(v || null, undefined)} />
          )}
          {/* r13 #28: team members left out of the list, and why, each with its fix (Agents & access) */}
          {canEdit && (data?.assign?.blocked || []).length > 0 && (
            <p className="m-0 mt-1 text-[11px] leading-snug text-[#94A3B8]">
              Can&apos;t take tickets:{" "}
              {(data.assign.blocked as { email: string; name: string; why: string; fix: string }[]).map((b, i) => (
                <span key={b.email}>{i > 0 && " · "}
                  <Link href={b.fix} title={`Fix: ${b.why}`} className="hover:text-[var(--color-base)] hover:underline">{b.name} ({b.why})</Link>
                </span>
              ))}
            </p>
          )}
          {canEdit && me && !t.agent && people.some((p) => p.value.toLowerCase() === me) && (
            <button onClick={() => assign(me, undefined)} title="Make yourself the person working this ticket"
              className="mt-1 text-[11.5px] font-semibold text-[var(--color-base)] hover:underline">Assign to me</button>
          )}
        </RailRow>
      </div>
  );
  if (propsOnly) return properties;
  // owner 30 Nov: a change's rail keeps only SLA, CIs, related, tags and the meta line; its properties are in Details
  const isChange = t.process === "change";

  return (
    <aside className="w-[300px] shrink-0 space-y-3 overflow-y-auto border-l border-slate-200 bg-[#F9FAFC] px-3.5 py-4">
      {!isChange && properties}

      <SlaCard t={t} priorities={priorities} canEdit={canEdit}
        onPriority={(p) => act("update", { priority: p }, `Priority set to ${p}; the SLA deadlines are re-timed.`)} />

      {/* Affected CI: agents link, change or clear the configuration item this ticket is about. */}
      <div className={box}>
        <Head>Affected CI</Head>
        <AffectedCiPicker value={t.ci || null} disabled={!canEdit}
          onChange={(ci) => act("update", { ci_id: ci?.id ?? null }, ci ? "Affected CI updated." : "Affected CI cleared.")} />
        {t.ci && (
          <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11.5px]">
            <Link href="/helpdesk/admin/cmdb" className="inline-flex items-center gap-1 font-medium text-[var(--color-base)] hover:underline"><ExternalLink size={12} /> Open in CMDB</Link>
            {t.ci.managed_by_inventory && inventoryUrl(t.ci) && (
              <Link href={inventoryUrl(t.ci) as string} className="inline-flex items-center gap-1 font-medium text-[var(--color-base)] hover:underline"><ExternalLink size={12} /> Open in inventory</Link>
            )}
          </div>
        )}
        {t.business_service?.name && (
          <div className="mt-1.5 text-[11.5px] text-slate-500">Business service: <span className="font-medium text-slate-700">{t.business_service.name}</span></div>
        )}
        {t.ci?.security && <CiSecurity sec={t.ci.security} assetId={t.ci.ava_asset_id} />}
        {isChange && <div className="mt-3 border-t border-slate-100 pt-2"><ImpactedCis name={t.name || name} impacted={data?.impacted_cis} onChanged={reload} /></div>}
      </div>

      <button onClick={() => goTab("related")} title="Open the Related tab"
        className={`${box} flex w-full items-center gap-2 text-left hover:border-[var(--color-base)]/40`}>
        <GitBranch size={14} className="text-slate-400" />
        <span className="flex-1">
          <span className="block text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">Related records</span>
          <span className="block text-[12.5px] text-slate-700">
            {relCount ? `${relCount} linked: ${[rel.problems?.length && n(rel.problems.length, "problem"), rel.incidents?.length && n(rel.incidents.length, "incident"), rel.changes?.length && n(rel.changes.length, "change"), rel.origin && "the origin ticket", (fam.children?.length || fam.parent) && "parent and child tickets"].filter(Boolean).join(", ")}` : "None linked yet"}
          </span>
        </span>
        <span className="text-[11.5px] font-semibold text-[var(--color-base)]">Open</span>
      </button>

      {!isChange && <div className={box}><Knowledge name={t.name || name} kbLinks={data?.kb_links} onChanged={reload} /></div>}

      {/* covering contract(s): renders nothing when none applies */}
      {!isChange && Number(t.name || name) > 0 && <TicketContractsCard ticketId={Number(t.name || name)} />}
      <div className={box}><TicketTags name={t.name || name} tags={data?.tags} onChanged={reload} /></div>
      <RailFooter t={t} name={t.name || name} created={fmtDateTime(t.created || t.creation)} />
    </aside>
  );
}

/** Help Desk ↔ CAIVA-security linkage: the affected asset's OWN open-vuln / risk
 * snapshot (read-only, mirrored by the CMDB sync). Hidden when the CI carries no
 * security snapshot. Deep-links into the asset's risk/vuln view. */
function CiSecurity({ sec, assetId }: { sec: any; assetId?: number | null }) {
  const open = Number(sec?.open) || 0;
  const risk = sec?.risk_score;
  const last = sec?.last_finding_at;
  const lastFmt = last ? fmtDate(last, "") || null : null;
  const SEV: [string, string][] = [
    ["critical", "bg-red-100 text-red-700"],
    ["high", "bg-orange-100 text-orange-700"],
    ["medium", "bg-amber-100 text-amber-800"],
    ["low", "bg-sky-100 text-sky-700"],
  ];
  return (
    <div className="mt-2 rounded-lg border border-slate-200 bg-slate-50/70 p-2.5">
      <div className="mb-1.5 flex items-center justify-between gap-2">
        <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-500">
          <ShieldAlert size={12} /> Asset security
        </span>
        {typeof risk === "number" && (
          <span className="shrink-0 rounded-full bg-slate-200 px-2 py-0.5 text-[10px] font-semibold text-slate-700">Risk {risk}</span>
        )}
      </div>
      {open === 0 ? (
        <p className="text-[11.5px] text-emerald-600">No open vulnerabilities.</p>
      ) : (
        <div className="flex flex-wrap items-center gap-1">
          {SEV.map(([k, cls]) => (Number(sec?.[k]) > 0
            ? <span key={k} className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${cls}`}>{sec[k]} {k}</span>
            : null))}
          <span className="text-[11px] text-slate-500">· {open} open</span>
        </div>
      )}
      <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px]">
        {lastFmt && <span className="text-slate-400">Last finding {lastFmt}</span>}
        {assetId != null && (
          <Link href={`/risk-posture/asset/${assetId}`} className="inline-flex items-center gap-1 font-medium text-[var(--color-base)] hover:underline">
            <ExternalLink size={11} /> View risk &amp; vulns
          </Link>
        )}
      </div>
    </div>
  );
}
