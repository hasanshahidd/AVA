"use client";

/**
 * Help Desk Settings — every Help-Desk-specific admin section, each
 * self-contained (reads via useHd, mutates via hdCall), wired to the
 * /helpdesk/* endpoints. Nothing is seeded: the owner creates every department,
 * agent, status, type, priority, template, feedback option and SLA here through
 * real Create / Edit / Delete buttons.
 *
 * Teams and roles are NOT managed here — they live in AVA Administration
 * (Role Management / Teams). The team dropdowns below read /helpdesk/teams, which
 * now sources the AVA Administration teams (grc_teams): the Help Desk USES those
 * teams for routing/assignment, it no longer keeps its own team table.
 */
import { useState } from "react";
import { Pencil, Trash2, Check, Minus } from "lucide-react";
import { Chip, Empty, ErrorBanner, Loading, Table, useHd } from "../_ui";
import {
  Modal, Field, Input, Textarea, Select, Toggle, Btn, NewBtn,
  FormError, Note, Section, hdCall, useConfirmDelete,
} from "../_admin";
import { SlaTargetsSection } from "./_sla_targets";
import { CsatFollowupCard } from "./_csat";
import { HowThisWorks } from "../_how";
import { AiSuggest } from "../_ai_assist";
import { RichEditor } from "@/components/editor/RichEditor";
import { alertDialog, confirmDialog } from "../_confirm";

// ── small shared row-action cluster ─────────────────────────────────────────
export function RowActions({ onEdit, onDelete, deleting, editDisabled, deleteDisabled, title }: {
  onEdit?: () => void; onDelete?: () => void; deleting?: boolean;
  editDisabled?: boolean; deleteDisabled?: boolean; title?: string;
}) {
  return (
    <div className="flex items-center justify-end gap-1" title={title}>
      {onEdit && (
        <button onClick={onEdit} disabled={editDisabled}
          className="grid h-7 w-7 place-items-center rounded-lg text-[#64748B] hover:bg-[#F6F7FB] disabled:opacity-40">
          <Pencil size={14} />
        </button>
      )}
      {onDelete && (
        <button onClick={onDelete} disabled={deleteDisabled || deleting}
          className="grid h-7 w-7 place-items-center rounded-lg text-rose-500 hover:bg-rose-50 disabled:opacity-40">
          <Trash2 size={14} />
        </button>
      )}
    </div>
  );
}

const yesNo = (v: boolean) =>
  v ? <Check size={14} className="text-emerald-600" /> : <Minus size={14} className="text-[#CBD5E1]" />;

// ════════════════════════════════════════════════════════════════════════════
// DEPARTMENTS  (full CRUD + default team)
// ════════════════════════════════════════════════════════════════════════════
export function DepartmentsSection() {
  const { data, loading, error, reload } = useHd<{ departments: any[] }>("/helpdesk/departments");
  const teams = useHd<{ teams: any[] }>("/helpdesk/teams");
  const [edit, setEdit] = useState<any | null>(null);
  const [open, setOpen] = useState(false);
  const del = useConfirmDelete();
  const rows = data?.departments || [];
  const teamList = teams.data?.teams || [];

  const start = (row?: any) => { setEdit(row || null); setOpen(true); };

  return (
    <Section title="Departments" description="Generic service-desk groups (Sales, Finance, IT…). Tickets routed to a department flow to its default team."
      action={<NewBtn label="New department" onClick={() => start()} />}>
      <HowThisWorks id="settings-departments">
        A department is what a requester or agent picks when raising a ticket (Sales, Finance, IT...). Give each one a
        default team: a new ticket for that department is put on that team, then auto-assignment picks one of the
        team&apos;s active agents. A team picked by hand on the New ticket form wins over the department&apos;s default.
        Changing the default team only affects tickets raised after you save. Start by creating your teams in
        Administration → Teams, then add a department here and choose its default team.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      <Note>Teams are managed in Administration → Teams.</Note>
      {loading ? <Loading what="departments" />
        : rows.length === 0 ? <Empty icon={Pencil} title="No departments yet" hint="Add your first department with New department so new tickets can be routed to a team." />
        : (
          <Table head={["Name", "Description", "Default team", "Enabled", ""]}>
            {rows.map((d) => (
              <tr key={d.id} className="hover:bg-[#F9FAFC]">
                <td className="px-4 py-2.5 font-medium text-[#0F172A]">{d.name}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{d.description || "—"}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{d.default_team || "—"}</td>
                <td className="px-4 py-2.5">{yesNo(d.enabled)}</td>
                <td className="px-4 py-2.5">
                  <RowActions onEdit={() => start(d)} deleting={del.pending === String(d.id)}
                    onDelete={() => del.run(String(d.id), d.name, () => hdCall("delete", `/helpdesk/departments/${d.id}`), reload)} />
                </td>
              </tr>
            ))}
          </Table>
        )}
      {open && <DepartmentForm row={edit} teams={teamList} onClose={() => setOpen(false)} onSaved={() => { setOpen(false); reload(); }} />}
    </Section>
  );
}

function DepartmentForm({ row, teams, onClose, onSaved }: { row: any | null; teams: any[]; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(row?.name || "");
  const [description, setDescription] = useState(row?.description || "");
  const [defaultTeamId, setDefaultTeamId] = useState(row?.default_team_id ? String(row.default_team_id) : "");
  const [enabled, setEnabled] = useState(row?.enabled ?? true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const save = async () => {
    if (!name.trim()) { setErr("Name is required."); return; }
    setBusy(true); setErr(null);
    const body = { name: name.trim(), description: description.trim() || null, default_team_id: defaultTeamId ? Number(defaultTeamId) : null, enabled };
    const r = row ? await hdCall("put", `/helpdesk/departments/${row.id}`, body) : await hdCall("post", "/helpdesk/departments", body);
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Save failed.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title={row ? "Edit department" : "New department"}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" onClick={save} busy={busy}>Save</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <Field label="Name" required><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. IT Support" autoFocus /></Field>
        <Field label="Description"><Textarea value={description} onChange={(e) => setDescription(e.target.value)} /></Field>
        <AiSuggest form="department" text={{ name, description }} fields={{ description: [description, setDescription], default_team: [defaultTeamId, setDefaultTeamId] }} />
        <Field label="Default team" hint="Tickets for this department route here, then the assignment engine picks an agent.">
          <Select value={defaultTeamId} onChange={(e) => setDefaultTeamId(e.target.value)}>
            <option value="">— None —</option>
            {teams.map((t) => <option key={t.id} value={t.id}>{t.team_name}</option>)}
          </Select>
        </Field>
        <Toggle checked={enabled} onChange={setEnabled} label="Enabled" />
      </div>
    </Modal>
  );
}

// ════════════════════════════════════════════════════════════════════════════
// AGENTS  (list + invite/create + active/availability toggle)
// ════════════════════════════════════════════════════════════════════════════
export function AgentsSection() {
  const { data, loading, error, reload } = useHd<{ agents: any[] }>("/helpdesk/agents");
  const statuses = useHd<{ agent_statuses: any[] }>("/helpdesk/agent-statuses");
  const [open, setOpen] = useState(false);
  const [pending, setPending] = useState<string | null>(null);
  const rows = data?.agents || [];
  const enabledStatuses = (statuses.data?.agent_statuses || []).filter((s) => s.enabled);

  const setActive = async (email: string, is_active: boolean) => {
    setPending(email);
    const r = await hdCall("post", `/helpdesk/agents/${encodeURIComponent(email)}/active`, { is_active });
    setPending(null);
    if (r.ok) reload(); else void alertDialog(r.error || "The change did not go through. Please try again.", "Could not update");
  };

  return (
    <Section title="Agents" description="People who work tickets. Invite an agent, set their availability, or toggle them active."
      action={<NewBtn label="New agent" onClick={() => setOpen(true)} disabled={enabledStatuses.length === 0} />}>
      <HowThisWorks id="settings-agents">
        An agent is a user who works tickets; add them by their login email. Only active agents can be assigned:
        a manual, bulk or macro assignment to an inactive agent is refused and auto-assignment skips them, so use
        Deactivate when someone leaves (their existing tickets stay with them until you reassign). Availability
        (Active, Away...) is shown next to the agent but does not change who auto-assignment picks. To receive
        auto-assigned tickets an agent must also be a member of a team in Administration → Teams, and their role must
        let them view and edit tickets (the Help Desk Agent or Admin role, Agents → Access). An agent marked
        <b>No ticket access</b> is never auto-assigned and is left out of every assignee picker until their role is fixed.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      {enabledStatuses.length === 0 && <Note>Create at least one enabled <b>Agent status</b> (below) before adding agents — a new agent must be given a status.</Note>}
      {loading ? <Loading what="agents" />
        : rows.length === 0 ? <Empty icon={Pencil} title="No agents yet" hint="Add your first agent with New agent, using their login email." />
        : (
          <Table head={["Agent", "Email", "Availability", "Active", ""]}>
            {rows.map((a) => (
              <tr key={a.email} className="hover:bg-[#F9FAFC]">
                <td className="px-4 py-2.5 font-medium text-[#0F172A]">{a.agent_name || a.email}
                  {a.can_work === false && <span className="ml-2 rounded-full bg-amber-50 px-2 py-0.5 text-[11px] font-semibold text-amber-700" title="Their role can't view and edit tickets, so they are never assigned any. Give them the Help Desk Agent role in Agents → Access.">No ticket access</span>}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{a.email}</td>
                <td className="px-4 py-2.5"><Chip value={a.availability} /></td>
                <td className="px-4 py-2.5">{yesNo(!!a.is_active)}</td>
                <td className="px-4 py-2.5">
                  <div className="flex justify-end">
                    <Btn variant={a.is_active ? "ghost" : "primary"} busy={pending === a.email} onClick={() => setActive(a.email, !a.is_active)}>
                      {a.is_active ? "Deactivate" : "Activate"}
                    </Btn>
                  </div>
                </td>
              </tr>
            ))}
          </Table>
        )}
      {open && <AgentForm statuses={enabledStatuses} onClose={() => setOpen(false)} onSaved={() => { setOpen(false); reload(); }} />}
    </Section>
  );
}

function AgentForm({ statuses, onClose, onSaved }: { statuses: any[]; onClose: () => void; onSaved: () => void }) {
  const [user, setUser] = useState("");
  const [agentName, setAgentName] = useState("");
  const [availability, setAvailability] = useState(statuses[0]?.agent_status || "");
  const [isActive, setIsActive] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const save = async () => {
    if (!user.trim()) { setErr("Login email is required."); return; }
    setBusy(true); setErr(null);
    const r = await hdCall("post", "/helpdesk/agents", {
      user: user.trim(), agent_name: agentName.trim() || null, availability: availability || null, is_active: isActive,
    });
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Could not add the agent.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title="New agent" subtitle="Add someone as a Help Desk agent"
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" onClick={save} busy={busy}>Add agent</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <Field label="Login email" required><Input type="email" value={user} onChange={(e) => setUser(e.target.value)} placeholder="agent@company.com" autoFocus /></Field>
        <Field label="Display name"><Input value={agentName} onChange={(e) => setAgentName(e.target.value)} placeholder="Full name" /></Field>
        <Field label="Availability" required>
          <Select value={availability} onChange={(e) => setAvailability(e.target.value)}>
            {statuses.map((s) => <option key={s.name} value={s.agent_status}>{s.agent_status}</option>)}
          </Select>
        </Field>
        <Toggle checked={isActive} onChange={setIsActive} label="Active" />
      </div>
    </Modal>
  );
}

// ════════════════════════════════════════════════════════════════════════════
// AGENT STATUSES  (full CRUD — availability catalogue agents are set to)
// ════════════════════════════════════════════════════════════════════════════
export function AgentStatusesSection() {
  const { data, loading, error, reload } = useHd<{ agent_statuses: any[] }>("/helpdesk/agent-statuses");
  const [edit, setEdit] = useState<any | null>(null);
  const [open, setOpen] = useState(false);
  const del = useConfirmDelete();
  const rows = data?.agent_statuses || [];

  return (
    <Section title="Agent statuses" description="The availability states agents can be in (Active, Away, Unavailable…)."
      action={<NewBtn label="New status" onClick={() => { setEdit(null); setOpen(true); }} />}>
      <HowThisWorks id="settings-agent-statuses">
        These are the availability choices an agent can be set to; every new agent must be given one, so create at
        least one enabled status before adding agents. Each status belongs to a category (Active, Away or
        Unavailable) that sets how it is shown in agent lists. Disabling a status moves every agent on it to the
        default agent status (chosen under General), and the default itself can&apos;t be disabled or deleted.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="statuses" />
        : rows.length === 0 ? <Empty icon={Pencil} title="No agent statuses yet" hint="Add one with New status (for example Active) so agents can be given a status." />
        : (
          <Table head={["Status", "Category", "Enabled", "Default", ""]}>
            {rows.map((s) => (
              <tr key={s.name} className="hover:bg-[#F9FAFC]">
                <td className="px-4 py-2.5 font-medium text-[#0F172A]">{s.agent_status}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{s.category}</td>
                <td className="px-4 py-2.5">{yesNo(s.enabled)}</td>
                <td className="px-4 py-2.5">{s.is_default ? <Chip value="Default" /> : <Minus size={14} className="text-[#CBD5E1]" />}</td>
                <td className="px-4 py-2.5">
                  <RowActions onEdit={() => { setEdit(s); setOpen(true); }} deleting={del.pending === s.name}
                    deleteDisabled={s.is_default} title={s.is_default ? "The default status can't be deleted" : undefined}
                    onDelete={() => del.run(s.name, s.agent_status, () => hdCall("delete", `/helpdesk/agent-statuses/${s.name}`), reload)} />
                </td>
              </tr>
            ))}
          </Table>
        )}
      {open && <AgentStatusForm row={edit} onClose={() => setOpen(false)} onSaved={() => { setOpen(false); reload(); }} />}
    </Section>
  );
}

function AgentStatusForm({ row, onClose, onSaved }: { row: any | null; onClose: () => void; onSaved: () => void }) {
  const [agentStatus, setAgentStatus] = useState(row?.agent_status || "");
  const [category, setCategory] = useState(row?.category || "Active");
  const [enabled, setEnabled] = useState(row?.enabled ?? true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const save = async () => {
    if (!agentStatus.trim()) { setErr("Status name is required."); return; }
    setBusy(true); setErr(null);
    const body = { agent_status: agentStatus.trim(), category, enabled };
    const r = row ? await hdCall("put", `/helpdesk/agent-statuses/${row.name}`, body) : await hdCall("post", "/helpdesk/agent-statuses", body);
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Save failed.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title={row ? "Edit agent status" : "New agent status"}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" onClick={save} busy={busy}>Save</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <Field label="Status name" required><Input value={agentStatus} onChange={(e) => setAgentStatus(e.target.value)} placeholder="e.g. Active" autoFocus /></Field>
        <AiSuggest form="agent_status" text={{ agent_status: agentStatus }} fields={{ category: [category, setCategory] }} />
        <Field label="Category" required>
          <Select value={category} onChange={(e) => setCategory(e.target.value)}>
            {["Active", "Away", "Unavailable"].map((c) => <option key={c} value={c}>{c}</option>)}
          </Select>
        </Field>
        <Toggle checked={enabled} onChange={setEnabled} label="Enabled" />
      </div>
    </Modal>
  );
}

// ════════════════════════════════════════════════════════════════════════════
// TICKET STATUSES  (list + create + edit + disable)
// ════════════════════════════════════════════════════════════════════════════
export function TicketStatusesSection() {
  const { data, loading, error, reload } = useHd<{ ticket_statuses: any[] }>("/helpdesk/ticket-statuses");
  const [edit, setEdit] = useState<any | null>(null);
  const [open, setOpen] = useState(false);
  const [pending, setPending] = useState<string | null>(null);
  const rows = data?.ticket_statuses || [];

  const disable = async (s: any) => {
    if (!(await confirmDialog({ message: `Disable the “${s.label_agent}” status?`, confirmLabel: "Disable", danger: true }))) return;
    setPending(s.name);
    const r = await hdCall("post", `/helpdesk/ticket-statuses/${s.name}/disable`);
    setPending(null);
    if (r.ok) reload(); else void alertDialog(r.error || "The status could not be disabled. Please try again.", "Could not disable");
  };

  return (
    <Section title="Ticket statuses" description="The workflow states a ticket moves through. Each belongs to a category (Open / Paused / Resolved)."
      action={<NewBtn label="New status" onClick={() => { setEdit(null); setOpen(true); }} />}>
      <HowThisWorks id="settings-ticket-statuses">
        A status&apos;s category decides what it means: Open statuses keep the SLA clock running, Paused statuses stop
        it until the ticket moves on, and Resolved statuses end it. A new ticket starts at the enabled Open status
        with the lowest order for its process, so set the order to put your statuses in sequence. Statuses are
        disabled rather than deleted; a disabled status is no longer offered, and one used as a default or reopen
        status by an SLA policy or the General settings can&apos;t be disabled.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="statuses" />
        : rows.length === 0 ? <Empty icon={Pencil} title="No ticket statuses yet" hint="Add your first status with New status, starting with an Open one such as New." />
        : (
          <Table head={["Agent label", "Category", "Order", "Enabled", ""]}>
            {rows.map((s) => (
              <tr key={s.name} className="hover:bg-[#F9FAFC]">
                <td className="px-4 py-2.5 font-medium text-[#0F172A]">{s.label_agent}</td>
                <td className="px-4 py-2.5"><Chip value={s.category} /></td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{s.order ?? "—"}</td>
                <td className="px-4 py-2.5">{yesNo(s.enabled)}</td>
                <td className="px-4 py-2.5">
                  <div className="flex items-center justify-end gap-1">
                    <button onClick={() => { setEdit(s); setOpen(true); }} className="grid h-7 w-7 place-items-center rounded-lg text-[#64748B] hover:bg-[#F6F7FB]"><Pencil size={14} /></button>
                    {s.enabled && <Btn busy={pending === s.name} onClick={() => disable(s)}>Disable</Btn>}
                  </div>
                </td>
              </tr>
            ))}
          </Table>
        )}
      {open && <TicketStatusForm row={edit} onClose={() => setOpen(false)} onSaved={() => { setOpen(false); reload(); }} />}
    </Section>
  );
}

function TicketStatusForm({ row, onClose, onSaved }: { row: any | null; onClose: () => void; onSaved: () => void }) {
  const [labelAgent, setLabelAgent] = useState(row?.label_agent || "");
  const [labelCustomer, setLabelCustomer] = useState(row?.label_customer || "");
  const [category, setCategory] = useState(row?.category || "Open");
  const [order, setOrder] = useState<string>(row?.order != null ? String(row.order) : "");
  const [color, setColor] = useState(row?.color || "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const save = async () => {
    if (!labelAgent.trim()) { setErr("Agent label is required."); return; }
    setBusy(true); setErr(null);
    const body: any = { label_agent: labelAgent.trim(), category, label_customer: labelCustomer.trim() || null, color: color.trim() || null, order: order === "" ? null : Number(order) };
    const r = row ? await hdCall("put", `/helpdesk/ticket-statuses/${row.name}`, body) : await hdCall("post", "/helpdesk/ticket-statuses", body);
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Save failed.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title={row ? "Edit ticket status" : "New ticket status"}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" onClick={save} busy={busy}>Save</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <Field label="Agent label" required><Input value={labelAgent} onChange={(e) => setLabelAgent(e.target.value)} placeholder="e.g. In Progress" autoFocus /></Field>
        <Field label="Customer label"><Input value={labelCustomer} onChange={(e) => setLabelCustomer(e.target.value)} placeholder="What the customer sees" /></Field>
        <AiSuggest form="ticket_status" text={{ label_agent: labelAgent }} fields={{ category: [category, setCategory], label_customer: [labelCustomer, setLabelCustomer] }} />
        <div className="grid grid-cols-2 gap-3.5">
          <Field label="Category" required>
            <Select value={category} onChange={(e) => setCategory(e.target.value)}>
              {["Open", "Paused", "Resolved"].map((c) => <option key={c} value={c}>{c}</option>)}
            </Select>
          </Field>
          <Field label="Order"><Input type="number" value={order} onChange={(e) => setOrder(e.target.value)} /></Field>
        </div>
        <Field label="Colour" hint="Any CSS colour or token."><Input value={color} onChange={(e) => setColor(e.target.value)} placeholder="#2563EB" /></Field>
      </div>
    </Modal>
  );
}

// ════════════════════════════════════════════════════════════════════════════
// TICKET TYPES  (full CRUD — list carries id; system types can't be deleted)
// ════════════════════════════════════════════════════════════════════════════
export function TicketTypesSection() {
  const { data, loading, error, reload } = useHd<{ ticket_types: any[] }>("/helpdesk/ticket-types");
  const [edit, setEdit] = useState<any | null>(null);
  const [open, setOpen] = useState(false);
  const del = useConfirmDelete();
  const rows = data?.ticket_types || [];

  return (
    <Section title="Ticket types" description="Categories a ticket can be filed under (Question, Incident, Bug…)."
      action={<NewBtn label="New type" onClick={() => { setEdit(null); setOpen(true); }} />}>
      <HowThisWorks id="settings-ticket-types">
        A ticket type is a label agents can file a ticket under (Question, Bug...); it is offered in the ticket&apos;s
        type picker and as a macro action. Disabling a type hides it from new choices but leaves tickets that already
        carry it unchanged. System types come with the Help Desk and can&apos;t be deleted.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="ticket types" />
        : rows.length === 0 ? <Empty icon={Pencil} title="No ticket types yet" hint="Add your first type with New type, for example Question." />
        : (
          <Table head={["Type", "Description", "System", "Disabled", ""]}>
            {rows.map((t) => (
              <tr key={t.id} className="hover:bg-[#F9FAFC]">
                <td className="px-4 py-2.5 font-medium text-[#0F172A]">{t.name}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{t.description || "—"}</td>
                <td className="px-4 py-2.5">{yesNo(!!t.is_system)}</td>
                <td className="px-4 py-2.5">{yesNo(!!t.disabled)}</td>
                <td className="px-4 py-2.5">
                  <RowActions onEdit={() => { setEdit(t); setOpen(true); }} deleting={del.pending === String(t.id)}
                    deleteDisabled={!!t.is_system} title={t.is_system ? "System types can't be deleted" : undefined}
                    onDelete={() => del.run(String(t.id), t.name, () => hdCall("delete", `/helpdesk/ticket-types/${t.id}`), reload)} />
                </td>
              </tr>
            ))}
          </Table>
        )}
      {open && <TicketTypeForm row={edit} onClose={() => setOpen(false)} onSaved={() => { setOpen(false); reload(); }} />}
    </Section>
  );
}

function TicketTypeForm({ row, onClose, onSaved }: { row: any | null; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(row?.name || "");
  const [description, setDescription] = useState(row?.description || "");
  const [disabled, setDisabled] = useState(!!row?.disabled);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const save = async () => {
    if (!name.trim()) { setErr("Name is required."); return; }
    setBusy(true); setErr(null);
    const body = { name: name.trim(), description: description.trim() || null, disabled };
    const r = row ? await hdCall("put", `/helpdesk/ticket-types/${row.id}`, body) : await hdCall("post", "/helpdesk/ticket-types", body);
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Save failed.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title={row ? "Edit ticket type" : "New ticket type"}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" onClick={save} busy={busy}>Save</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <Field label="Name" required><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Incident" autoFocus /></Field>
        <Field label="Description"><Textarea value={description} onChange={(e) => setDescription(e.target.value)} /></Field>
        <AiSuggest form="ticket_type" text={{ name }} fields={{ description: [description, setDescription] }} />
        <Toggle checked={disabled} onChange={setDisabled} label="Disabled" />
      </div>
    </Modal>
  );
}

// ════════════════════════════════════════════════════════════════════════════
// PRIORITIES  (full CRUD — /helpdesk/priorities)
// ════════════════════════════════════════════════════════════════════════════

export function PrioritiesSection() {
  const { data, loading, error, reload } = useHd<{ priorities: any[] }>("/helpdesk/priorities");
  const [edit, setEdit] = useState<any | null>(null);
  const [open, setOpen] = useState(false);
  const del = useConfirmDelete();
  const rows = data?.priorities || [];

  return (
    <Section title="Priorities" description="The five priorities tickets carry, P1 – Critical to P5 – Planning, from your ITSM workbook."
      action={<NewBtn label="New priority" onClick={() => { setEdit(null); setOpen(true); }} />}>
      <HowThisWorks id="settings-priorities">
        Every ticket carries one of these priorities, and the same name shows everywhere: the portal, the ticket,
        lists, reports, emails and SLA targets. When an agent or requester gives impact and urgency, the priority
        matrix (Service Desk Admin → Governance) picks the priority. The priority sets the SLA clock: its response and
        resolution times are in Settings → SLA &amp; business hours → Priority targets. Support tiers L1/L2/L3 are not
        priorities; they are who the ticket escalates to. A priority you add takes a Severity from the P1–P5 scale, so an
        escalation that raises the priority moves tickets in the right order. Disabling a priority hides it from new choices; tickets
        that already have it keep it.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="priorities" />
        : rows.length === 0 ? <Empty icon={Pencil} title="No priorities yet" hint="Add your first priority with New priority, for example High." />
        : (
          <Table head={["Priority", "Code", "Description", "Disabled", ""]}>
            {[...rows].sort((a, b) => (a.rank ?? 99) - (b.rank ?? 99)).map((p) => (
              <tr key={p.id} className="hover:bg-[#F9FAFC]">
                <td className="px-4 py-2.5 font-medium text-[#0F172A]">{p.name}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{p.code || "—"}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{p.description || "—"}</td>
                <td className="px-4 py-2.5">{yesNo(!!p.disabled)}</td>
                <td className="px-4 py-2.5">
                  <RowActions onEdit={() => { setEdit(p); setOpen(true); }} deleting={del.pending === String(p.id)}
                    onDelete={() => del.run(String(p.id), p.name, () => hdCall("delete", `/helpdesk/priorities/${p.id}`), reload)} />
                </td>
              </tr>
            ))}
          </Table>
        )}
      {open && <PriorityForm row={edit} scale={rows.filter((p) => p.code && p.rank).sort((a, b) => a.rank - b.rank)} onClose={() => setOpen(false)} onSaved={() => { setOpen(false); reload(); }} />}
    </Section>
  );
}

function PriorityForm({ row, scale, onClose, onSaved }: { row: any | null; scale: any[]; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(row?.name || "");
  const [rank, setRank] = useState(row?.rank ? String(row.rank) : "");
  const onScale = !!row?.code; // P1-P5 rows: the boot heal keeps their severity, so it is shown, not edited
  const [description, setDescription] = useState(row?.description || "");
  const [disabled, setDisabled] = useState(!!row?.disabled);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const save = async () => {
    if (!name.trim()) { setErr("Name is required."); return; }
    setBusy(true); setErr(null);
    const body = { name: name.trim(), ...(rank && !onScale ? { rank: Number(rank) } : {}), description: description.trim() || null, disabled };
    const r = row ? await hdCall("put", `/helpdesk/priorities/${row.id}`, body) : await hdCall("post", "/helpdesk/priorities", body);
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Save failed.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title={row ? "Edit priority" : "New priority"}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" onClick={save} busy={busy}>Save</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <Field label="Name" required><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. P2 – High" autoFocus /></Field>
        <AiSuggest form="priority" text={{ name }} fields={{ ...(onScale ? {} : { rank: [rank, setRank] }), description: [description, setDescription] }} />
        <Field label="Severity" hint={onScale ? "One of the five P1–P5 priorities: its severity is fixed by the scale." : "Where it sits on the P1–P5 scale: escalation raises a ticket's priority in this order."}>
          <Select value={rank} disabled={onScale} onChange={(e) => setRank(e.target.value)}>
            {!onScale && <option value="">Not on the scale</option>}
            {scale.map((p) => <option key={p.id} value={String(p.rank)}>{onScale ? p.name : `Same severity as ${p.name}`}</option>)}
          </Select>
        </Field>
        <Field label="Description"><Textarea value={description} onChange={(e) => setDescription(e.target.value)} /></Field>
        <Toggle checked={disabled} onChange={setDisabled} label="Disabled" />
      </div>
    </Modal>
  );
}

// ════════════════════════════════════════════════════════════════════════════
// FEEDBACK OPTIONS  (full CRUD)
// ════════════════════════════════════════════════════════════════════════════
const RATINGS = [0.2, 0.4, 0.6, 0.8, 1.0];
export function FeedbackSection() {
  const { data, loading, error, reload } = useHd<{ feedback_options: any[] }>("/helpdesk/feedback-options");
  const [edit, setEdit] = useState<any | null>(null);
  const [open, setOpen] = useState(false);
  const del = useConfirmDelete();
  const rows = data?.feedback_options || [];

  return (
    <Section title="Feedback options" description="The rating choices customers pick from when they rate a resolved ticket."
      action={<NewBtn label="New option" onClick={() => { setEdit(null); setOpen(true); }} />}>
      <HowThisWorks id="settings-feedback">
        When a ticket is resolved the requester rates it by picking one of the enabled options here, shown by its
        label on their request page; each option stands for a rating from 0.2 (lowest) to 1.0 (highest). Every rating
        must keep at least one enabled option. The low-rating follow-up below can open a follow-up ticket when a
        rating is poor.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="feedback options" />
        : rows.length === 0 ? <Empty icon={Pencil} title="No feedback options yet" hint="Add an option with New option for each rating requesters can give." />
        : (
          <Table head={["Label", "Rating", "Disabled", ""]}>
            {rows.map((o) => (
              <tr key={o.name} className="hover:bg-[#F9FAFC]">
                <td className="px-4 py-2.5 font-medium text-[#0F172A]">{o.label || "—"}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{o.rating}</td>
                <td className="px-4 py-2.5">{yesNo(!!o.disabled)}</td>
                <td className="px-4 py-2.5">
                  <RowActions onEdit={() => { setEdit(o); setOpen(true); }} deleting={del.pending === o.name}
                    onDelete={() => del.run(o.name, o.label || String(o.rating), () => hdCall("delete", `/helpdesk/feedback-options/${o.name}`), reload)} />
                </td>
              </tr>
            ))}
          </Table>
        )}
      {open && <FeedbackForm row={edit} onClose={() => setOpen(false)} onSaved={() => { setOpen(false); reload(); }} />}
      <div className="mt-6"><CsatFollowupCard /></div>
    </Section>
  );
}

function FeedbackForm({ row, onClose, onSaved }: { row: any | null; onClose: () => void; onSaved: () => void }) {
  const [label, setLabel] = useState(row?.label || "");
  const [rating, setRating] = useState<string>(row?.rating != null ? String(row.rating) : "1");
  const [disabled, setDisabled] = useState(!!row?.disabled);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const save = async () => {
    setBusy(true); setErr(null);
    const body = { label: label.trim() || null, rating: Number(rating), disabled };
    const r = row ? await hdCall("put", `/helpdesk/feedback-options/${row.name}`, body) : await hdCall("post", "/helpdesk/feedback-options", body);
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Save failed.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title={row ? "Edit feedback option" : "New feedback option"}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" onClick={save} busy={busy}>Save</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <Field label="Label"><Input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="e.g. Very satisfied" autoFocus /></Field>
        <Field label="Rating" required>
          <Select value={rating} onChange={(e) => setRating(e.target.value)}>
            {RATINGS.map((r) => <option key={r} value={r}>{r} ({Math.round(r * 5)}/5)</option>)}
          </Select>
        </Field>
        <Toggle checked={disabled} onChange={setDisabled} label="Disabled" />
      </div>
    </Modal>
  );
}

// ════════════════════════════════════════════════════════════════════════════
// SLA POLICIES & BUSINESS HOURS  (policies CRUD, pre-breach warnings, ITSM process
// targets, holiday lists). This is the ONE place SLAs are edited; Governance shows a
// read-only summary that links here.
// ════════════════════════════════════════════════════════════════════════════
const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const hrs = (secs?: number | null) => (secs == null ? "" : String(Math.round((secs / 3600) * 100) / 100));

export function SlaSection() {
  const { data, loading, error, reload } = useHd<{ slas: any[] }>("/helpdesk/sla");
  const holidays = useHd<{ holiday_lists: any[] }>("/helpdesk/holiday-lists");
  const priorities = useHd<{ priorities: any[] }>("/helpdesk/priorities");
  const [edit, setEdit] = useState<{ row: any | null } | null>(null);
  const del = useConfirmDelete();
  const slas = data?.slas || [];

  // The /helpdesk/priorities catalogue is the source for the SLA priority pickers.
  const priorityMap = (priorities.data?.priorities || []).map((p) => ({ id: p.id, label: p.name }));

  return (
    <Section title="SLA policies & business hours" description="Response/resolution targets per priority, the working days they're measured against, and holiday lists."
      action={<NewBtn label="New SLA policy" onClick={() => setEdit({ row: null })} disabled={priorityMap.length === 0} />}>
      <HowThisWorks id="settings-sla">
        The priority sets the clock; the support tiers are who gets the ticket when the clock runs out. Each process
        (Incident, Service request, Change, Problem) has a policy whose times per priority are the Priority targets
        further down: edit either one and the other follows, so the ticket, the portal and this screen always agree.
        A policy counts only its working days and hours and skips its holiday list, unless the priority&apos;s target is
        24x7. Deadlines are worked out when a ticket is created and again when its status or other fields change.
        Pre-breach warnings alert the assignee before a deadline is missed; a missed deadline escalates the ticket to
        the next support tier (L1 → L2 → L3, see the bottom of this page).
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      {priorityMap.length === 0 && (
        <Note>Create at least one <b>Priority</b> first — an SLA policy sets a target for each priority to track.</Note>
      )}

      {loading ? <Loading what="SLA policies" />
        : slas.length === 0 ? <Empty icon={Pencil} title="No SLA policies yet" hint="Add your first policy with New SLA policy and mark it Default." />
        : (
          <Table head={["Policy", "Default", "Targets (response / resolution)", "Working days", "Holiday list", "Enabled", ""]}>
            {slas.map((s) => (
              <tr key={s.name} className="hover:bg-[#F9FAFC]">
                <td className="px-4 py-2.5 font-medium text-[#0F172A]">{s.service_level}</td>
                <td className="px-4 py-2.5">{yesNo(!!s.default_sla)}</td>
                <td className="px-4 py-2.5 text-[12px] text-[#475569]">
                  {(s.priorities || []).map((p: any) => `${p.priority || "?"} ${hrs(p.response_time)}h / ${p.resolution_time != null ? `${hrs(p.resolution_time)}h` : "—"}`).join(" · ") || "—"}
                </td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{(s.service_days || []).length}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{s.holiday_list || "—"}</td>
                <td className="px-4 py-2.5">{yesNo(!!s.enabled)}</td>
                <td className="px-4 py-2.5">
                  <RowActions onEdit={() => setEdit({ row: s })} deleting={del.pending === s.name}
                    onDelete={() => del.run(s.name, s.service_level, () => hdCall("delete", `/helpdesk/sla/${s.name}`), reload)} />
                </td>
              </tr>
            ))}
          </Table>
        )}

      {edit && <SlaForm row={edit.row} priorities={priorityMap} holidayLists={holidays.data?.holiday_lists || []} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); reload(); }} />}

      <div className="mt-6"><SlaWarningsCard /></div>
      <div className="mt-6"><SlaTargetsSection /></div>
      <div className="mt-6">
        <HolidayListsSection />
      </div>
    </Section>
  );
}

function SlaWarningsCard() {
  const { data, loading, reload } = useHd<any>("/helpdesk/settings");
  const [draft, setDraft] = useState<{ w1: string; w2: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const v = draft ?? { w1: String(data?.sla_warn1_pct ?? 75), w2: String(data?.sla_warn2_pct ?? 90) };

  const save = async () => {
    const w1 = Number(v.w1), w2 = Number(v.w2);
    if (!(Number.isInteger(w1) && Number.isInteger(w2) && w1 >= 1 && w1 < w2 && w2 <= 99)) {
      setErr("Use whole numbers: 1st warning below 2nd, both between 1 and 99."); return;
    }
    setBusy(true); setErr(null); setMsg(null);
    const r = await hdCall("post", "/helpdesk/settings", { sla_warn1_pct: w1, sla_warn2_pct: w2 });
    setBusy(false);
    if (r.ok) { setMsg("Warning thresholds saved."); setDraft(null); reload(); } else setErr(r.error || "Save failed.");
  };

  return (
    <Section title="Pre-breach warnings" description="Notify the assignee (or the team lead when unassigned) before a response or resolution deadline is missed. Tickets that got a warning show as “At risk” in the list."
      action={<Btn variant="primary" busy={busy} onClick={save} disabled={loading}>Save</Btn>}>
      <FormError msg={err} />
      {msg && <div className="mb-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-[12.5px] text-emerald-700">{msg}</div>}
      <div className="grid max-w-md grid-cols-2 gap-3.5 rounded-xl border border-[#E2E5EC] bg-white p-4">
        <Field label="1st warning at (% of SLA time used)"><Input type="number" min={1} max={98} value={v.w1} onChange={(e) => setDraft({ ...v, w1: e.target.value })} /></Field>
        <Field label="2nd warning at (%)"><Input type="number" min={2} max={99} value={v.w2} onChange={(e) => setDraft({ ...v, w2: e.target.value })} /></Field>
      </div>
    </Section>
  );
}

function SlaForm({ row, priorities, holidayLists, onClose, onSaved }: { row: any | null; priorities: { id: number; label: string }[]; holidayLists: any[]; onClose: () => void; onSaved: () => void }) {
  const existing = new Map<number, any>((row?.priorities || []).map((p: any) => [p.priority_id, p]));
  const [serviceLevel, setServiceLevel] = useState(row?.service_level || "");
  const [defaultSla, setDefaultSla] = useState(!!row?.default_sla);
  const [enabled, setEnabled] = useState(row ? !!row.enabled : true);
  const [applyResolution, setApplyResolution] = useState(row ? !!row.apply_sla_for_resolution : true);
  const [holidayListId, setHolidayListId] = useState(row?.holiday_list_id ? String(row.holiday_list_id) : "");
  const [rows, setRows] = useState(priorities.map((p, i) => {
    const e = existing.get(p.id);
    return {
      priority_id: p.id, label: p.label, on: row ? !!e : true,
      default_priority: row ? !!e?.default_priority : i === 0,
      response_h: e ? hrs(e.response_time) : "4", resolution_h: e?.resolution_time != null ? hrs(e.resolution_time) : "24",
    };
  }));
  const [days, setDays] = useState(WEEKDAYS.map((d, i) => {
    const e = (row?.service_days || []).find((x: any) => x.workday === d);
    return row
      ? { workday: d, on: !!e, start: e?.start_time?.slice(0, 5) || "09:00", end: e?.end_time?.slice(0, 5) || "17:00" }
      : { workday: d, on: i < 5, start: "09:00", end: "17:00" };
  }));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const save = async () => {
    if (!serviceLevel.trim()) { setErr("Policy name is required."); return; }
    const picked = rows.filter((r) => r.on);
    if (picked.length === 0) { setErr("Track at least one priority."); return; }
    if (!picked.some((r) => r.default_priority)) { setErr("Mark one of the tracked priorities as the default."); return; }
    setBusy(true); setErr(null);
    const body = {
      service_level: serviceLevel.trim(),
      default_sla: defaultSla,
      enabled,
      apply_sla_for_resolution: applyResolution,
      holiday_list_id: holidayListId ? Number(holidayListId) : null,
      priorities: picked.map((r) => ({
        priority_id: r.priority_id,
        default_priority: r.default_priority,
        response_time: Math.round(Number(r.response_h) * 3600),
        resolution_time: applyResolution ? Math.round(Number(r.resolution_h) * 3600) : null,
      })),
      service_days: days.filter((d) => d.on).map((d) => ({ workday: d.workday, start_time: d.start, end_time: d.end })),
    };
    const r = row ? await hdCall("put", `/helpdesk/sla/${row.name}`, body) : await hdCall("post", "/helpdesk/sla", body);
    setBusy(false);
    if (!r.ok) { setErr(r.error || "Save failed."); return; }
    const warns: string[] = r.data?.warnings || [];
    if (warns.length) void alertDialog(warns.join("\n"), "Saved, with warnings");
    onSaved();
  };

  const upd = (i: number, patch: any) => setRows(rows.map((x, idx) => (idx === i ? { ...x, ...patch } : x)));

  return (
    <Modal open wide onClose={() => !busy && onClose()} title={row ? `Edit SLA policy: ${row.service_level}` : "New SLA policy"}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" onClick={save} busy={busy}>{row ? "Save changes" : "Create policy"}</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <Field label="Policy name" required><Input value={serviceLevel} onChange={(e) => setServiceLevel(e.target.value)} placeholder="e.g. Standard" autoFocus /></Field>
        <div className="flex flex-wrap gap-5">
          <Toggle checked={enabled} onChange={setEnabled} label="Enabled" />
          <Toggle checked={defaultSla} onChange={setDefaultSla} label="Default policy" />
          <Toggle checked={applyResolution} onChange={setApplyResolution} label="Track resolution time" />
        </div>

        <div>
          <span className="mb-2 block text-[11.5px] font-semibold text-[#475569]">Targets per priority (hours)</span>
          <div className="flex flex-col gap-2">
            {rows.map((r, i) => (
              <div key={r.priority_id} className={`flex flex-wrap items-center gap-2 rounded-lg border border-[#EEF1F5] bg-[#FAFBFD] p-2 ${r.on ? "" : "opacity-60"}`}>
                <label className="flex w-28 items-center gap-2 text-[12.5px] font-medium text-[#334155]">
                  <input type="checkbox" checked={r.on} onChange={(e) => upd(i, { on: e.target.checked, default_priority: e.target.checked && r.default_priority })} /> {r.label}
                </label>
                <label className="flex items-center gap-1 text-[12px] text-[#64748B]">Response
                  <Input type="number" min={0} step="0.25" disabled={!r.on} value={r.response_h} onChange={(e) => upd(i, { response_h: e.target.value })} className="w-20" /></label>
                {applyResolution && (
                  <label className="flex items-center gap-1 text-[12px] text-[#64748B]">Resolution
                    <Input type="number" min={0} step="0.25" disabled={!r.on} value={r.resolution_h} onChange={(e) => upd(i, { resolution_h: e.target.value })} className="w-20" /></label>
                )}
                <label className="ml-auto flex items-center gap-1 text-[12px] text-[#64748B]">
                  <input type="radio" name="defpri" disabled={!r.on} checked={r.default_priority} onChange={() => setRows(rows.map((x, idx) => ({ ...x, default_priority: idx === i })))} /> Default
                </label>
              </div>
            ))}
          </div>
        </div>

        <div>
          <span className="mb-2 block text-[11.5px] font-semibold text-[#475569]">Service (working) days</span>
          <div className="flex flex-col gap-1.5">
            {days.map((d, i) => (
              <div key={d.workday} className="flex items-center gap-2 text-[12.5px]">
                <label className="flex w-32 items-center gap-2">
                  <input type="checkbox" checked={d.on} onChange={(e) => setDays(days.map((x, idx) => idx === i ? { ...x, on: e.target.checked } : x))} />
                  {d.workday}
                </label>
                <Input type="time" value={d.start} disabled={!d.on} onChange={(e) => setDays(days.map((x, idx) => idx === i ? { ...x, start: e.target.value } : x))} className="w-28" />
                <span className="text-[#94A3B8]">–</span>
                <Input type="time" value={d.end} disabled={!d.on} onChange={(e) => setDays(days.map((x, idx) => idx === i ? { ...x, end: e.target.value } : x))} className="w-28" />
              </div>
            ))}
          </div>
        </div>

        <Field label="Holiday list">
          <Select value={holidayListId} onChange={(e) => setHolidayListId(e.target.value)}>
            <option value="">— None —</option>
            {holidayLists.map((h) => <option key={h.name} value={h.name}>{h.holiday_list_name}</option>)}
          </Select>
        </Field>
      </div>
    </Modal>
  );
}

function HolidayListsSection() {
  const { data, loading, error, reload } = useHd<{ holiday_lists: any[] }>("/helpdesk/holiday-lists");
  const [open, setOpen] = useState(false);
  const del = useConfirmDelete();
  const [busy, setBusy] = useState<string | null>(null);
  const [actErr, setActErr] = useState<string | null>(null);
  const rows = data?.holiday_lists || [];
  const act = async (key: string, path: string) => {
    setBusy(key); setActErr(null);
    const r = await hdCall("post", path);
    setBusy(null);
    if (r.ok) reload(); else setActErr(r.error || "That didn't work. Please try again.");
  };

  return (
    <Section title="Holiday lists" description="Non-working dates that pause SLA clocks."
      action={<NewBtn label="New holiday list" onClick={() => setOpen(true)} />}>
      <HowThisWorks id="settings-holidays">
        SLA clocks stop on every date in a list that an SLA policy uses (pick the list on the policy).{" "}
        <b>Add weekly offs</b> fills in every chosen weekday (for example each Sunday) between the list&apos;s from and
        to dates; dates already there are kept. <b>Clear dates</b> empties the list so you can start over. Open
        tickets on a linked policy get their deadlines recalculated straight away.
      </HowThisWorks>
      <FormError msg={actErr} />
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="holiday lists" />
        : rows.length === 0 ? <Empty icon={Pencil} title="No holiday lists yet" hint="Create your first list with a date range and weekly off day, then add its weekly offs." />
        : (
          <Table head={["Name", "From", "To", "Weekly off", "Holidays", ""]}>
            {rows.map((h) => (
              <tr key={h.name} className="hover:bg-[#F9FAFC]">
                <td className="px-4 py-2.5 font-medium text-[#0F172A]">{h.holiday_list_name}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{h.from_date || "—"}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{h.to_date || "—"}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{h.weekly_off || "—"}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{h.total_holidays ?? (h.holidays || []).length}</td>
                <td className="px-4 py-2.5">
                  <div className="flex items-center justify-end gap-1.5">
                    <Btn busy={busy === `w${h.name}`} disabled={!!busy || !h.weekly_off || !h.from_date || !h.to_date}
                      title={!h.weekly_off || !h.from_date || !h.to_date ? "Set a weekly off day and a from/to date range first" : `Add every ${h.weekly_off} in the range`}
                      onClick={() => act(`w${h.name}`, `/helpdesk/holiday-lists/${h.name}/weekly-off`)}>Add weekly offs</Btn>
                    <Btn busy={busy === `c${h.name}`} disabled={!!busy || !(h.total_holidays ?? (h.holidays || []).length)}
                      onClick={async () => { if ((await confirmDialog({ message: `Remove every date from “${h.holiday_list_name}”?`, confirmLabel: "Remove", danger: true }))) act(`c${h.name}`, `/helpdesk/holiday-lists/${h.name}/clear`); }}>Clear dates</Btn>
                    <RowActions deleting={del.pending === h.name}
                      onDelete={() => del.run(h.name, h.holiday_list_name, () => hdCall("delete", `/helpdesk/holiday-lists/${h.name}`), reload)} />
                  </div>
                </td>
              </tr>
            ))}
          </Table>
        )}
      {open && <HolidayListForm onClose={() => setOpen(false)} onSaved={() => { setOpen(false); reload(); }} />}
    </Section>
  );
}

function HolidayListForm({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [weeklyOff, setWeeklyOff] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const save = async () => {
    if (!name.trim()) { setErr("Name is required."); return; }
    setBusy(true); setErr(null);
    const r = await hdCall("post", "/helpdesk/holiday-lists", {
      holiday_list_name: name.trim(), from_date: fromDate || null, to_date: toDate || null, weekly_off: weeklyOff || null, holidays: [],
    });
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Create failed.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title="New holiday list"
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" onClick={save} busy={busy}>Create</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <Field label="Name" required><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. 2026 Public Holidays" autoFocus /></Field>
        <div className="grid grid-cols-2 gap-3.5">
          <Field label="From date"><Input type="date" value={fromDate} onChange={(e) => setFromDate(e.target.value)} /></Field>
          <Field label="To date"><Input type="date" value={toDate} onChange={(e) => setToDate(e.target.value)} /></Field>
        </div>
        <Field label="Weekly off day" hint="After creating the list, use “Add weekly offs” to fill in this day across the date range.">
          <Select value={weeklyOff} onChange={(e) => setWeeklyOff(e.target.value)}>
            <option value="">— None —</option>
            {WEEKDAYS.map((d) => <option key={d} value={d}>{d}</option>)}
          </Select>
        </Field>
      </div>
    </Modal>
  );
}

// ════════════════════════════════════════════════════════════════════════════
// GENERAL / BRANDING  (consume existing /helpdesk/settings read + write)
// ════════════════════════════════════════════════════════════════════════════
export function GeneralSection() {
  const { data, loading, error, reload } = useHd<any>("/helpdesk/settings");
  const statuses = useHd<{ ticket_statuses: any[] }>("/helpdesk/ticket-statuses");
  const agentStatuses = useHd<{ agent_statuses: any[] }>("/helpdesk/agent-statuses");
  const [draft, setDraft] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const s = draft ?? data ?? {};
  const set = (patch: any) => setDraft({ ...s, ...patch });

  const save = async () => {
    setBusy(true); setErr(null); setMsg(null);
    const r = await hdCall("post", "/helpdesk/settings", {
      restrict_tickets_by_agent_group: !!s.restrict_tickets_by_agent_group,
      default_ticket_status_id: s.default_ticket_status_id ? Number(s.default_ticket_status_id) : null,
      default_agent_status_id: s.default_agent_status_id ? Number(s.default_agent_status_id) : null,
      assignment_strategy: s.assignment_strategy || "round_robin",
      ticket_reopen_status_id: s.ticket_reopen_status_id ? Number(s.ticket_reopen_status_id) : null,
      disable_saved_replies_global_scope: !!s.disable_saved_replies_global_scope,
      auto_close_tickets: !!s.auto_close_tickets,
      auto_close_after_days: Number(s.auto_close_after_days ?? 14),
      auto_close_status_id: s.auto_close_status_id ? Number(s.auto_close_status_id) : null,
    });
    setBusy(false);
    if (r.ok) { setMsg("Settings saved."); setDraft(null); reload(); } else setErr(r.error || "Save failed.");
  };

  return (
    <Section title="General" description="The defaults new tickets and agents start from, and how tickets are shared among a team."
      action={<Btn variant="primary" busy={busy} onClick={save}>Save changes</Btn>}>
      <HowThisWorks id="settings-general">
        These are workspace-wide defaults and take effect when you press Save changes. Auto-assignment decides how a
        ticket that lands on a team is shared among that team&apos;s active agents: round robin takes turns, load
        balanced picks whoever has the fewest open tickets, skills-based picks the least-busy agent with the
        required skills (falling back to round robin), and weighted shares tickets in proportion to each member&apos;s
        weight (set the weights on Help Desk → Teams). The same strategy runs again whenever a ticket moves to another
        team (an edit, a bulk move, an escalation, a rule or a sync): the new team picks the agent, inactive agents are
        skipped, and if nobody is available the ticket waits unassigned, its timeline says why and the team lead is
        notified. Default ticket status is where a ticket goes when the requester
        writes again before any agent has replied. Default agent status is where agents are moved when their status is
        disabled. Reopen status is where a ticket goes when the requester writes again after an agent has replied
        (leave it on None and the status stays as it is). Restrict tickets to own team: agents who are not
        administrators or Help Desk admins then see only the tickets of the teams they belong to (as a member or team
        lead) plus the tickets assigned to them, everywhere: the ticket list and search, CSV export, opening a ticket,
        bulk actions, the dashboard and its counts, reports and the OData feed (a feed key sees what the admin who
        created it sees). Tickets with no team are then visible only to admins. It also limits team-scoped saved replies to
        members of that team, and hiding workspace-wide saved replies leaves agents only their team ones. Auto-close
        runs every 5 minutes and closes tickets that have sat in the chosen status (usually Resolved) with no new
        message for the number of days you set; turn it on, pick the status and the days, then save.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      <FormError msg={err} />
      {msg && <div className="mb-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-[12.5px] text-emerald-700">{msg}</div>}
      {loading ? <Loading what="settings" /> : (
        <div className="flex max-w-xl flex-col gap-4 rounded-xl border border-[#E2E5EC] bg-white p-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Field label="Default ticket status">
              <Select value={s.default_ticket_status_id || ""} onChange={(e) => set({ default_ticket_status_id: e.target.value })}>
                <option value="">— None —</option>
                {(statuses.data?.ticket_statuses || []).map((t) => <option key={t.name} value={t.name}>{t.label_agent}</option>)}
              </Select>
            </Field>
            <Field label="Default agent status">
              <Select value={s.default_agent_status_id || ""} onChange={(e) => set({ default_agent_status_id: e.target.value })}>
                <option value="">— None —</option>
                {(agentStatuses.data?.agent_statuses || []).map((a) => <option key={a.name} value={a.name}>{a.agent_status}</option>)}
              </Select>
            </Field>
          </div>
          <Field label="Reopen status" hint="Where a ticket goes when the requester replies after an agent has answered.">
            <Select value={s.ticket_reopen_status_id || ""} onChange={(e) => set({ ticket_reopen_status_id: e.target.value })}>
              <option value="">— None (keep the current status) —</option>
              {(statuses.data?.ticket_statuses || []).filter((t) => t.enabled).map((t) => <option key={t.name} value={t.name}>{t.label_agent}</option>)}
            </Select>
          </Field>
          <div className="flex flex-col gap-2.5 border-t border-[#EEF1F5] pt-3">
            <Toggle checked={!!s.restrict_tickets_by_agent_group} onChange={(v) => set({ restrict_tickets_by_agent_group: v })} label="Restrict tickets to own team (agents see their teams' tickets and their own)" />
            <Toggle checked={!!s.disable_saved_replies_global_scope} onChange={(v) => set({ disable_saved_replies_global_scope: v })} label="Hide workspace-wide saved replies from agents" />
          </div>
          <div className="flex flex-col gap-3 border-t border-[#EEF1F5] pt-3">
            <Toggle checked={!!s.auto_close_tickets} onChange={(v) => set({ auto_close_tickets: v })} label="Auto-close inactive tickets" />
            {!!s.auto_close_tickets && (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Field label="Close tickets in status">
                  <Select value={s.auto_close_status_id || ""} onChange={(e) => set({ auto_close_status_id: e.target.value })}>
                    <option value="">— Pick a status —</option>
                    {(statuses.data?.ticket_statuses || []).filter((t) => t.enabled).map((t) => <option key={t.name} value={t.name}>{t.label_agent}</option>)}
                  </Select>
                </Field>
                <Field label="After this many days with no message">
                  <Input type="number" min={1} max={365} value={s.auto_close_after_days ?? 14}
                    onChange={(e) => set({ auto_close_after_days: e.target.value })} />
                </Field>
              </div>
            )}
          </div>
          <Field label="Auto-assignment" hint="How new and re-routed tickets are shared among a team's agents. Skills-based uses agent skills (Agents) and required skills (Service Catalogue → Skill requirements), falling back to round robin. Weighted uses the member weights on Help Desk → Teams.">
            <Select value={s.assignment_strategy || "round_robin"} onChange={(e) => set({ assignment_strategy: e.target.value })}>
              <option value="round_robin">Round robin (take turns)</option>
              <option value="load_balanced">Load balanced (fewest open tickets first)</option>
              <option value="skills">Skills-based (least-busy agent with the required skills)</option>
              <option value="weighted">Weighted (share by each member&apos;s weight)</option>
            </Select>
          </Field>
        </div>
      )}
    </Section>
  );
}

// ════════════════════════════════════════════════════════════════════════════
// EMAIL  (consume existing /helpdesk/settings/email read + write)
// ════════════════════════════════════════════════════════════════════════════
const _EMAIL_FLAGS: [string, string][] = [
  ["send_acknowledgement_email", "Send an acknowledgement email when a ticket is created"],
  ["enable_reply_email_to_agent", "Notify the assigned agent by email when a reply is added"],
  ["enable_reply_email_via_agent", "Email the requester when an agent replies"],
  ["enable_email_ticket_feedback", "Email a feedback request when a ticket is resolved"],
  ["skip_email_workflow", "Turn the email workflow off entirely"],
];
const _EMAIL_TEMPLATES: [string, string, string][] = [
  ["acknowledgement_email_content", "Acknowledgement email", "Sent to the requester when their ticket is created."],
  ["reply_email_to_agent_content", "Reply notification to agent", "Sent to the assigned agent when a new reply lands."],
  ["reply_via_agent_email_content", "Agent reply email", "The email a requester receives when an agent replies."],
  ["feedback_email_content", "Feedback request email", "Sent after a ticket is resolved to collect feedback."],
];

export function EmailSection() {
  const { data, loading, error, reload } = useHd<any>("/helpdesk/settings/email");
  const [draft, setDraft] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  // draft holds a flat {flag/column: value} overlay; fall back to the fetched row.
  const flags = data?.flags ?? {};
  const templates = data?.templates ?? {};
  const val = (k: string) => (draft && k in draft ? draft[k] : flags[k] ?? templates[k]?.content ?? "");
  const set = (patch: any) => setDraft({ ...(draft ?? {}), ...patch });

  const save = async () => {
    setBusy(true); setErr(null); setMsg(null);
    const payload: any = {};
    for (const [k] of _EMAIL_FLAGS) payload[k] = !!val(k);
    payload.send_email_feedback_on_status_id = flags.send_email_feedback_on_status_id ?? null; // round-trip, not edited here
    for (const [col] of _EMAIL_TEMPLATES) payload[col] = val(col) || null;
    const r = await hdCall("post", "/helpdesk/settings/email", payload);
    setBusy(false);
    if (r.ok) { setMsg("Email settings saved."); setDraft(null); reload(); } else setErr(r.error || "Save failed.");
  };

  return (
    <Section title="Email" description="How the Help Desk emails requesters and agents, and the wording it uses."
      action={<Btn variant="primary" busy={busy} onClick={save}>Save changes</Btn>}>
      {error && <ErrorBanner msg={error} />}
      <FormError msg={err} />
      {msg && <div className="mb-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-[12.5px] text-emerald-700">{msg}</div>}
      <HowThisWorks id="settings-email">
        These switches decide which emails the Help Desk sends: the acknowledgement when a ticket is created, the reply
        notice to the assigned agent, the requester&apos;s copy of an agent reply and the feedback request after
        resolution. &quot;Turn the email workflow off entirely&quot; stops all of them. Each template box replaces the
        built-in wording; leave it blank to keep the default. Mail only goes out once a mailbox is added under Email
        accounts, so add that first; inbound mail rules and the intake log are on the other two tabs.
      </HowThisWorks>
      {loading ? <Loading what="email settings" /> : (
        <div className="flex max-w-2xl flex-col gap-4">
          <Note>Delivery needs an outbound mail (SMTP) account configured for this workspace. Until one is, these choices are saved but no mail is sent.</Note>
          <div className="flex flex-col gap-2.5 rounded-xl border border-[#E2E5EC] bg-white p-4">
            {_EMAIL_FLAGS.map(([k, label]) => (
              <Toggle key={k} checked={!!val(k)} onChange={(v) => set({ [k]: v })} label={label} />
            ))}
          </div>
          <div className="flex flex-col gap-4 rounded-xl border border-[#E2E5EC] bg-white p-4">
            {_EMAIL_TEMPLATES.map(([col, label, hint]) => (
              <Field key={col} label={label} hint={hint}>
                <RichEditor value={val(col) || ""} onChange={(v) => set({ [col]: v })} placeholders minHeight={120}
                  placeholder="Leave blank to use the built-in default wording." />
              </Field>
            ))}
          </div>
        </div>
      )}
    </Section>
  );
}
