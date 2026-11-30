"use client";

// Escalation rules admin. Backend: /helpdesk/admin/escalation-rules (escalation_rules.py).
// The 5-minute sweep evaluates enabled rules in order, each at most once per ticket,
// AFTER the built-in SLA-breach escalation (L1 -> L2 -> L3 via GRP-*-L<n> support
// groups), which always runs and isn't configured here.
import { useState } from "react";
import { AlertTriangle, Pencil, Trash2 } from "lucide-react";
import { Chip, Empty, ErrorBanner, Loading, PageHeader, Table, useHd } from "../../_ui";
import { AiSuggest } from "../../_ai_assist";
import { HowThisWorks } from "../../_how";
import {
  Btn, Field, FormError, Input, Modal, NewBtn, Note, Section, Select, Textarea, Toggle, hdCall, useConfirmDelete,
} from "../../_admin";

const R = "/helpdesk/admin/escalation-rules";

const CONDITIONS: { v: string; l: string; unit: string }[] = [
  { v: "sla_elapsed_pct", l: "SLA time used is at least", unit: "%" },
  { v: "unassigned_for_minutes", l: "Unassigned for at least", unit: "minutes" },
  { v: "no_update_for_hours", l: "No update for at least", unit: "hours" },
  { v: "breached", l: "SLA is breached", unit: "" },
  { v: "similar_incidents", l: "Similar incidents reach", unit: "incidents" },
  { v: "requester_vip", l: "Requester is VIP", unit: "" },
];
const CLUSTER = "similar_incidents";
const PROCESSES: [string, string][] = [
  ["incident", "Incident"], ["service_request", "Service request"], ["problem", "Problem"],
  ["change", "Change"], ["question", "Question"],
];

type Rule = {
  id?: number; name: string; enabled: boolean; sort_order: number; process: string | null;
  priority_id: number | null; condition_type: string; condition_value: number;
  notify_assignee: boolean; notify_team_lead: boolean; notify_emails: string[]; notify_role: string | null;
  reassign_team_id: number | null; raise_priority: boolean; mark_escalated: boolean;
  escalation_reason: string | null; open_major_incident: boolean;
  cluster_window_minutes: number | null; cluster_action: string | null;
};

const BLANK: Rule = {
  name: "", enabled: true, sort_order: 0, process: null, priority_id: null, condition_type: "sla_elapsed_pct",
  condition_value: 80, notify_assignee: true, notify_team_lead: true, notify_emails: [], notify_role: null,
  reassign_team_id: null, raise_priority: false, mark_escalated: false, escalation_reason: null,
  open_major_incident: false, cluster_window_minutes: null, cluster_action: null,
};

function describe(r: Rule, teams: any[], roles: any[]): string {
  const a: string[] = [];
  const who = [r.notify_assignee && "assignee", r.notify_team_lead && "team lead", ...(r.notify_emails || []),
    r.notify_role && (roles.find((x) => x.code === r.notify_role)?.name || r.notify_role)].filter(Boolean);
  if (who.length) a.push(`notify ${who.join(", ")}`);
  if (r.reassign_team_id) a.push(`move to ${teams.find((t) => t.id === r.reassign_team_id)?.name || "team"}`);
  if (r.raise_priority) a.push("raise priority");
  if (r.mark_escalated) a.push("mark escalated");
  if (r.open_major_incident) a.push("open major incident");
  if (r.condition_type === CLUSTER) a.unshift(r.cluster_action === "declare" ? "declare a major incident and link them" : "suggest a major incident (banner + team lead)");
  return a.join(" · ") || "—";
}

function whenText(r: Rule): string {
  const c = CONDITIONS.find((x) => x.v === r.condition_type);
  if (!c) return r.condition_type;
  if (r.condition_type === CLUSTER) return `${r.condition_value}+ similar incidents within ${r.cluster_window_minutes} min`;
  return c.unit ? `${c.l} ${r.condition_value}${c.unit === "%" ? "%" : ` ${c.unit}`}` : c.l;
}

export default function EscalationRulesPage() {
  const { data, loading, error, reload } = useHd<{ rules: Rule[] }>(R);
  const teams = useHd<{ teams: any[] }>("/helpdesk/teams");
  const prios = useHd<{ priorities: any[] }>("/helpdesk/priorities");
  const roles = useHd<{ roles: any[] }>("/helpdesk/admin/governance/roles");
  const [edit, setEdit] = useState<Rule | null>(null);
  const del = useConfirmDelete();
  const rules = data?.rules || [];
  const teamList = teams.data?.teams || [];
  const roleList = roles.data?.roles || [];
  const prioName = (id: number | null) => (prios.data?.priorities || []).find((p) => p.id === id)?.name;

  return (
    <div className="flex flex-col gap-4 p-6 text-[#0F172A]">
      <PageHeader icon={AlertTriangle} title="Escalation rules"
        subtitle="Notify, reassign or raise priority when tickets age, go unassigned or run out of SLA time." />
      <HowThisWorks>
        Every 5 minutes the system first runs the built-in SLA escalation (a missed deadline moves the ticket up the
        L1 → L2 → L3 support tiers), then checks your rules here from top to bottom against every open ticket that matches
        a rule&apos;s process and priority filters. A rule has one condition (share of the SLA used, unassigned for N minutes,
        no update for N hours, breached, or similar incidents reaching N) and any mix of actions: notify people or a role,
        reassign to a team, raise the priority one step, mark the ticket escalated with a reason, or open a major incident.
        Each rule acts on a ticket at most once, so a ticket is never notified twice by the same rule. Start with
        <b> New rule</b>, for example notify the team lead when 80% of the SLA is used; agents can also escalate one ticket
        by hand with its Escalate button.
      </HowThisWorks>
      <Section title="Rules" description="Checked every 5 minutes, top to bottom. Each rule acts on a ticket at most once."
        action={<NewBtn label="New rule" onClick={() => setEdit({ ...BLANK, sort_order: (rules.length + 1) * 10 })} />}>
        <Note>The built-in SLA escalation always runs: a missed deadline moves the ticket up the support tiers L1 → L2 → L3 (escalation), via the GRP-…-L1/L2/L3 support groups in Governance. Tiers are who handles the ticket, not its priority (P1–P5). These rules add to it. Whenever a tier move or a rule&apos;s Reassign to team changes the team, that team&apos;s auto-assignment (Settings → General) picks the new agent; if nobody is available the ticket waits unassigned and the team lead is notified. <b>Requester is VIP</b> fires once for each open ticket whose customer or contact is marked VIP (Customers / Contacts → edit → VIP requester).</Note>
        <div className="rounded-lg border border-[#E2E5EC] bg-white px-3.5 py-2.5 text-[12.5px] text-[#475569]">
          <b className="text-[#0F172A]">Outage detection:</b> pick the condition <i>Similar incidents reach</i> to catch one outage that is producing many tickets.
          Incidents are similar when they have the same incident category <b>and</b> the same affected CI, business service or location.
          When N of them arrive within the window, the rule either suggests a major incident (a banner on the newest ticket with a one-click Declare, and a bell to its team lead)
          or declares one straight away (the oldest becomes the major incident; the rest are linked to it). Each incident counts once per rule.
        </div>
        {error && <ErrorBanner msg={error} />}
        {loading ? <Loading what="escalation rules" />
          : rules.length === 0 ? <Empty icon={AlertTriangle} title="No escalation rules yet" hint="Add one, e.g. notify the team lead when 80% of the SLA is used." />
          : (
            <Table head={["Order", "Rule", "Applies to", "When", "Then", "Status", ""]}>
              {rules.map((r) => (
                <tr key={r.id} className="hover:bg-[#F9FAFC]">
                  <td className="px-4 py-2.5 text-[12.5px] text-[#64748B]">{r.sort_order}</td>
                  <td className="px-4 py-2.5 font-medium">{r.name}</td>
                  <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">
                    {[PROCESSES.find((p) => p[0] === r.process)?.[1], prioName(r.priority_id)].filter(Boolean).join(" · ") || "All tickets"}
                  </td>
                  <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{whenText(r)}</td>
                  <td className="max-w-[320px] px-4 py-2.5 text-[12.5px] text-[#475569]">{describe(r, teamList, roleList)}</td>
                  <td className="px-4 py-2.5"><Chip value={r.enabled ? "Enabled" : "Disabled"} map={{ Enabled: "bg-emerald-50 text-emerald-700", Disabled: "bg-slate-100 text-slate-500" }} /></td>
                  <td className="px-4 py-2.5">
                    <div className="flex justify-end gap-1">
                      <button aria-label={`Edit ${r.name}`} onClick={() => setEdit(r)} className="grid h-7 w-7 place-items-center rounded-lg text-[#64748B] hover:bg-[#F6F7FB]"><Pencil size={14} /></button>
                      <button aria-label={`Delete ${r.name}`} disabled={del.pending === String(r.id)}
                        onClick={() => del.run(String(r.id), r.name, () => hdCall("delete", `${R}/${r.id}`), reload)}
                        className="grid h-7 w-7 place-items-center rounded-lg text-rose-500 hover:bg-rose-50 disabled:opacity-40"><Trash2 size={14} /></button>
                    </div>
                  </td>
                </tr>
              ))}
            </Table>
          )}
      </Section>
      {edit && <RuleEditor rule={edit} teams={teamList} roles={roleList} priorities={prios.data?.priorities || []}
        onClose={() => setEdit(null)} onSaved={() => { setEdit(null); reload(); }} />}
    </div>
  );
}

function RuleEditor({ rule, teams, roles, priorities, onClose, onSaved }: {
  rule: Rule; teams: any[]; roles: any[]; priorities: any[]; onClose: () => void; onSaved: () => void;
}) {
  const [f, setF] = useState<Rule>(rule);
  const [emails, setEmails] = useState((rule.notify_emails || []).join(", "));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const set = (patch: Partial<Rule>) => setF((x) => ({ ...x, ...patch }));
  const cond = CONDITIONS.find((c) => c.v === f.condition_type) || CONDITIONS[0];
  const cluster = f.condition_type === CLUSTER;
  const pickCondition = (v: string) => {
    if (v !== CLUSTER) return set({ condition_type: v });
    const n = Math.round(Number(f.condition_value));
    set({ condition_type: v, process: "incident", condition_value: n >= 2 && n <= 1000 ? n : 3,
      cluster_window_minutes: f.cluster_window_minutes || 30, cluster_action: f.cluster_action || "suggest" });
  };

  const save = async () => {
    if (!f.name.trim()) return setErr("Give the rule a name.");
    if (cond.unit && !(Number(f.condition_value) > 0)) return setErr("Enter a value above 0 for the condition.");
    if (cluster && (!Number.isInteger(Number(f.condition_value)) || Number(f.condition_value) < 2)) return setErr("Similar incidents: N must be a whole number of 2 or more.");
    if (cluster && !(Number(f.cluster_window_minutes) > 0)) return setErr("Similar incidents: set the time window in minutes.");
    setBusy(true); setErr(null);
    const body = {
      ...f, name: f.name.trim(), condition_value: cond.unit ? Number(f.condition_value) : 0,
      notify_emails: emails.split(/[,\s]+/).map((e) => e.trim()).filter(Boolean),
      escalation_reason: f.escalation_reason?.trim() || null,
    };
    delete (body as any).id; delete (body as any).modified;
    const r = rule.id ? await hdCall("put", `${R}/${rule.id}`, body) : await hdCall("post", R, body);
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Save failed.");
  };

  return (
    <Modal open fullscreen onClose={() => !busy && onClose()} title={rule.id ? `Edit rule: ${rule.name}` : "New escalation rule"}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" busy={busy} onClick={save}>{rule.id ? "Save changes" : "Create rule"}</Btn></>}>
      <FormError msg={err} />
      <div className="mx-auto flex max-w-3xl flex-col gap-5">
        <div className="grid gap-3.5 sm:grid-cols-[1fr_120px]">
          <Field label="Name" required><Input value={f.name} maxLength={120} onChange={(e) => set({ name: e.target.value })} placeholder="e.g. Warn lead at 80% SLA" autoFocus /></Field>
          <Field label="Order" hint="Lower runs first"><Input type="number" min={0} value={f.sort_order} onChange={(e) => set({ sort_order: Number(e.target.value) || 0 })} /></Field>
        </div>
        <AiSuggest form="escalation_rule" text={{ name: f.name }} obj={f} keys={["condition_type", "condition_value", "process", "priority_id", "reassign_team_id", "raise_priority", "mark_escalated"]} patch={set} />
        <Toggle checked={f.enabled} onChange={(v) => set({ enabled: v })} label="Enabled" />

        <fieldset className="rounded-xl border border-[#E2E5EC] p-4">
          <legend className="px-1 text-[12px] font-semibold text-[#475569]">Applies to</legend>
          <div className="grid gap-3.5 sm:grid-cols-2">
            <Field label="Process">
              <Select value={f.process || ""} disabled={cluster} onChange={(e) => set({ process: e.target.value || null })}>
                <option value="">Any process</option>
                {PROCESSES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
              </Select>
            </Field>
            <Field label="Priority">
              <Select value={f.priority_id ?? ""} onChange={(e) => set({ priority_id: e.target.value ? Number(e.target.value) : null })}>
                <option value="">Any priority</option>
                {priorities.map((p) => <option key={p.id} value={p.id}>{p.name || p.level}</option>)}
              </Select>
            </Field>
          </div>
        </fieldset>

        <fieldset className="rounded-xl border border-[#E2E5EC] p-4">
          <legend className="px-1 text-[12px] font-semibold text-[#475569]">When</legend>
          <div className="grid gap-3.5 sm:grid-cols-[1fr_160px]">
            <Field label="Condition">
              <Select value={f.condition_type} onChange={(e) => pickCondition(e.target.value)}>
                {CONDITIONS.map((c) => <option key={c.v} value={c.v}>{c.l}{c.unit ? ` … ${c.unit}` : ""}</option>)}
              </Select>
            </Field>
            {cond.unit && (
              <Field label={cond.unit === "%" ? "Percent" : cond.unit[0].toUpperCase() + cond.unit.slice(1)}>
                <Input type="number" min={cluster ? 2 : 1} value={f.condition_value} onChange={(e) => set({ condition_value: Number(e.target.value) })} />
              </Field>
            )}
          </div>
          {cluster && (
            <div className="mt-3.5 grid gap-3.5 sm:grid-cols-[160px_1fr]">
              <Field label="Within (minutes)"><Input type="number" min={1} max={10080} value={f.cluster_window_minutes ?? ""} onChange={(e) => set({ cluster_window_minutes: e.target.value ? Number(e.target.value) : null })} /></Field>
              <p className="m-0 self-end pb-1 text-[12px] text-[#64748B]">Counts open incidents created in this window with the same category and the same CI, business service or location.</p>
            </div>
          )}
        </fieldset>

        <fieldset className="rounded-xl border border-[#E2E5EC] p-4">
          <legend className="px-1 text-[12px] font-semibold text-[#475569]">{cluster ? "Then" : "Then (pick at least one)"}</legend>
          <div className="flex flex-col gap-3.5">
            {cluster && (
              <Field label="Do this" hint="The incident's team lead is always told; the notify options below add more people.">
                <Select value={f.cluster_action || "suggest"} onChange={(e) => set({ cluster_action: e.target.value })}>
                  <option value="suggest">Suggest a major incident (banner on the newest ticket + bell to the team lead)</option>
                  <option value="declare">Declare a major incident automatically and link the others</option>
                </Select>
              </Field>
            )}
            <div className="flex flex-wrap gap-5">
              <Toggle checked={f.notify_assignee} onChange={(v) => set({ notify_assignee: v })} label="Notify the assignee" />
              <Toggle checked={f.notify_team_lead} onChange={(v) => set({ notify_team_lead: v })} label="Notify the team lead" />
            </div>
            <div className="grid gap-3.5 sm:grid-cols-2">
              <Field label="Also notify these users" hint="Emails, comma separated (max 20)">
                <Input value={emails} onChange={(e) => setEmails(e.target.value)} placeholder="manager@company.com" />
              </Field>
              <Field label="Also notify everyone with role" hint="Roles from Governance → Roles">
                <Select value={f.notify_role || ""} onChange={(e) => set({ notify_role: e.target.value || null })}>
                  <option value="">— None —</option>
                  {roles.map((r) => <option key={r.code} value={r.code}>{r.name}</option>)}
                </Select>
              </Field>
              {!cluster && <Field label="Reassign to team">
                <Select value={f.reassign_team_id ?? ""} onChange={(e) => set({ reassign_team_id: e.target.value ? Number(e.target.value) : null })}>
                  <option value="">— Keep the team —</option>
                  {teams.filter((t) => !t.disabled).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                </Select>
              </Field>}
            </div>
            {!cluster && <div className="flex flex-wrap gap-5">
              <Toggle checked={f.raise_priority} onChange={(v) => set({ raise_priority: v })} label="Raise priority one step" />
              <Toggle checked={f.mark_escalated} onChange={(v) => set({ mark_escalated: v })} label="Mark as escalated" />
              <Toggle checked={f.open_major_incident} onChange={(v) => set({ open_major_incident: v })} label="Open a major incident" />
            </div>}
            {!cluster && f.mark_escalated && (
              <Field label="Escalation reason" hint="Stored on the ticket">
                <Textarea value={f.escalation_reason || ""} maxLength={500} onChange={(e) => set({ escalation_reason: e.target.value })} />
              </Field>
            )}
          </div>
        </fieldset>
      </div>
    </Modal>
  );
}
