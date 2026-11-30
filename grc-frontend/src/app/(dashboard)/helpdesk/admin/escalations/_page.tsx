"use client";

// Escalation rules admin. Backend: /helpdesk/admin/escalation-rules (escalation_rules.py); the KPI strip reads
// /stats (escalation_stats.py) and a tile opens its records at ?show=, so Back closes them.
// The 5-minute sweep evaluates enabled rules in order, each at most once per ticket,
// AFTER the built-in SLA-breach escalation (L1 -> L2 -> L3 via GRP-*-L<n> support
// groups), which always runs and isn't configured here.
import { useState, type ReactNode } from "react";
import Link from "next/link";
import { AlertTriangle, ChevronDown, ChevronUp, Pencil, Trash2 } from "lucide-react";
import { useQueryParam } from "@/lib/useQueryParam";
import { ErrorBanner, Loading, useHd } from "../../_ui";
import { HowThisWorks } from "../../_how";
import { Card, EmptyCta, KpiStrip, KpiTile } from "../../_kit";
import { fmtDateTime } from "../../_dates";
import {
  Btn, Field, FormError, Input, Modal, NewBtn, Select, Textarea, Toggle, hdCall, useConfirmDelete,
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

/** The rule's actions as short chips ("notify the team lead", "raise priority one step"). */
function thenChips(r: Rule, teams: any[], roles: any[]): string[] {
  const a: string[] = [];
  if (r.condition_type === CLUSTER) a.push(r.cluster_action === "declare" ? "declare a major incident and link them" : "suggest a major incident");
  const who = [r.notify_assignee && "the assignee", r.notify_team_lead && "the team lead", ...(r.notify_emails || []),
    r.notify_role && (roles.find((x) => x.code === r.notify_role)?.name || "a role")].filter(Boolean);
  if (who.length) a.push(`notify ${who.join(", ")}`);
  if (r.reassign_team_id) a.push(`move to ${teams.find((t) => t.id === r.reassign_team_id)?.name || "another team"}`);
  if (r.raise_priority) a.push("raise priority one step");
  if (r.mark_escalated) a.push("mark escalated");
  if (r.open_major_incident) a.push("open a major incident");
  return a;
}

function whenText(r: Rule): string {
  const c = CONDITIONS.find((x) => x.v === r.condition_type);
  if (!c) return "a condition this page doesn't know";
  if (r.condition_type === CLUSTER) return `${r.condition_value}+ similar incidents within ${r.cluster_window_minutes} min`;
  return (c.unit ? `${c.l} ${r.condition_value}${c.unit === "%" ? "%" : ` ${c.unit}`}` : c.l).replace(/^\w(?![A-Z])/, (x) => x.toLowerCase()); // keep acronyms: "SLA is breached"
}

type Stats = {
  window_days: number; rules_enabled: number; rules_total: number;
  escalated: { total: number; records: { name: string; subject: string; why: string[]; at: string | null }[] };
  outages: { total: number; records: { name: string; subject: string; incidents: number; status: string; rule: string | null; at: string | null }[] };
};
const SHOW = ["all", "enabled", "escalated", "outages"] as const;
type Show = (typeof SHOW)[number];
const putBody = (r: Rule) => { const b: any = { ...r }; delete b.id; delete b.modified; return b; };
const ordinal = (n: number) => `${n}${n % 100 >= 11 && n % 100 <= 13 ? "th" : ["th", "st", "nd", "rd"][n % 10] || "th"}`;

export default function EscalationRulesPage() {
  const { data, loading, error, reload } = useHd<{ rules: Rule[] }>(R);
  const stats = useHd<Stats>(`${R}/stats`);
  const teams = useHd<{ teams: any[] }>("/helpdesk/teams");
  const prios = useHd<{ priorities: any[] }>("/helpdesk/priorities");
  const roles = useHd<{ roles: any[] }>("/helpdesk/admin/governance/roles");
  const [show, setShow] = useQueryParam<Show>("show", "all", SHOW);
  const [edit, setEdit] = useState<Rule | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const del = useConfirmDelete();
  const rules = data?.rules || [];
  const teamList = teams.data?.teams || [];
  const roleList = roles.data?.roles || [];
  const prioName = (id: number | null) => (prios.data?.priorities || []).find((p) => p.id === id)?.name;
  const st = stats.data;
  const refresh = () => { reload(); stats.reload(); };
  const toggleShow = (v: Show) => setShow(show === v ? "all" : v);

  // the same PUT the editor sends, so every server check still applies
  const put = async (changes: { r: Rule; patch: Partial<Rule> }[]) => {
    setBusy(true); setErr(null);
    for (const { r, patch } of changes) {
      const res = await hdCall("put", `${R}/${r.id}`, putBody({ ...r, ...patch }));
      if (!res.ok) { setErr(res.error || "That change didn't save. Please try again."); break; }
    }
    setBusy(false); reload();
  };
  // move a rule one place: renumber 10, 20, 30… and save only the rules whose order changed
  const move = (i: number, dir: -1 | 1) => {
    const order = [...rules];
    [order[i], order[i + dir]] = [order[i + dir], order[i]];
    void put(order.map((r, k) => ({ r, patch: { sort_order: (k + 1) * 10 } })).filter((c) => c.r.sort_order !== c.patch.sort_order));
  };
  const shown = show === "enabled" ? rules.filter((r) => r.enabled) : rules;
  const newRule = () => setEdit({ ...BLANK, sort_order: (rules.length + 1) * 10 });

  return (
    <div className="flex flex-col gap-3 text-[#0F172A]">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <h2 className="m-0 text-[15.5px] font-semibold">Escalation rules</h2>
          <p className="m-0 text-[12.5px] text-[#64748B]">Extra rules that notify, reassign or raise a ticket when it ages, sits unassigned or runs out of SLA time.</p>
        </div>
        <NewBtn label="New rule" onClick={newRule} />
      </header>
      <HowThisWorks id="hd-escalations">
        <ul className="m-0 flex list-disc flex-col gap-1 pl-4">
          <li>Built in, always on: a missed SLA deadline moves the ticket up the support tiers L1 → L2 → L3.</li>
          <li>The rules below run every 5 minutes, top to bottom; each rule acts on a ticket at most once.</li>
          <li>Outage detection: a “Similar incidents reach” rule spots one outage that is producing many tickets.</li>
        </ul>
      </HowThisWorks>

      <KpiStrip>
        <KpiTile label="Rules enabled" value={loading ? "…" : rules.filter((r) => r.enabled).length}
          sub={`of ${rules.length} ${rules.length === 1 ? "rule" : "rules"}`} hint="Show only the enabled rules" onClick={() => toggleShow("enabled")} />
        <KpiTile label="Tickets escalated" value={st ? st.escalated.total : "…"} sub={`last ${st?.window_days ?? 7} days`}
          tone={st?.escalated.total ? "warn" : "default"} hint="Tickets moved up a tier or acted on by a rule: open the list" onClick={() => toggleShow("escalated")} />
        <KpiTile label="Outages detected" value={st ? st.outages.total : "…"} sub={`last ${st?.window_days ?? 7} days`}
          tone={st?.outages.total ? "bad" : "default"} hint="Groups of similar incidents found by a rule: open the list" onClick={() => toggleShow("outages")} />
        <KpiTile label="Checked every" value="5 min" sub="top to bottom" hint="Show all rules" onClick={() => setShow("all")} />
      </KpiStrip>

      {stats.error && <ErrorBanner msg="The escalation numbers couldn't be loaded. The rules below are unaffected." />}
      {show === "escalated" && st && <Records title={`Tickets escalated in the last ${st.window_days} days`} count={st.escalated.total}
        empty="No ticket was escalated in this period." onClose={() => setShow("all")}
        rows={st.escalated.records.map((x) => ({ name: x.name, subject: x.subject, meta: x.why.join(" · "), at: x.at }))} />}
      {show === "outages" && st && <Records title={`Outages detected in the last ${st.window_days} days`} count={st.outages.total}
        empty="No group of similar incidents was found in this period." onClose={() => setShow("all")}
        rows={st.outages.records.map((x) => ({ name: x.name, subject: x.subject, meta: `${x.incidents} incidents · ${x.status}${x.rule ? ` · ${x.rule}` : ""}`, at: x.at }))} />}

      {(error || err) && <ErrorBanner msg={err || "The escalation rules couldn't be loaded. Please refresh the page."} />}
      {loading ? <Loading what="escalation rules" />
        : rules.length === 0 ? <EmptyCta icon={AlertTriangle} title="No escalation rules yet"
            hint="The built-in tier escalation still runs. Add a rule, e.g. notify the team lead when 80% of the SLA is used."
            action={<NewBtn label="New rule" onClick={newRule} />} />
        : (
          <div className="flex flex-col gap-2">
            {show === "enabled" && (
              <div className="text-[12px] text-[#64748B]">Showing the {shown.length} enabled {shown.length === 1 ? "rule" : "rules"}.{" "}
                <button type="button" className="font-semibold text-[#005B96] hover:underline" onClick={() => setShow("all")}>Show all</button></div>
            )}
            {shown.map((r) => {
              const i = rules.indexOf(r);
              const scope = [PROCESSES.find((p) => p[0] === r.process)?.[1], prioName(r.priority_id)].filter(Boolean).join(" · ") || "every ticket";
              return (
                <div key={r.id} className={`flex items-start gap-2 rounded-xl border border-[#E2E5EC] px-3 py-2.5 ${r.enabled ? "bg-white" : "bg-[#FAFBFD]"}`}>
                  <div className="flex flex-col items-center gap-0.5">
                    <button type="button" aria-label={`Move ${r.name} up`} title="Run earlier" disabled={i === 0 || busy} onClick={() => move(i, -1)}
                      className="grid h-5 w-6 place-items-center rounded text-[#64748B] hover:bg-[#F6F7FB] disabled:opacity-30"><ChevronUp size={14} /></button>
                    <span className="text-[11px] font-bold text-[#94A3B8]" title={`Runs ${ordinal(i + 1)}`}>{i + 1}</span>
                    <button type="button" aria-label={`Move ${r.name} down`} title="Run later" disabled={i === rules.length - 1 || busy} onClick={() => move(i, 1)}
                      className="grid h-5 w-6 place-items-center rounded text-[#64748B] hover:bg-[#F6F7FB] disabled:opacity-30"><ChevronDown size={14} /></button>
                  </div>
                  <div className={`min-w-0 flex-1 ${r.enabled ? "" : "opacity-70"}`}>
                    <div className="flex flex-wrap items-center gap-2">
                      <button type="button" onClick={() => setEdit(r)} className="text-left text-[13.5px] font-semibold hover:text-[#005B96] hover:underline">{r.name}</button>
                      {!r.enabled && <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-semibold text-slate-500">Off</span>}
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[12.5px]">
                      <span className="font-semibold text-[#64748B]">When</span>
                      <SentenceChip tone="when">{whenText(r)}</SentenceChip>
                      <span className="text-[#64748B]">on</span>
                      <SentenceChip>{scope}</SentenceChip>
                      <span className="font-semibold text-[#64748B]">then</span>
                      {thenChips(r, teamList, roleList).map((c) => <SentenceChip key={c} tone="then">{c}</SentenceChip>)}
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    <Toggle checked={r.enabled} ariaLabel={`${r.enabled ? "Turn off" : "Turn on"} ${r.name}`}
                      onChange={(v) => { if (!busy) void put([{ r, patch: { enabled: v } }]); }} />
                    <button aria-label={`Edit ${r.name}`} onClick={() => setEdit(r)} className="grid h-7 w-7 place-items-center rounded-lg text-[#64748B] hover:bg-[#F6F7FB]"><Pencil size={14} /></button>
                    <button aria-label={`Delete ${r.name}`} disabled={del.pending === String(r.id)}
                      onClick={() => del.run(String(r.id), r.name, () => hdCall("delete", `${R}/${r.id}`), refresh)}
                      className="grid h-7 w-7 place-items-center rounded-lg text-rose-500 hover:bg-rose-50 disabled:opacity-40"><Trash2 size={14} /></button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      {edit && <RuleEditor rule={edit} teams={teamList} roles={roleList} priorities={prios.data?.priorities || []}
        onClose={() => setEdit(null)} onSaved={() => { setEdit(null); refresh(); }} />}
    </div>
  );
}

function SentenceChip({ tone, children }: { tone?: "when" | "then"; children: ReactNode }) {
  const cls = tone === "when" ? "border-amber-200 bg-amber-50 text-amber-800"
    : tone === "then" ? "border-[#005B96]/20 bg-[#005B96]/5 text-[#005B96]" : "border-[#E2E5EC] bg-[#F6F7FB] text-[#334155]";
  return <span className={`rounded-full border px-2 py-0.5 text-[12px] font-medium ${cls}`}>{children}</span>;
}

/** A KPI's records, newest first: the list total equals the tile's number. */
function Records({ title, count, rows, empty, onClose }: {
  title: string; count: number; empty: string; onClose: () => void;
  rows: { name: string; subject: string; meta: string; at: string | null }[];
}) {
  return (
    <Card title={title} subtitle={count > rows.length ? `Showing the newest ${rows.length} of ${count}` : `${count} ${count === 1 ? "ticket" : "tickets"}`}
      actions={<Btn onClick={onClose}>Close</Btn>}>
      {rows.length === 0 ? <p className="m-0 text-[12.5px] text-[#64748B]">{empty}</p> : (
        <ul className="m-0 flex list-none flex-col divide-y divide-[#EEF1F5] p-0">
          {rows.map((x) => (
            <li key={x.name} className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 py-1.5 text-[12.5px]">
              <Link href={`/helpdesk/tickets/${encodeURIComponent(x.name)}`} className="font-mono font-semibold text-[#005B96] hover:underline">#{x.name}</Link>
              <span className="min-w-0 flex-1 break-words font-medium text-[#0F172A]">{x.subject}</span>
              <span className="text-[#64748B]">{x.meta}</span>
              <span className="text-[#94A3B8]">{fmtDateTime(x.at)}</span>
            </li>
          ))}
        </ul>
      )}
    </Card>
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
      <div className="flex flex-col gap-4">
        <HowThisWorks id="hd-escalation-editor">
          <p className="m-0">The built-in SLA escalation always runs first: a missed deadline moves the ticket up the support tiers
          L1 → L2 → L3 through the support groups in Governance. Tiers are who handles the ticket, not its priority. When a tier
          move or <b>Reassign to team</b> changes the team, that team&apos;s auto-assignment picks the agent; if nobody is free, the
          ticket waits unassigned and the team lead is told.</p>
          <p className="m-0 mt-1.5"><b>Requester is VIP</b> fires once for each open ticket whose customer or contact is marked VIP.</p>
          <p className="m-0 mt-1.5"><b>Similar incidents reach</b> (outage detection): incidents are similar when they share the incident
          category and the same affected CI, business service or location. When N arrive within the window, the rule either suggests
          a major incident (a banner with one-click Declare on the newest ticket, and a bell to its team lead) or declares one
          (the oldest becomes the major incident and the rest are linked). Each incident counts once per rule.</p>
        </HowThisWorks>
        <div className="grid gap-3.5 sm:grid-cols-[1fr_120px]">
          <Field label="Name" required><Input value={f.name} maxLength={120} onChange={(e) => set({ name: e.target.value })} placeholder="e.g. Warn lead at 80% SLA" autoFocus /></Field>
          <Field label="Order" hint="Lower runs first"><Input type="number" min={0} value={f.sort_order} onChange={(e) => set({ sort_order: Number(e.target.value) || 0 })} /></Field>
        </div>
        <Toggle checked={f.enabled} onChange={(v) => set({ enabled: v })} label="Enabled" />

        <fieldset className="rounded-xl border border-[#E2E5EC] p-3">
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

        <fieldset className="rounded-xl border border-[#E2E5EC] p-3">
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

        <fieldset className="rounded-xl border border-[#E2E5EC] p-3">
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
                  <option value="">None</option>
                  {roles.map((r) => <option key={r.code} value={r.code}>{r.name}</option>)}
                </Select>
              </Field>
              {!cluster && <Field label="Reassign to team">
                <Select value={f.reassign_team_id ?? ""} onChange={(e) => set({ reassign_team_id: e.target.value ? Number(e.target.value) : null })}>
                  <option value="">Keep the team</option>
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
