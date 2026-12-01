"use client";

/**
 * Settings → Service levels → OLA targets (r18): each support team's internal target to respond and to finish
 * its part of a ticket, per priority, on an SLA policy's working hours (or round the clock).
 *   GET /helpdesk/ola-targets   targets + teams / priorities / calendars    POST, PUT/DELETE /helpdesk/ola-targets/{id}
 * Underpinning-contract targets live on the supplier contract itself (Help Desk → Contracts).
 */
import { useState } from "react";
import { Pencil, Timer } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { useOpenRecord } from "@/lib/useQueryParam";
import { ErrorBanner, Loading, Table, useHd } from "../_ui";
import { Btn, Field, FormError, Input, Modal, NewBtn, Section, Select, hdCall, useConfirmDelete } from "../_admin";
import { EmptyCta } from "../_kit";
import { HowThisWorks } from "../_how";
import { fmtMin } from "./_sla_targets";

type Opt = { id: number; name: string };
type Row = {
  id: number; team_id: number; team: string; priority_id: number | null; priority: string;
  response_minutes: number | null; resolve_minutes: number | null; calendar_sla_id: number | null; calendar: string;
};
type Data = { targets: Row[]; teams: Opt[]; priorities: Opt[]; calendars: Opt[] };

export function OlaTargetsSection() {
  const { hasPermission } = usePermissions();
  const canManage = hasPermission("helpdesk:settings:manage");
  const { data, loading, error, reload } = useHd<Data>("/helpdesk/ola-targets");
  const rows = data?.targets;
  const rec = useOpenRecord(rows);
  const del = useConfirmDelete();

  return (
    <Section title="OLA targets" description="How fast each support team responds and finishes its part of a ticket."
      action={canManage ? <NewBtn label="New OLA target" onClick={() => rec.open("new")} /> : undefined}>
      <HowThisWorks id="hd-ola">
        When a ticket lands on a team that has a target here, that team&apos;s clock (a leg) starts. It pauses on the
        same waiting statuses and approvals as the SLA, counts the working hours and holidays of the SLA policy you
        pick, and stops when the ticket moves to another team, is escalated or is resolved. Respond = the first agent
        reply after the ticket reached the team. A ticket can have several legs; each is judged met or breached once
        it stops. The team lead and the team&apos;s assignee are warned at the SLA warning levels before a breach.
        A team&apos;s &quot;Any priority&quot; row applies to priorities without their own row. Supplier targets
        (underpinning contracts) are set on the supplier contract under Contracts.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      {loading && !rows ? <Loading what="OLA targets" />
        : !rows?.length ? (
          <EmptyCta icon={Timer} title="No OLA targets yet"
            hint="Give a support team a time to respond and a time to finish its part, so hand-offs between teams are measured."
            action={canManage ? <Btn variant="primary" onClick={() => rec.open("new")}>New OLA target</Btn> : undefined} />
        ) : (
          <Table head={["Team", "Priority", "Respond within", "Finish its part within", "Working hours", ""]}>
            {rows.map((r) => (
              <tr key={r.id} className="hover:bg-[#F9FAFC]">
                <td className="px-4 py-2.5 text-[13px] font-semibold text-[#0F172A]">{r.team}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{r.priority}</td>
                <td className="px-4 py-2.5 text-[12.5px] tabular-nums text-[#0F172A]">{fmtMin(r.response_minutes)}</td>
                <td className="px-4 py-2.5 text-[12.5px] tabular-nums text-[#0F172A]">{fmtMin(r.resolve_minutes)}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{r.calendar}</td>
                <td className="px-4 py-2.5">
                  {canManage && (
                    <div className="flex justify-end gap-1.5">
                      <Btn onClick={() => rec.open(r.id)} icon={<Pencil size={13} />}>Edit</Btn>
                      <Btn variant="danger" busy={del.pending === String(r.id)}
                        onClick={() => del.run(String(r.id), `${r.team} – ${r.priority}`, () => hdCall("delete", `/helpdesk/ola-targets/${r.id}`), reload)}>Delete</Btn>
                    </div>
                  )}
                </td>
              </tr>
            ))}
          </Table>
        )}
      {canManage && data && (rec.isNew || rec.row) && (
        <OlaForm row={rec.row ?? null} data={data} onClose={rec.close} onSaved={() => { rec.close(); reload(); }} />
      )}
    </Section>
  );
}

const minutes = (s: string) => (s.trim() ? Math.round(Number(s)) : null);

function OlaForm({ row, data, onClose, onSaved }: { row: Row | null; data: Data; onClose: () => void; onSaved: () => void }) {
  const [team, setTeam] = useState(row ? String(row.team_id) : "");
  const [prio, setPrio] = useState(row?.priority_id ? String(row.priority_id) : "");
  const [resp, setResp] = useState(row?.response_minutes != null ? String(row.response_minutes) : "");
  const [reso, setReso] = useState(row?.resolve_minutes != null ? String(row.resolve_minutes) : "");
  const [cal, setCal] = useState(row?.calendar_sla_id ? String(row.calendar_sla_id) : "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const save = async () => {
    const r1 = minutes(resp), r2 = minutes(reso);
    if (!team) return setErr("Pick the team.");
    if (r1 == null && r2 == null) return setErr("Set a time to respond, a time to finish, or both.");
    if ([r1, r2].some((v) => v != null && !(v >= 1 && v <= 525600))) return setErr("Times are in minutes, from 1 up to a year (525600).");
    if (r1 != null && r2 != null && r1 > r2) return setErr("The time to respond can't be longer than the time to finish.");
    setBusy(true); setErr(null);
    const payload = { team_id: Number(team), priority_id: prio ? Number(prio) : null, response_minutes: r1,
      resolve_minutes: r2, calendar_sla_id: cal ? Number(cal) : null };
    const r = row ? await hdCall("put", `/helpdesk/ola-targets/${row.id}`, payload) : await hdCall("post", "/helpdesk/ola-targets", payload);
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "The OLA target was not saved. Please try again.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title={row ? "Edit OLA target" : "New OLA target"}
      subtitle="Applies to tickets that reach the team from now on; running clocks keep the target they started with."
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" busy={busy} onClick={save}>{row ? "Save changes" : "Add target"}</Btn></>}>
      <FormError msg={err} />
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Team" required>
          <Select value={team} onChange={(e) => setTeam(e.target.value)}>
            <option value="">Choose a team…</option>
            {data.teams.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
          </Select>
        </Field>
        <Field label="Priority">
          <Select value={prio} onChange={(e) => setPrio(e.target.value)}>
            <option value="">Any priority</option>
            {data.priorities.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </Select>
        </Field>
        <Field label="Respond within (minutes)"><Input type="number" min={1} max={525600} value={resp} onChange={(e) => setResp(e.target.value)} placeholder="e.g. 30" /></Field>
        <Field label="Finish its part within (minutes)"><Input type="number" min={1} max={525600} value={reso} onChange={(e) => setReso(e.target.value)} placeholder="e.g. 240" /></Field>
        <Field label="Working hours" hint="The working days, hours and holidays of this SLA policy.">
          <Select value={cal} onChange={(e) => setCal(e.target.value)}>
            <option value="">Round the clock (24×7)</option>
            {data.calendars.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </Select>
        </Field>
      </div>
    </Modal>
  );
}
