"use client";

import { useMemo, useState } from "react";
import { Headset, Pencil, Search } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { Avatar, Chip, AVAIL_CHIP, PageHeader, RefreshBtn, Table, Empty, ErrorBanner, Loading, useHd } from "../_ui";
import { SkillChips, SkillEditor, SkillsHowTo } from "../_skills";
import { HelpDeskAccess } from "./_access";
import { NewBtn, Btn, hdCall } from "../_admin";
import { AgentForm } from "../settings/_sections";
import { alertDialog } from "../_confirm";

export default function AgentsPage() {
  const { data, loading, error, reload } = useHd<any>("/helpdesk/agents");
  const skills = useHd<{ agents: Record<string, any[]>; known: string[] }>("/helpdesk/skills");
  const canManage = usePermissions().hasPermission("helpdesk:settings:manage");
  const [editing, setEditing] = useState<any | null>(null);
  // rd-flows: one "Agents & access" page (the old Settings → Agents is merged in): add, (de)activate, skills, access
  const statuses = useHd<{ agent_statuses: any[] }>(canManage ? "/helpdesk/agent-statuses" : "/helpdesk/agents");
  const enabledStatuses = (statuses.data?.agent_statuses || []).filter((x: any) => x.enabled);
  const [adding, setAdding] = useState(false);
  const [pending, setPending] = useState<string | null>(null);
  const setActive = async (email: string, is_active: boolean) => {
    setPending(email);
    const r = await hdCall("post", `/helpdesk/agents/${encodeURIComponent(email)}/active`, { is_active });
    setPending(null);
    if (r.ok) reload(); else void alertDialog(r.error || "The change did not go through. Please try again.", "Could not update");
  };
  const [q, setQ] = useState("");
  const agents: any[] = Array.isArray(data?.agents) ? data.agents : [];
  const rows = useMemo(() => {
    const s = q.toLowerCase();
    const sk = skills.data?.agents || {};
    return agents.filter((a) => !s || [a.agent_name, a.email, a.name].some((v) => (v || "").toLowerCase().includes(s))
      || (sk[a.name] || []).some((x) => x.skill.includes(s)));
  }, [agents, q, skills.data]);

  return (
    <div className="space-y-5 p-6">
      <PageHeader icon={Headset} title="Agents & access" subtitle={`${agents.length} support agent${agents.length === 1 ? "" : "s"} · who works tickets, their skills, and who may use the Help Desk`}
        actions={<>
          <div className="relative">
            <Search size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
            <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search agents or skills…"
              className="w-60 rounded-lg border border-slate-200 bg-white py-1.5 pl-9 pr-3 text-sm outline-none focus:border-[var(--color-base)]" />
          </div>
          <RefreshBtn onClick={reload} loading={loading} />
          {canManage && <NewBtn label="New agent" onClick={() => setAdding(true)} disabled={enabledStatuses.length === 0} />}
        </>} />
      <SkillsHowTo />
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="agents" /> : rows.length === 0 ? <Empty icon={Headset} title="No agents found" hint={q ? "Try a different search." : canManage ? "Switch on Agent for a user under Help Desk access below." : undefined} /> : (
        <Table head={["Agent", "Email", "Team", "Skills", "Availability", "Status", ...(canManage ? [""] : [])]}>
          {rows.map((a) => {
            const active = a.is_active !== false && a.is_active !== 0;
            return (
              <tr key={a.name} className="hover:bg-slate-50">
                <td className="px-4 py-2.5"><div className="flex items-center gap-3"><Avatar name={a.agent_name || a.name} size={32} /><span className="font-medium text-[var(--color-text)]">{a.agent_name || a.name}</span></div></td>
                <td className="px-4 py-2.5 text-slate-600">{a.email || a.name || "—"}</td>
                <td className="px-4 py-2.5 text-slate-600">{Array.isArray(a.teams) && a.teams.length ? a.teams.join(", ") : "—"}</td>
                <td className="px-4 py-2.5">
                  <div className="flex items-center gap-1.5">
                    <SkillChips skills={skills.data?.agents?.[a.name]} empty="No skills yet" />
                    {canManage && <button aria-label={`Edit skills for ${a.agent_name || a.name}`} onClick={() => setEditing(a)} className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-[#64748B] hover:bg-[#F6F7FB]"><Pencil size={13} /></button>}
                  </div>
                </td>
                <td className="px-4 py-2.5"><Chip value={a.availability || "Unavailable"} map={AVAIL_CHIP} /></td>
                <td className="px-4 py-2.5"><span className="inline-flex items-center gap-1.5 text-xs text-slate-600"><span className={`h-2 w-2 rounded-full ${active ? "bg-emerald-500" : "bg-slate-300"}`} />{active ? "Active" : "Inactive"}</span>
                  {a.can_work === false && <span className="mt-0.5 block text-[11px] font-semibold text-amber-700" title="Their role can't view and edit tickets: give them the Help Desk Agent role below.">No ticket access</span>}</td>
                {canManage && (
                  <td className="px-4 py-2.5 text-right">
                    <Btn variant={active ? "ghost" : "primary"} busy={pending === a.email} onClick={() => setActive(a.email, !active)}>{active ? "Deactivate" : "Activate"}</Btn>
                  </td>
                )}
              </tr>
            );
          })}
        </Table>
      )}
      {editing && (
        <SkillEditor title={`Skills: ${editing.agent_name || editing.name}`} levelLabel="Proficiency"
          subtitle="Used by skills-based routing to pick who gets a ticket."
          path={`/helpdesk/agents/${encodeURIComponent(editing.name)}/skills`} initial={skills.data?.agents?.[editing.name] || []}
          known={skills.data?.known || []} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); skills.reload(); }} />
      )}
      {canManage && <HelpDeskAccess onAgentsChanged={reload} />}
      {adding && <AgentForm statuses={enabledStatuses} onClose={() => setAdding(false)} onSaved={() => { setAdding(false); reload(); }} />}
    </div>
  );
}
