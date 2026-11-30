"use client";

import { useMemo, useState } from "react";
import {
  ShieldCheck, Layers, Timer, Flag, GitBranch, AlertTriangle, Users, Network, Building2, KeyRound,
  Pencil, Trash2, Plus, ArrowRight, Archive, Gauge, type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { RefreshBtn, Empty, Table, useHd } from "../../_ui";
import { EmptyCta, KpiStrip, KpiTile } from "../../_kit";
import { humanize, impactUrgency } from "@/lib/hdFormat";
import { Btn, Field, FormError, Input, Modal, Section, Select, Textarea, Toggle } from "../../_admin";
import { KpisTab } from "./_kpis";
import { HowThisWorks } from "../../_how";
import { AiSuggest } from "../../_ai_assist";
import { confirmDialog } from "../../_confirm";
import { useQueryParam } from "@/lib/useQueryParam";
import {
  AddLevel, AxisAdders, EmptyAction, G, Gate, IconBtn, MatrixGrid, Muted, Pill, call, toList, useAct, useSave,
} from "./_gov_ui";
import { axisOf, levelLabel } from "./_gov_order";
import { RiskMatrixTab } from "./_risk";
import { CabTab } from "./_cab";
import { CategoriesTab } from "./_categories";
import { RolesTab, SupportGroupsTab } from "./_org";

// Help Desk governance + org-mapping admin: the ITSM rules (priority matrix, SLA
// targets, change types, risk matrix, CAB model, state transitions, incident
// categories) and the org mappings (departments, roles, support groups).
// Every tab owns its own fetch, so only the open tab hits the backend.

export const PROCESSES: [string, string][] = [
  ["incident", "Incident"], ["problem", "Problem"], ["change", "Change"], ["service_request", "Service request"],
];
const procLabel = (p?: string | null) => PROCESSES.find((x) => x[0] === p)?.[1] || p || "Not set";

// ════════════════════════════════════════════════════════════════════════════
// 1. Priority matrix
function PriorityMatrixTab() {
  const hd = useHd<any>(`${G}/priority-matrix`);
  const pri = useHd<any>("/helpdesk/priorities");
  const { err, busy, act } = useAct(hd.reload);
  const [extraImpacts, setExtraImpacts] = useState<string[]>([]);
  const [extraUrgencies, setExtraUrgencies] = useState<string[]>([]);

  const cells: any[] = toList(hd.data, "cells");
  const priorities: any[] = toList(pri.data, "priorities").filter((p) => !p.disabled);
  const impacts = useMemo(() => axisOf([...cells.map((c) => c.impact), ...extraImpacts], ["low", "medium", "high"]), [cells, extraImpacts]);
  const urgencies = useMemo(() => axisOf([...cells.map((c) => c.urgency), ...extraUrgencies], ["low", "medium", "high"]), [cells, extraUrgencies]);
  const find = (i: string, u: string) => cells.find((c) => c.impact === i && c.urgency === u);

  const change = (i: string, u: string, val: string) => {
    const existing = find(i, u);
    const key = `${i}|${u}`;
    if (!val) {
      if (existing) act(key, () => call("delete", `${G}/priority-matrix/${existing.id}`));
      return;
    }
    act(key, () => call("put", `${G}/priority-matrix`, { impact: i, urgency: u, priority_id: Number(val) }));
  };

  const total = impacts.length * urgencies.length;
  const set = impacts.reduce((n, i) => n + urgencies.filter((u) => find(i, u)).length, 0);
  const used = new Set(cells.map((c) => c.priority_id)).size;
  return (
    <Section title="Priority matrix" description="Which priority a ticket gets from its impact and urgency. Changing a cell saves immediately."
      action={<div className="flex items-center gap-2">
        <RefreshBtn onClick={hd.reload} loading={hd.loading} />
        <Link href="/helpdesk/settings/priorities" className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-[13px] font-medium text-slate-700 hover:bg-slate-50">Edit priorities <ArrowRight size={14} /></Link>
      </div>}>
      <HowThisWorks id="gov-priority-matrix">
        When a ticket is raised with an impact and an urgency, this grid picks its priority (P1 – Critical … P5 – Planning).
        The priority names and their SLA times are set once, in{" "}
        <Link href="/helpdesk/settings/priorities" className="font-semibold text-[#005B96] hover:underline">Settings → Priorities</Link> and{" "}
        <Link href="/helpdesk/settings/sla" className="font-semibold text-[#005B96] hover:underline">Settings → SLA policies</Link>.
        A combination left as Not set uses the standard ITIL priority for that impact and urgency.
      </HowThisWorks>
      {!hd.loading && !hd.error && (
        <KpiStrip>
          <KpiTile label="Combinations set" value={`${set} of ${total}`} tone={set < total ? "warn" : "good"}
            sub={set < total ? `${total - set} not set` : "every combination has a priority"}
            hint="Impact × urgency cells that have a priority. The grid is below." onClick={() => document.getElementById("priority-grid")?.scrollIntoView({ behavior: "smooth" })} />
          <KpiTile label="Priorities used" value={`${used} of ${priorities.length}`} sub="active priorities in the grid"
            hint="Active priorities that at least one cell gives. Opens Settings → Priorities." href="/helpdesk/settings/priorities" />
          <KpiTile label="Impact levels" value={impacts.length} sub={impacts.map(levelLabel).join(", ")}
            hint="Rows of the grid. Add a level under the grid." onClick={() => document.getElementById("priority-grid")?.scrollIntoView({ behavior: "smooth" })} />
          <KpiTile label="Urgency levels" value={urgencies.length} sub={urgencies.map(levelLabel).join(", ")}
            hint="Columns of the grid. Add a level under the grid." onClick={() => document.getElementById("priority-grid")?.scrollIntoView({ behavior: "smooth" })} />
        </KpiStrip>
      )}
      <div id="priority-grid" />
      {err && <FormError msg={err} />}
      <Gate hd={hd} what="priority matrix">
        {priorities.length === 0 && !pri.loading ? (
          <EmptyCta icon={Layers} title="No priorities yet" hint="The grid maps impact and urgency to a priority, so create the priorities first."
            action={<Link href="/helpdesk/settings/priorities" className="inline-flex h-8 items-center rounded-lg bg-[#005B96] px-3 text-[13px] font-medium text-white hover:opacity-90">Open Settings → Priorities</Link>} />
        ) : (
          <>
            <MatrixGrid rows={impacts} cols={urgencies} rowLabel="Impact" colLabel="Urgency"
              cell={(i, u) => {
                const c = find(i, u);
                return (
                  <Select value={c ? String(c.priority_id) : ""} disabled={busy === `${i}|${u}`}
                    aria-label={`Priority for ${impactUrgency(i, u)}`}
                    onChange={(e) => change(i, u, e.target.value)}>
                    <option value="">Not set</option>
                    {priorities.map((p) => <option key={p.id} value={String(p.id)}>{p.name || humanize(p.level)}</option>)}
                    {c && !priorities.some((p) => p.id === c.priority_id) && (
                      <option value={String(c.priority_id)}>{c.priority || `#${c.priority_id}`}</option>
                    )}
                  </Select>
                );
              }} />
            <AxisAdders>
              <AddLevel label="Add impact level" onAdd={(v) => setExtraImpacts((x) => [...x, v])} />
              <AddLevel label="Add urgency level" onAdd={(v) => setExtraUrgencies((x) => [...x, v])} />
            </AxisAdders>
          </>
        )}
      </Gate>
    </Section>
  );
}

// ════════════════════════════════════════════════════════════════════════════
// 3. Change types
function ChangeTypeModal({ type, onClose, onSaved }: { type: any | null; onClose: () => void; onSaved: () => void }) {
  const [code, setCode] = useState(type?.code || "");
  const [name, setName] = useState(type?.name || "");
  const [description, setDescription] = useState(type?.description || "");
  const [requiresCab, setRequiresCab] = useState<boolean>(type ? !!type.requires_cab : true);
  const [autoApprove, setAutoApprove] = useState<boolean>(type ? !!type.auto_approve : false);
  const { saving, err, save } = useSave(onSaved);
  const submit = () => save(() => type
    ? call("patch", `${G}/change-types/${type.id}`, { name: name.trim(), description: description.trim() || null, requires_cab: requiresCab, auto_approve: autoApprove })
    : call("post", `${G}/change-types`, { code: code.trim(), name: name.trim(), description: description.trim() || null, requires_cab: requiresCab, auto_approve: autoApprove }));
  return (
    <Modal open onClose={onClose} title={type ? "Edit change type" : "New change type"}
      footer={<>
        <Btn onClick={onClose}>Cancel</Btn>
        <Btn variant="primary" busy={saving} onClick={submit} disabled={!name.trim() || (!type && !code.trim())}>{type ? "Save changes" : "Create type"}</Btn>
      </>}>
      <FormError msg={err} />
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Code" required hint={type ? "The code is fixed once created." : undefined}>
          <Input value={code} onChange={(e) => setCode(e.target.value)} disabled={!!type} placeholder="e.g. STD" />
        </Field>
        <Field label="Name" required><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Standard" /></Field>
      </div>
      <div className="mt-3"><Field label="Description"><Textarea value={description} onChange={(e) => setDescription(e.target.value)} /></Field></div>
      <div className="mt-3"><AiSuggest form="change_type" text={{ name, code }} fields={{ description: [description, setDescription] }} /></div>
      <div className="mt-3 flex flex-wrap gap-6">
        <Toggle checked={requiresCab} onChange={setRequiresCab} label="Requires CAB review" />
        <Toggle checked={autoApprove} onChange={setAutoApprove} label="Auto-approve" />
      </div>
    </Modal>
  );
}

function ChangeTypesTab() {
  const hd = useHd<any>(`${G}/change-types`);
  const { err, busy, act } = useAct(hd.reload);
  const [edit, setEdit] = useState<{ type: any | null } | null>(null);
  const types: any[] = toList(hd.data, "change_types");
  return (
    <Section title="Change types" description="How each kind of change is governed. Toggle approval behaviour inline."
      action={<div className="flex items-center gap-2">
        <RefreshBtn onClick={hd.reload} loading={hd.loading} />
        <Btn variant="primary" icon={<Plus size={14} />} onClick={() => setEdit({ type: null })}>New type</Btn>
      </div>}>
      {err && <FormError msg={err} />}
      <Gate hd={hd} what="change types">
        {types.length === 0 ? (
          <EmptyAction icon={GitBranch} title="No change types yet — add your first"
            hint="Add a change type such as Standard, Normal or Emergency."
            action={<Btn variant="primary" icon={<Plus size={14} />} onClick={() => setEdit({ type: null })}>New type</Btn>} />
        ) : (
          <Table head={["Code", "Name", "Requires CAB", "Auto-approve", "Description", ""]}>
            {types.map((t) => (
              <tr key={t.id} className="hover:bg-slate-50/60">
                <td className="px-4 py-2.5 font-mono text-xs text-slate-600">{t.code}</td>
                <td className="px-4 py-2.5 font-medium text-[var(--color-text)]">{t.name}</td>
                <td className="px-4 py-2.5">
                  <Toggle checked={!!t.requires_cab} label={t.requires_cab ? "Yes" : "No"} onChange={(v) => act(`cab${t.id}`, () => call("patch", `${G}/change-types/${t.id}`, { requires_cab: v }))} />
                </td>
                <td className="px-4 py-2.5">
                  <Toggle checked={!!t.auto_approve} label={t.auto_approve ? "Yes" : "No"} onChange={(v) => act(`aa${t.id}`, () => call("patch", `${G}/change-types/${t.id}`, { auto_approve: v }))} />
                </td>
                <td className="max-w-[320px] truncate px-4 py-2.5 text-slate-500" title={t.description || ""}>{t.description || <Muted>No description</Muted>}</td>
                <td className="px-4 py-2.5">
                  <div className="flex justify-end gap-1">
                    <IconBtn title="Edit" disabled={busy === `cab${t.id}` || busy === `aa${t.id}`} onClick={() => setEdit({ type: t })}><Pencil size={14} /></IconBtn>
                  </div>
                </td>
              </tr>
            ))}
          </Table>
        )}
      </Gate>
      {edit && <ChangeTypeModal type={edit.type} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); hd.reload(); }} />}
    </Section>
  );
}

// ════════════════════════════════════════════════════════════════════════════
// 6. State transitions
function TransitionsTab() {
  const [proc, setProc] = useQueryParam("process", "incident", PROCESSES.map(([v]) => v)); // reload/Back keep the process
  const hd = useHd<any>(`${G}/transitions?process=${encodeURIComponent(proc)}`);
  const st = useHd<any>("/helpdesk/ticket-statuses");
  const { err, busy, act } = useAct(hd.reload);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [guard, setGuard] = useState("");
  const [role, setRole] = useState("");
  const transitions: any[] = toList(hd.data, "transitions");
  const statuses: any[] = toList(st.data, "ticket_statuses").filter((s) => s.enabled !== false);

  const add = async () => {
    const ok = await act("add", () => call("post", `${G}/transitions`, {
      process: proc, from_status_id: Number(from), to_status_id: Number(to),
      guard: guard.trim() || null, required_role: role.trim() || null,
    }));
    if (ok) { setGuard(""); setRole(""); }
  };
  const remove = async (t: any) => {
    if (!(await confirmDialog({ message: `Remove the transition ${t.from_status || "?"} → ${t.to_status || "?"}?`, confirmLabel: "Remove", danger: true }))) return;
    act(`del${t.id}`, () => call("delete", `${G}/transitions/${t.id}`));
  };

  return (
    <Section title="State transitions" description="Which status moves are allowed in each process lifecycle."
      action={<div className="flex items-center gap-2">
        <Select value={proc} onChange={(e) => setProc(e.target.value, { replace: true })} className="!w-44" aria-label="Process">
          {PROCESSES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </Select>
        <RefreshBtn onClick={hd.reload} loading={hd.loading} />
      </div>}>
      {err && <FormError msg={err} />}
      <div className="rounded-xl border border-slate-200 bg-slate-50/50 p-4">
        <div className="mb-3 flex items-center gap-2 text-sm font-semibold text-[var(--color-text)]">
          <Plus size={14} className="text-[var(--color-base)]" /> Add a {procLabel(proc).toLowerCase()} transition
        </div>
        <div className="grid gap-3 md:grid-cols-5">
          <Field label="From status" required>
            <Select value={from} onChange={(e) => setFrom(e.target.value)}>
              <option value="">Select…</option>
              {statuses.map((s) => <option key={s.name} value={s.name}>{s.label_agent}</option>)}
            </Select>
          </Field>
          <Field label="To status" required>
            <Select value={to} onChange={(e) => setTo(e.target.value)}>
              <option value="">Select…</option>
              {statuses.map((s) => <option key={s.name} value={s.name}>{s.label_agent}</option>)}
            </Select>
          </Field>
          <Field label="Guard"><Input value={guard} onChange={(e) => setGuard(e.target.value)} placeholder="optional condition" /></Field>
          <Field label="Required role"><Input value={role} onChange={(e) => setRole(e.target.value)} placeholder="optional role" /></Field>
          <div className="flex items-end">
            <Btn variant="primary" icon={<Plus size={14} />} busy={busy === "add"} disabled={!from || !to} onClick={add} className="w-full">Add transition</Btn>
          </div>
        </div>
      </div>
      <Gate hd={hd} what="transitions">
        {transitions.length === 0 ? <Empty icon={ArrowRight} title={`No ${procLabel(proc).toLowerCase()} transitions`} hint="Add the allowed status moves above." /> : (
          <Table head={["From", "", "To", "Guard", "Required role", ""]}>
            {transitions.map((t) => (
              <tr key={t.id} className="hover:bg-slate-50/60">
                <td className="px-4 py-2.5"><span className="inline-flex rounded-md bg-slate-100 px-2 py-0.5 font-medium text-[var(--color-text)]">{t.from_status || `#${t.from_status_id}`}</span></td>
                <td className="w-8 px-0 text-slate-300"><ArrowRight size={14} aria-label="moves to" /></td>
                <td className="px-4 py-2.5"><span className="inline-flex rounded-md bg-[var(--color-base)]/10 px-2 py-0.5 font-medium text-[var(--color-base)]">{t.to_status || `#${t.to_status_id}`}</span></td>
                <td className="px-4 py-2.5 text-slate-600">{t.guard || <Muted>No condition</Muted>}</td>
                <td className="px-4 py-2.5 text-slate-600">{t.required_role ? humanize(t.required_role) : <Muted>Any role</Muted>}</td>
                <td className="px-4 py-2.5">
                  <div className="flex justify-end">
                    <IconBtn title="Remove" danger disabled={busy === `del${t.id}`} onClick={() => remove(t)}><Trash2 size={14} /></IconBtn>
                  </div>
                </td>
              </tr>
            ))}
          </Table>
        )}
      </Gate>
    </Section>
  );
}

// ════════════════════════════════════════════════════════════════════════════
// 8. Departments
function DepartmentModal({ dept, teams, onClose, onSaved }: { dept: any | null; teams: any[]; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(dept?.name || "");
  const [code, setCode] = useState(dept?.code || "");
  const [description, setDescription] = useState(dept?.description || "");
  const [teamId, setTeamId] = useState(dept?.default_team_id != null ? String(dept.default_team_id) : "");
  const [enabled, setEnabled] = useState<boolean>(dept ? !!dept.enabled : true);
  const { saving, err, save } = useSave(onSaved);
  const submit = () => save(() => {
    const body: Record<string, unknown> = {
      name: name.trim(), code: code.trim() || null, description: description.trim() || null,
      default_team_id: teamId ? Number(teamId) : null,
    };
    if (dept) { body.enabled = enabled; return call("patch", `${G}/departments/${dept.id}`, body); }
    return call("post", `${G}/departments`, body);
  });
  return (
    <Modal open onClose={onClose} title={dept ? "Edit department" : "New department"}
      footer={<>
        <Btn onClick={onClose}>Cancel</Btn>
        <Btn variant="primary" busy={saving} onClick={submit} disabled={!name.trim()}>{dept ? "Save changes" : "Create department"}</Btn>
      </>}>
      <FormError msg={err} />
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Name" required><Input value={name} onChange={(e) => setName(e.target.value)} /></Field>
        <Field label="Code"><Input value={code} onChange={(e) => setCode(e.target.value)} placeholder="e.g. IT" /></Field>
      </div>
      <div className="mt-3">
        <Field label="Default team" hint="Tickets routed to this department are assigned to this team by default.">
          <Select value={teamId} onChange={(e) => setTeamId(e.target.value)}>
            <option value="">No default team</option>
            {teams.map((t) => <option key={t.id} value={String(t.id)}>{t.team_name || t.name}{t.disabled ? " (inactive)" : ""}</option>)}
          </Select>
        </Field>
      </div>
      <div className="mt-3"><Field label="Description"><Textarea value={description} onChange={(e) => setDescription(e.target.value)} /></Field></div>
      <div className="mt-3"><AiSuggest form="department" text={{ name, description }} fields={{ description: [description, setDescription], default_team: [teamId, setTeamId] }} /></div>
      {dept && <div className="mt-3"><Toggle checked={enabled} onChange={setEnabled} label="Enabled" /></div>}
    </Modal>
  );
}

function DepartmentsTab() {
  const hd = useHd<any>(`${G}/departments`);
  const tm = useHd<any>("/helpdesk/teams");
  const { err, busy, act } = useAct(hd.reload);
  const [edit, setEdit] = useState<{ dept: any | null } | null>(null);
  const depts: any[] = toList(hd.data, "departments");
  const teams: any[] = toList(tm.data, "teams");
  const retire = async (d: any) => {
    if (!(await confirmDialog({ message: `Retire the department “${d.name}”? Historic tickets keep it; it is no longer offered for new tickets.`, confirmLabel: "Retire", danger: true }))) return;
    act(`ret${d.id}`, () => call("post", `${G}/departments/${d.id}/retire`));
  };
  return (
    <Section title="Departments" description="Service departments tickets can be routed to, each with an optional default team."
      action={<div className="flex items-center gap-2">
        <RefreshBtn onClick={hd.reload} loading={hd.loading} />
        <Btn variant="primary" icon={<Plus size={14} />} onClick={() => setEdit({ dept: null })}>New department</Btn>
      </div>}>
      <HowThisWorks id="gov-departments">
        A department is what a requester or agent picks when raising a ticket (Sales, Finance, IT...). Give each one a
        default team: a new ticket for that department is put on that team, then auto-assignment picks one of the
        team&apos;s active agents. A team picked by hand on the New ticket form wins over the department&apos;s default.
        Changing the default team only affects tickets raised after you save. Teams are managed in Administration → Teams.
        Retiring a department hides it from new tickets; tickets that already have it keep it.
      </HowThisWorks>
      {err && <FormError msg={err} />}
      <Gate hd={hd} what="departments">
        {depts.length === 0 ? (
          <EmptyAction icon={Building2} title="No departments yet — add your first"
            hint="Create a department such as IT, HR or Facilities."
            action={<Btn variant="primary" icon={<Plus size={14} />} onClick={() => setEdit({ dept: null })}>New department</Btn>} />
        ) : (
          <Table head={["Name", "Code", "Default team", "Status", ""]}>
            {depts.map((d) => (
              <tr key={d.id} className={`hover:bg-slate-50/60 ${d.enabled ? "" : "opacity-60"}`}>
                <td className="px-4 py-2.5">
                  <div className="font-medium text-[var(--color-text)]">{d.name}</div>
                  {d.description && <div className="max-w-[360px] truncate text-xs text-slate-400" title={d.description}>{d.description}</div>}
                </td>
                <td className="px-4 py-2.5 font-mono text-xs text-slate-600">{d.code || <Muted>—</Muted>}</td>
                <td className="px-4 py-2.5 text-slate-600">{d.default_team || <span className="text-amber-700">No default team</span>}</td>
                <td className="px-4 py-2.5"><Pill on={!!d.enabled} /></td>
                <td className="px-4 py-2.5">
                  <div className="flex justify-end gap-1">
                    <IconBtn title="Edit" onClick={() => setEdit({ dept: d })}><Pencil size={14} /></IconBtn>
                    {d.enabled && <IconBtn title="Retire" danger disabled={busy === `ret${d.id}`} onClick={() => retire(d)}><Archive size={14} /></IconBtn>}
                  </div>
                </td>
              </tr>
            ))}
          </Table>
        )}
      </Gate>
      {edit && <DepartmentModal dept={edit.dept} teams={teams} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); hd.reload(); }} />}
    </Section>
  );
}

// ════════════════════════════════════════════════════════════════════════════
// page

// Each section is its own sub-page: /helpdesk/admin/governance/<key> (nav in ../../_subpages.ts).
// Priorities and SLA are listed in the nav as links to Settings, where they are edited.
export const GOVERNANCE_PAGES: Record<string, () => JSX.Element> = {
  "priority-matrix": PriorityMatrixTab,
  "change-types": ChangeTypesTab,
  "risk-matrix": RiskMatrixTab,
  cab: CabTab,
  transitions: TransitionsTab,
  categories: CategoriesTab,
  kpis: KpisTab,
  departments: DepartmentsTab,
  roles: RolesTab,
  "support-groups": SupportGroupsTab,
};

export const GOVERNANCE_ICONS: Record<string, LucideIcon> = {
  "priority-matrix": Layers, priorities: Flag, sla: Timer, "change-types": GitBranch, "risk-matrix": AlertTriangle,
  cab: ShieldCheck, transitions: ArrowRight, categories: Network, kpis: Gauge, departments: Building2,
  roles: KeyRound, "support-groups": Users,
};
