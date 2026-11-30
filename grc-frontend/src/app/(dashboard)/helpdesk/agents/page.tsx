"use client";

/**
 * Agents & access (r13, owner): ONE list, one row per person (GET /helpdesk/people): their Help Desk access
 * levels (Requester / Agent / Admin, the preset roles), their Administration teams, skills, availability, and
 * WHY they can't take tickets yet, each reason with its one-click fix (Give agent access, Activate, Add to
 * team). Agent rows whose email is no user here (old seeded demo agents) are flagged; removing one asks first.
 * URL state: ?team=<id> (one team, with "Add an agent to <team>"), ?show=ready|blocked|orphans, ?q=.
 */
import { Suspense, useMemo, useState } from "react";
import Link from "next/link";
import { Headset, Pencil, Plus, Search, UserPlus, X } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { useQueryParam } from "@/lib/useQueryParam";
import { AVAIL_CHIP, Avatar, Chip, Empty, ErrorBanner, Loading, PageHeader, RefreshBtn, useHd } from "../_ui";
import { Btn, Field, FormError, Modal, Select, Toggle, hdCall } from "../_admin";
import { KpiStrip, KpiTile } from "../_kit";
import { HowThisWorks } from "../_how";
import { SkillChips, SkillEditor, SkillsHowTo } from "../_skills";
import { alertDialog, confirmDialog } from "../_confirm";

type TeamRef = { id: number; name: string };
type Person = {
  email: string; user_id: number | null; name: string; roles: string[]; platform_admin: boolean; is_user: boolean;
  agent: { name: string; is_active: boolean; availability: string } | null;
  teams: (TeamRef & { member_id?: number })[]; can_work: boolean; blockers: string[];
};
type PeopleRes = { people: Person[]; teams: (TeamRef & { active: boolean })[] };

const ROLES: { key: string; label: string; hint: string }[] = [
  { key: "requester", label: "Requester", hint: "Raise and track their own requests, read the knowledge base" },
  { key: "agent", label: "Agent", hint: "Work the ticket queue; offered as an assignee" },
  { key: "admin", label: "Admin", hint: "Everything an agent can do, plus Service Desk Admin" },
];
const REASON: Record<string, string> = {
  not_a_user: "Not a user here",
  deactivated: "Sign-in switched off",
  no_agent: "No agent access",
  inactive: "Agent switched off",
  no_ticket_access: "Their role can't open tickets",
  no_team: "In no team",
};
const SHOWS = ["", "ready", "blocked", "orphans"] as const;
type Show = (typeof SHOWS)[number];

export default function AgentsPage() {
  return <Suspense fallback={<Loading what="agents" />}><AgentsAndAccess /></Suspense>;
}

function AgentsAndAccess() {
  const { data, loading, error, reload } = useHd<PeopleRes>("/helpdesk/people");
  const skills = useHd<{ agents: Record<string, any[]>; known: string[] }>("/helpdesk/skills");
  const canManage = usePermissions().hasPermission("helpdesk:settings:manage");
  const [q, setQ] = useQueryParam<string>("q", "", (v) => v.length <= 100);
  const [show, setShow] = useQueryParam<Show>("show", "", SHOWS);
  const [teamParam, setTeam] = useQueryParam<string>("team", "", (v) => /^\d+$/.test(v));
  const [editing, setEditing] = useState<Person | null>(null);
  const [adding, setAdding] = useState<{ person?: Person; teamId?: number } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const people = data?.people || [];
  const teams = data?.teams || [];
  const team = teams.find((t) => String(t.id) === teamParam);
  const inTeam = team ? people.filter((p) => p.teams.some((t) => t.id === team.id)) : people;
  const ready = inTeam.filter((p) => p.blockers.length === 0);
  const orphans = inTeam.filter((p) => p.blockers.includes("not_a_user"));
  const rows = useMemo(() => {
    const s = q.trim().toLowerCase();
    const sk = skills.data?.agents || {};
    return inTeam
      .filter((p) => show === "ready" ? !p.blockers.length : show === "blocked" ? p.blockers.length > 0
        : show === "orphans" ? p.blockers.includes("not_a_user") : true)
      .filter((p) => !s || [p.name, p.email, ...p.teams.map((t) => t.name)].some((v) => (v || "").toLowerCase().includes(s))
        || (sk[p.email] || []).some((x: any) => String(x.skill).includes(s)));
  }, [inTeam, q, show, skills.data]);

  const run = async (key: string, call: () => ReturnType<typeof hdCall>, failTitle: string) => {
    setBusy(key);
    const r = await call();
    setBusy(null);
    if (r.ok) reload(); else void alertDialog(r.error || "The change did not go through. Please try again.", failTitle);
    return r.ok;
  };
  const setRole = (p: Person, role: string, on: boolean) => p.user_id != null &&
    run(`${p.email}:${role}`, () => hdCall("post", `/helpdesk/hd-roles/${on ? "grant" : "revoke"}`, { user_id: p.user_id, role }), "Could not change access");
  const setActive = (p: Person, on: boolean) =>
    run(`${p.email}:active`, () => hdCall("post", `/helpdesk/agents/${encodeURIComponent(p.agent!.name)}/active`, { is_active: on }), "Could not update");
  // r13 #29: the same membership row Administration -> Teams removes (DELETE /admin/teams/{id}/members/{member})
  const leaveTeam = async (p: Person, t: TeamRef & { member_id?: number }) => {
    if (t.member_id == null) return;
    if (!(await confirmDialog({ title: `Remove ${p.name} from ${t.name}?`, danger: true, confirmLabel: "Remove from team",
      message: `${p.name} stops getting ${t.name}'s tickets. Tickets already assigned to them stay with them.` }))) return;
    void run(`${p.email}:team${t.id}`, () => hdCall("delete", `/admin/teams/${t.id}/members/${t.member_id}`), "Could not remove from the team");
  };
  const removeOrphan = async (p: Person) => {
    if (!(await confirmDialog({ title: "Remove this agent?", danger: true, confirmLabel: "Remove",
      message: `${p.name} (${p.email}) is not a user in this workspace, so they can never sign in or take tickets. Remove them from the agent list? Tickets they were on keep their history.` }))) return;
    void run(`${p.email}:rm`, () => hdCall("post", "/helpdesk/people/orphan-agent/remove", { email: p.email }), "Could not remove");
  };

  return (
    <div className="min-w-0 space-y-3">
      <PageHeader icon={Headset} title="Agents & access"
        subtitle="Everyone who uses the Help Desk: their access, teams and skills, and what stops them taking tickets."
        actions={<>
          <div className="relative">
            <Search size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
            <input value={q} onChange={(e) => setQ(e.target.value || null, { replace: true })} placeholder="Search people, teams, skills…" aria-label="Search people"
              className="w-60 rounded-lg border border-slate-200 bg-white py-1.5 pl-9 pr-3 text-sm outline-none focus:border-[var(--color-base)]" />
          </div>
          <RefreshBtn onClick={() => { reload(); skills.reload(); }} loading={loading} />
        </>} />
      <HowThisWorks id="agents-access">
        <p className="m-0 mb-2">Switch a level on to grant it at once. <b>Agent</b> adds them to the assignee list; routing only reaches
          agents who are in a team (teams are managed in <Link href="/admin/teams" className="font-medium text-[#005B96] hover:underline">Administration → Teams</Link>).
          These are the same roles as <Link href="/admin/users" className="font-medium text-[#005B96] hover:underline">Administration → Users</Link>.
          Platform administrators already have every level.</p>
        <SkillsHowTo />
      </HowThisWorks>

      {team && (
        <div className="flex flex-wrap items-center gap-2 rounded-xl border border-[#BFDBFE] bg-[#EFF6FF] px-3 py-2 text-[12.5px] text-[#1E3A5F]">
          <span>Showing team <b>{team.name}</b>: {inTeam.length} {inTeam.length === 1 ? "person" : "people"}, {ready.length} can take tickets.</span>
          {canManage && <Btn variant="primary" icon={<UserPlus size={14} />} onClick={() => setAdding({ teamId: team.id })}>Add an agent to {team.name}</Btn>}
          <button type="button" onClick={() => setTeam(null)} className="ml-auto inline-flex items-center gap-1 font-semibold text-[#005B96] hover:underline"><X size={13} /> Show everyone</button>
        </div>
      )}

      {error && <ErrorBanner msg="We couldn't load the people list. Press Refresh to try again." />}
      {loading && !data ? <Loading what="people" /> : (
        <>
          <KpiStrip>
            <KpiTile label="People" value={inTeam.length} sub={team ? `in ${team.name}` : "with Help Desk access or an agent record"} hint="Show everyone" onClick={() => setShow(null)} />
            <KpiTile label="Can take tickets" value={ready.length} tone={ready.length ? "good" : "warn"} sub="agent, active, in a team" hint="Show the people tickets can be assigned to" onClick={() => setShow("ready")} />
            <KpiTile label="Can't take tickets" value={inTeam.length - ready.length} sub="each row says why" hint="Show the people who can't take tickets, with the fix" onClick={() => setShow("blocked")} />
            <KpiTile label="Not users here" value={orphans.length} tone={orphans.length ? "warn" : "default"} sub="old seeded agents" hint="Show agent records whose email is no user in this workspace" onClick={() => setShow("orphans")} />
          </KpiStrip>
          {rows.length === 0 ? (
            <Empty icon={Headset} title="Nobody matches" hint={q || show ? "Clear the search or pick another tile." : "Invite people in Administration → Users, then give them Help Desk access here."} />
          ) : (
            <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
              <table className="w-full text-sm">
                <thead className="sticky top-0 bg-[#EEF3F8] text-left text-[11px] font-bold uppercase tracking-wider text-[#475569]">
                  <tr>
                    <th className="px-3 py-2">Person</th>
                    {/* qa5 B3: the three levels share one column so the table fits its card at 1280 */}
                    <th className="px-2 py-2" title="Requester, Agent and Admin: switch a level on to grant it">Access</th>
                    <th className="px-3 py-2">Teams</th><th className="px-3 py-2">Skills</th><th className="px-3 py-2">Availability</th>
                    <th className="whitespace-nowrap px-3 py-2">Can take tickets?</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {rows.map((p) => (
                    <tr key={p.email} className="align-top hover:bg-slate-50">
                      <td className="px-3 py-2">
                        <div className="flex items-start gap-2.5">
                          <Avatar name={p.name} size={30} />
                          <div className="min-w-0">
                            <div className="font-medium text-[var(--color-text)]">{p.name}
                              {p.platform_admin && <span className="ml-1.5 rounded-full bg-sky-50 px-2 py-0.5 text-[11px] font-medium text-sky-700">Platform admin</span>}</div>
                            <div className="break-all text-xs text-slate-500">{p.email}</div>
                          </div>
                        </div>
                      </td>
                      <td className="px-2 py-2">
                        {p.user_id == null ? <span className="text-xs text-slate-400">–</span> : (
                          <div className="flex flex-col gap-1">
                            {ROLES.map((r) => (
                              <div key={r.key} title={r.hint} className={`flex items-center justify-between gap-2 whitespace-nowrap text-[11.5px] text-[#475569] ${busy === `${p.email}:${r.key}` ? "opacity-50" : ""}`}>
                                {r.label}
                                <Toggle checked={p.roles.includes(r.key)} onChange={(v) => canManage && setRole(p, r.key, v)} ariaLabel={`${r.label} for ${p.name}`} />
                              </div>
                            ))}
                          </div>
                        )}
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex flex-wrap items-center gap-1">
                          {p.teams.map((t) => (
                            <span key={t.id} className="inline-flex items-center rounded-full bg-[#EEF1F5] text-[11.5px] font-medium text-[#334155]">
                              <button type="button" onClick={() => setTeam(String(t.id))} title={`Show everyone in ${t.name}`}
                                className="rounded-full px-2 py-0.5 hover:bg-[#E2E5EC]">{t.name}</button>
                              {canManage && t.member_id != null && (
                                <button type="button" onClick={() => leaveTeam(p, t)} aria-label={`Remove ${p.name} from ${t.name}`} title={`Remove from ${t.name}`}
                                  className="-ml-1 mr-0.5 rounded-full p-0.5 text-[#94A3B8] hover:bg-rose-50 hover:text-rose-600"><X size={11} /></button>
                              )}
                            </span>
                          ))}
                          {canManage && p.user_id != null && (
                            <button type="button" onClick={() => setAdding({ person: p })} aria-label={`Add ${p.name} to a team`}
                              className="inline-flex items-center gap-0.5 rounded-full px-1.5 py-0.5 text-[11.5px] font-semibold text-[#005B96] hover:bg-[#005B96]/10"><Plus size={12} /> Team</button>
                          )}
                        </div>
                      </td>
                      <td className="px-3 py-2">
                        {p.agent ? (
                          <div className="flex items-center gap-1.5">
                            <SkillChips skills={skills.data?.agents?.[p.agent.name]} empty="No skills yet" />
                            {canManage && <button aria-label={`Edit skills for ${p.name}`} onClick={() => setEditing(p)} className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-[#64748B] hover:bg-[#F6F7FB]"><Pencil size={13} /></button>}
                          </div>
                        ) : <span className="text-xs text-slate-400">–</span>}
                      </td>
                      <td className="px-3 py-2">{p.agent ? <Chip value={p.agent.availability} map={AVAIL_CHIP} /> : <span className="text-xs text-slate-400">–</span>}</td>
                      <td className="min-w-[11.5rem] px-3 py-2">
                        <Readiness p={p} canManage={canManage} busy={busy}
                          giveAgent={() => setRole(p, "agent", true)} activate={() => setActive(p, true)} deactivate={() => setActive(p, false)}
                          addTeam={() => setAdding({ person: p })} remove={() => removeOrphan(p)} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      {editing?.agent && (
        <SkillEditor title={`Skills: ${editing.name}`} levelLabel="Proficiency" subtitle="Used by skills-based routing to pick who gets a ticket."
          path={`/helpdesk/agents/${encodeURIComponent(editing.agent.name)}/skills`} initial={skills.data?.agents?.[editing.agent.name] || []}
          known={skills.data?.known || []} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); skills.reload(); }} />
      )}
      {adding && <AddToTeam people={people} teams={teams} person={adding.person} teamId={adding.teamId}
        onClose={() => setAdding(null)} onSaved={() => { setAdding(null); reload(); }} />}
    </div>
  );
}

function Readiness({ p, canManage, busy, giveAgent, activate, deactivate, addTeam, remove }: {
  p: Person; canManage: boolean; busy: string | null;
  giveAgent: () => void; activate: () => void; deactivate: () => void; addTeam: () => void; remove: () => void;
}) {
  const fix = (label: string, onClick: () => void, key: string, danger = false) => canManage && (
    <button type="button" onClick={onClick} disabled={busy === key}
      className={`rounded-md px-1.5 py-0.5 text-[11.5px] font-semibold disabled:opacity-50 ${danger ? "text-rose-700 hover:bg-rose-50" : "text-[#005B96] hover:bg-[#005B96]/10"}`}>{label}</button>
  );
  if (!p.blockers.length) {
    return (
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-emerald-700"><span className="h-2 w-2 rounded-full bg-emerald-500" />Ready</span>
        {fix("Switch off", deactivate, `${p.email}:active`)}
      </div>
    );
  }
  const giveKey = `${p.email}:agent`;
  return (
    <ul className="m-0 flex list-none flex-col gap-0.5 p-0">
      {p.blockers.map((b) => (
        <li key={b} className={`flex items-center gap-1 text-xs ${b === "not_a_user" ? "flex-nowrap whitespace-nowrap" : "flex-wrap"}`}>
          {b === "not_a_user"
            ? <span title="This address has no user account in this workspace, so it can't sign in or take tickets"
                className="rounded-full border border-rose-200 bg-rose-50 px-2 py-0.5 text-[11px] font-semibold text-rose-700">{REASON[b]}</span>
            : <span className="font-semibold text-amber-700">{REASON[b] || "Can't take tickets"}</span>}
          {b === "not_a_user" && fix("Remove", remove, `${p.email}:rm`, true)}
          {b === "deactivated" && <Link href="/admin/users" className="font-semibold text-[#005B96] hover:underline">Administration → Users</Link>}
          {/* one "Give agent access" per person, on the first reason it fixes (qa5: it showed twice) */}
          {(b === "no_agent" || b === "no_ticket_access") && b === p.blockers.find((x) => x === "no_agent" || x === "no_ticket_access")
            && fix("Give agent access", giveAgent, giveKey)}
          {b === "inactive" && fix("Activate", activate, `${p.email}:active`)}
          {b === "no_team" && fix("Add to team", addTeam, "")}
        </li>
      ))}
    </ul>
  );
}

/** Add a person to an Administration team (POST /admin/teams/{id}/members). From a team's view ("Add an agent
 *  to <team>") the person is picked and also given agent access when they lack it. */
function AddToTeam({ people, teams, person, teamId, onClose, onSaved }: {
  people: Person[]; teams: (TeamRef & { active: boolean })[]; person?: Person; teamId?: number; onClose: () => void; onSaved: () => void;
}) {
  const [tid, setTid] = useState(teamId ? String(teamId) : "");
  const [who, setWho] = useState(person?.email || "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const team = teams.find((t) => String(t.id) === tid);
  const chosen = people.find((p) => p.email === who);
  const candidates = people.filter((p) => p.user_id != null && !p.blockers.includes("deactivated") && !(team && p.teams.some((t) => t.id === team.id)));
  const save = async () => {
    if (!team || !chosen?.user_id) { setErr("Pick a team and a person."); return; }
    setBusy(true); setErr(null);
    if (!chosen.teams.some((t) => t.id === team.id)) {
      const r = await hdCall("post", `/admin/teams/${team.id}/members`, { user_id: chosen.user_id });
      if (!r.ok) {
        setBusy(false);
        setErr(r.error && !/forbidden|permission/i.test(r.error) ? r.error : "You can't change teams. Ask an administrator (Administration → Teams).");
        return;
      }
    }
    if (teamId && !chosen.roles.includes("agent") && !chosen.platform_admin) {
      const g = await hdCall("post", "/helpdesk/hd-roles/grant", { user_id: chosen.user_id, role: "agent" });
      if (!g.ok) { setBusy(false); setErr(`Added to ${team.name}, but agent access could not be given: ${g.error || "please try again"}.`); return; }
    }
    setBusy(false);
    onSaved();
  };
  return (
    <Modal open onClose={() => !busy && onClose()} title={teamId && team ? `Add an agent to ${team.name}` : `Add ${person?.name || "someone"} to a team`}
      subtitle={teamId ? "They join the team and get agent access if they don't have it." : "Routing only reaches agents who are in a team."}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" busy={busy} onClick={save}>Add</Btn></>}>
      <FormError msg={err} />
      <div className="grid gap-3">
        {!person && (
          <Field label="Person" required>
            <Select value={who} onChange={(e) => setWho(e.target.value)} aria-label="Person">
              <option value="">Choose someone…</option>
              {candidates.map((p) => <option key={p.email} value={p.email}>{p.name} ({p.email})</option>)}
            </Select>
          </Field>
        )}
        {!teamId && (
          <Field label="Team" required>
            <Select value={tid} onChange={(e) => setTid(e.target.value)} aria-label="Team">
              <option value="">Choose a team…</option>
              {teams.filter((t) => t.active && !person?.teams.some((x) => x.id === t.id)).map((t) => <option key={t.id} value={String(t.id)}>{t.name}</option>)}
            </Select>
          </Field>
        )}
        <p className="m-0 text-[11.5px] text-slate-500">Teams are managed in <Link href="/admin/teams" className="font-medium text-[#005B96] hover:underline">Administration → Teams</Link>.</p>
      </div>
    </Modal>
  );
}
