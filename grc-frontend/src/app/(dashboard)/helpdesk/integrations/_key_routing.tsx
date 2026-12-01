"use client";

// Where an API key's tickets route (RFP row 10): a default department and/or team. The team
// wins; otherwise the department's default team takes the ticket. Either way the team's
// auto-assignment then picks the agent. Used by the New API key form and the key list.
import { useState } from "react";
import { Btn, Field, FormError, Modal, Select, hdCall } from "../_admin";
import { useHd } from "../_ui";

type Dept = { id: number; name: string; enabled: boolean; default_team?: string | null };
type Team = { id: number; name: string; disabled?: boolean };
export type Routing = { default_department_id: number | null; default_team_id: number | null };

export function routingLabel(k: any): string {
  if (k.default_team) return `Team ${k.default_team}`;
  if (k.default_department) return `${k.default_department} department`;
  return "Not routed";
}

export function KeyRoutingFields({ value, onChange }: { value: Routing; onChange: (v: Routing) => void }) {
  const depts = useHd<{ departments: Dept[] }>("/helpdesk/departments");
  const teams = useHd<{ teams: Team[] }>("/helpdesk/teams");
  const deptList = (depts.data?.departments || []).filter((d) => d.enabled);
  const teamList = (teams.data?.teams || []).filter((t) => !t.disabled);
  const dept = deptList.find((d) => d.id === value.default_department_id);
  const noTeam = !value.default_team_id && dept && !dept.default_team;
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <Field label="Department" hint="Tickets from this key are filed under it.">
          <Select value={value.default_department_id ?? ""}
            onChange={(e) => onChange({ ...value, default_department_id: e.target.value ? Number(e.target.value) : null })}>
            <option value="">None</option>
            {deptList.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
          </Select>
        </Field>
        <Field label="Team" hint="Overrides the department's default team.">
          <Select value={value.default_team_id ?? ""}
            onChange={(e) => onChange({ ...value, default_team_id: e.target.value ? Number(e.target.value) : null })}>
            <option value="">Department&apos;s default team</option>
            {teamList.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
          </Select>
        </Field>
      </div>
      {noTeam && (
        <p className="m-0 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[12.5px] text-amber-800">
          {dept?.name} has no default team yet, so its tickets would arrive unassigned. Pick a team here, or give the
          department a default team in Settings → People & routing → Service departments.
        </p>
      )}
      {!value.default_department_id && !value.default_team_id && (
        <p className="m-0 text-[12px] text-slate-500">With neither set, tickets arrive with no team and no assignee and wait in the queue.</p>
      )}
    </div>
  );
}

export function KeyRoutingDialog({ apiKey, onClose, onSaved }: { apiKey: any; onClose: () => void; onSaved: () => void }) {
  const [v, setV] = useState<Routing>({
    default_department_id: apiKey.default_department_id ?? null, default_team_id: apiKey.default_team_id ?? null,
  });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const save = async () => {
    setBusy(true); setErr(null);
    const r = await hdCall("put", `/itsm-integrations/api-keys/${apiKey.id}/routing`, v);
    setBusy(false);
    if (r.ok) onSaved(); else setErr(r.error || "Could not save the routing. Please try again.");
  };
  return (
    <Modal open onClose={() => !busy && onClose()} title={`Routing for “${apiKey.name}”`}
      subtitle="New tickets and alerts from this key go to this team and are auto-assigned there."
      footer={<><Btn variant="ghost" onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" busy={busy} onClick={save}>Save</Btn></>}>
      <FormError msg={err} />
      <KeyRoutingFields value={v} onChange={setV} />
      <p className="mb-0 mt-3 text-[12px] text-slate-500">Tickets already open keep their team.</p>
    </Modal>
  );
}
