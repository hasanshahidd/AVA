"use client";

/**
 * Governance → Roles and Support groups as cards.
 * Roles: each Help Desk role is mapped to a CAIVA role (rbac_preset = the CAIVA role name); the card
 * shows what that mapping grants (permissions) and who holds it (members), from GET …/roles.
 * Support groups: escalation ladders (GRP-NAME-L1 → L2 → L3) with tier badges and the team for each
 * level, then the other groups. An unmapped group says so and offers the team picker.
 * Private file: not a route.
 */
import { useState } from "react";
import Link from "next/link";
import { ArrowRight, KeyRound, Layers, Pencil, Plus, Trash2, Users } from "lucide-react";
import { RefreshBtn, useHd } from "../../_ui";
import { BoxLabel, Card, KpiStrip, KpiTile } from "../../_kit";
import { Btn, Field, FormError, Input, Modal, Section, Select, Textarea } from "../../_admin";
import { HowThisWorks } from "../../_how";
import { confirmDialog } from "../../_confirm";
import { EmptyAction, G, Gate, IconBtn, call, toList, useAct, useSave } from "./_gov_ui";

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

// ════════════════════════════════════════════════════════════════════════════
// Roles
// ════════════════════════════════════════════════════════════════════════════
function RoleModal({ role, avaRoles, onClose, onSaved }: { role: any; avaRoles: any[]; onClose: () => void; onSaved: () => void }) {
  const [preset, setPreset] = useState(role.rbac_preset || "");
  const [description, setDescription] = useState(role.description || "");
  const { saving, err, save } = useSave(onSaved);
  const submit = () => save(() => call("patch", `${G}/roles/${role.id}`, { rbac_preset: preset.trim(), description: description.trim() || null }));
  const known = avaRoles.some((r) => r.name === preset);
  return (
    <Modal open onClose={onClose} title={`Edit ${role.name || role.code}`} subtitle={role.code}
      footer={<>
        <Btn onClick={onClose}>Cancel</Btn>
        <Btn variant="primary" busy={saving} onClick={submit}>Save changes</Btn>
      </>}>
      <FormError msg={err} />
      <div className="space-y-3">
        <Field label="CAIVA role" hint="People who hold this CAIVA role act as this Help Desk role (approvals, escalation notices). Pick None to clear the mapping.">
          <Select value={preset} onChange={(e) => setPreset(e.target.value)} autoFocus>
            <option value="">None (not mapped)</option>
            {avaRoles.map((r) => <option key={r.name} value={r.name}>{r.name} · {plural(r.members, "member")}</option>)}
            {preset && !known && <option value={preset}>{preset} (no longer exists)</option>}
          </Select>
        </Field>
        <Field label="Description"><Textarea value={description} onChange={(e) => setDescription(e.target.value)} /></Field>
      </div>
    </Modal>
  );
}

export function RolesTab() {
  const hd = useHd<any>(`${G}/roles`);
  const [edit, setEdit] = useState<any | null>(null);
  const roles: any[] = toList(hd.data, "roles");
  const avaRoles: any[] = toList(hd.data, "ava_roles");
  const mapped = roles.filter((r) => r.rbac_preset && r.permissions != null);
  const missing = roles.filter((r) => r.rbac_preset && r.permissions == null);
  const people = mapped.reduce((n, r) => n + (r.members || 0), 0);
  const firstUnmapped = roles.find((r) => !r.rbac_preset || r.permissions == null);
  return (
    <Section title="Roles" description="Each Help Desk role is mapped to a CAIVA role; the people in that CAIVA role act in this Help Desk role."
      action={<RefreshBtn onClick={hd.reload} loading={hd.loading} />}>
      <HowThisWorks id="gov-roles">
        Help Desk roles (Change Manager, Problem Manager …) are named in approval chains and escalation rules. Map each one
        to the CAIVA role whose members should act in it: those people then get the approvals and notices for that role.
        Permissions are what the CAIVA role allows anywhere in CAIVA; people and permissions are managed in
        Administration → Role Management.
      </HowThisWorks>
      {!hd.loading && !hd.error && roles.length > 0 && (
        <KpiStrip>
          <KpiTile label="Help Desk roles" value={roles.length} sub="from the ITSM baseline" hint="Every Help Desk role. The cards are below."
            onClick={() => document.getElementById("role-cards")?.scrollIntoView({ behavior: "smooth" })} />
          <KpiTile label="Mapped" value={`${mapped.length} of ${roles.length}`} tone={mapped.length < roles.length ? "warn" : "good"}
            sub={mapped.length < roles.length ? `${roles.length - mapped.length} need a CAIVA role` : "every role is mapped"}
            hint={firstUnmapped ? "Opens the first role that still needs a CAIVA role." : "Every role has a CAIVA role."}
            onClick={() => firstUnmapped && setEdit(firstUnmapped)} />
          <KpiTile label="People acting" value={people} sub="members of the mapped CAIVA roles" hint="Members of the CAIVA roles the Help Desk roles map to. The cards are below."
            onClick={() => document.getElementById("role-cards")?.scrollIntoView({ behavior: "smooth" })} />
          <KpiTile label="Broken mappings" value={missing.length} tone={missing.length ? "bad" : "good"}
            sub={missing.length ? "CAIVA role was removed" : "none"} hint={missing.length ? "Opens the first role mapped to a CAIVA role that no longer exists." : "No role points at a removed CAIVA role."}
            onClick={() => missing[0] && setEdit(missing[0])} />
        </KpiStrip>
      )}
      <div id="role-cards" />
      <Gate hd={hd} what="roles">
        {roles.length === 0 ? (
          <EmptyAction icon={KeyRound} title="No Help Desk roles yet"
            hint="Roles come from the ITSM baseline your CAIVA administrator loads when the workspace is set up. When it is loaded, map each role to a CAIVA role here."
            action={<Btn onClick={hd.reload}>Check again</Btn>} />
        ) : (
          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
            {roles.map((r) => {
              const gone = r.rbac_preset && r.permissions == null;
              return (
                <div key={r.id} className={`flex flex-col rounded-xl border bg-white ${gone ? "border-rose-200" : !r.rbac_preset ? "border-amber-200" : "border-[#E2E5EC]"}`}>
                  <div className="flex items-start justify-between gap-2 border-b border-[#EEF1F5] px-4 py-2.5">
                    <div className="min-w-0">
                      <h3 className="m-0 text-[13.5px] font-bold text-[#0F172A]">{r.name || r.code}</h3>
                      <p className="m-0 text-[11.5px] text-[#64748B]">{r.code}</p>
                    </div>
                    <IconBtn title={`Edit ${r.name || r.code}`} onClick={() => setEdit(r)}><Pencil size={14} /></IconBtn>
                  </div>
                  <div className="flex flex-1 flex-col gap-2.5 p-4">
                    <div>
                      <BoxLabel>CAIVA role</BoxLabel>
                      {!r.rbac_preset ? (
                        <button type="button" onClick={() => setEdit(r)} className="text-[12.5px] font-semibold text-amber-700 hover:underline">Not mapped: pick a CAIVA role</button>
                      ) : gone ? (
                        <button type="button" onClick={() => setEdit(r)} className="text-left text-[12.5px] font-semibold text-rose-700 hover:underline">“{r.rbac_preset}” no longer exists: pick another</button>
                      ) : <span className="inline-flex rounded-full bg-indigo-50 px-2 py-0.5 text-[12px] font-semibold text-indigo-700">{r.rbac_preset}</span>}
                    </div>
                    {r.rbac_preset && !gone && (
                      <div className="grid grid-cols-2 gap-2">
                        <div className="rounded-lg bg-[#FAFBFD] px-3 py-2" title="Permissions the CAIVA role grants">
                          <BoxLabel>Permissions</BoxLabel><div className="text-[18px] font-semibold text-[#0F172A]">{r.permissions}</div>
                        </div>
                        <div className="rounded-lg bg-[#FAFBFD] px-3 py-2" title="People who hold the CAIVA role in this workspace">
                          <BoxLabel>Members</BoxLabel><div className={`text-[18px] font-semibold ${r.members ? "text-[#0F172A]" : "text-amber-700"}`}>{r.members}</div>
                        </div>
                      </div>
                    )}
                    <p className="m-0 text-[12.5px] text-[#475569]">{r.description || <span className="text-[#94A3B8]">No description yet.</span>}</p>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </Gate>
      {edit && <RoleModal role={edit} avaRoles={avaRoles} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); hd.reload(); }} />}
    </Section>
  );
}

// ════════════════════════════════════════════════════════════════════════════
// Support groups
// ════════════════════════════════════════════════════════════════════════════
const TIER = /^GRP-([A-Z0-9]+)-L([1-3])$/;
const TIER_TONE = ["bg-sky-50 text-sky-700 ring-sky-200", "bg-violet-50 text-violet-700 ring-violet-200", "bg-rose-50 text-rose-700 ring-rose-200"];

function TeamSelect({ g, teams, busy, onPick }: { g: any; teams: any[]; busy: boolean; onPick: (v: string) => void }) {
  return (
    <Select value={g.team_id != null ? String(g.team_id) : ""} disabled={busy} aria-label={`Team for ${g.name || g.code}`}
      onChange={(e) => onPick(e.target.value)} className={g.team_id == null ? "!border-amber-300 !bg-amber-50/50" : ""}>
      <option value="">Not mapped: pick a team</option>
      {teams.map((t) => <option key={t.id} value={String(t.id)}>{t.team_name || t.name}{t.disabled ? " (inactive)" : ""}</option>)}
      {g.team_id != null && !teams.some((t) => t.id === g.team_id) && <option value={String(g.team_id)}>{g.team || "Team removed"}</option>}
    </Select>
  );
}

function GroupRow({ g, tier, teams, busy, onPick, onDelete }: {
  g: any; tier?: number; teams: any[]; busy: string | null; onPick: (g: any, v: string) => void; onDelete: (g: any) => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-lg border border-[#EEF1F5] bg-[#FAFBFD] px-3 py-2">
      {tier ? <span className={`inline-flex rounded-full px-2 py-0.5 text-[11px] font-bold ring-1 ring-inset ${TIER_TONE[tier - 1]}`}>L{tier}</span> : null}
      <div className="min-w-[160px] flex-1">
        <div className="text-[13px] font-semibold text-[#0F172A]">{g.name || g.code}</div>
        <div className="text-[11.5px] text-[#64748B]">{g.code}</div>
      </div>
      <div className="w-64"><TeamSelect g={g} teams={teams} busy={busy === `g${g.id}`} onPick={(v) => onPick(g, v)} /></div>
      {g.team_id != null && (
        <Link href="/helpdesk/teams" title={`Open Teams to see who is in ${g.team || "this team"}`} className="text-[12px] font-semibold text-[#005B96] hover:underline">Team <ArrowRight size={12} className="inline" /></Link>
      )}
      <IconBtn title={`Delete ${g.code}`} danger disabled={busy === `del${g.id}`} onClick={() => onDelete(g)}><Trash2 size={14} /></IconBtn>
    </div>
  );
}

export function SupportGroupsTab() {
  const hd = useHd<any>(`${G}/support-groups`);
  const tm = useHd<any>("/helpdesk/teams");
  const { err, busy, act } = useAct(hd.reload);
  const [modal, setModal] = useState<"one" | "tiers" | null>(null);
  const groups: any[] = toList(hd.data, "support_groups");
  const teams: any[] = toList(tm.data, "teams");
  const ladders = new Map<string, any[]>();
  const others: any[] = [];
  groups.forEach((g) => {
    const m = TIER.exec(g.code || "");
    if (m) ladders.set(m[1], [...(ladders.get(m[1]) || []), { ...g, tier: Number(m[2]) }]);
    else others.push(g);
  });
  const unmapped = groups.filter((g) => g.team_id == null);
  const complete = Array.from(ladders.values()).filter((l) => [1, 2, 3].every((t) => l.some((g) => g.tier === t && g.team_id != null)));
  const pick = (g: any, v: string) => act(`g${g.id}`, () => call("patch", `${G}/support-groups/${g.id}`, { team_id: v ? Number(v) : null }));
  const remove = async (g: any) => {
    if (!(await confirmDialog({ message: `Delete the support group ${g.code}? Tickets already in it keep the code but stop escalating through it.`, confirmLabel: "Delete", danger: true }))) return;
    act(`del${g.id}`, () => call("delete", `${G}/support-groups/${g.id}`));
  };
  const scrollTo = (id: string) => document.getElementById(id)?.scrollIntoView({ behavior: "smooth" });
  const actions = (
    <div className="flex flex-wrap items-center gap-2">
      <RefreshBtn onClick={hd.reload} loading={hd.loading} />
      <Btn icon={<Plus size={14} />} onClick={() => setModal("one")}>Add support group</Btn>
      <Btn variant="primary" icon={<Layers size={14} />} onClick={() => setModal("tiers")}>Set up L1 / L2 / L3</Btn>
    </div>
  );
  return (
    <Section title="Support groups" description="Who works a ticket at each support level. A missed SLA deadline moves the ticket L1 → L2 → L3."
      action={actions}>
      <HowThisWorks id="gov-support-groups">
        A support group points to a CAIVA team. An escalation ladder is three groups coded GRP-NAME-L1, -L2 and -L3: a
        ticket starts with L1, and when it misses its SLA deadline it moves to L2, then L3, where that team auto-assigns an
        agent. Groups without a level are plain routing targets. The SLA times are set in Settings → SLA policies.
      </HowThisWorks>
      {!hd.loading && !hd.error && groups.length > 0 && (
        <KpiStrip>
          <KpiTile label="Support groups" value={groups.length} sub={`${ladders.size} ladder${ladders.size === 1 ? "" : "s"}, ${others.length} other`}
            hint="Every support group. The ladders are below." onClick={() => scrollTo("sg-ladders")} />
          <KpiTile label="Ready ladders" value={`${complete.length} of ${ladders.size}`} tone={complete.length < ladders.size ? "warn" : "good"}
            sub="L1, L2 and L3 all have a team" hint="Ladders where every level has a team. The ladders are below." onClick={() => scrollTo("sg-ladders")} />
          <KpiTile label="Not mapped" value={unmapped.length} tone={unmapped.length ? "warn" : "good"} sub={unmapped.length ? "pick a team for these" : "every group has a team"}
            hint="Groups with no team: tickets that reach them are not assigned. Jumps to the first one."
            onClick={() => unmapped[0] && scrollTo(`sg-${unmapped[0].id}`)} />
          <KpiTile label="Teams" value={teams.length} sub="CAIVA teams to pick from" hint="Opens Teams." href="/helpdesk/teams" />
        </KpiStrip>
      )}
      {err && <FormError msg={err} />}
      <Gate hd={hd} what="support groups">
        {groups.length === 0 ? (
          <EmptyAction icon={Users} title="No support groups yet"
            hint="Start with Set up L1 / L2 / L3: pick the team for each level and the escalation ladder is ready."
            action={<Btn variant="primary" icon={<Layers size={14} />} onClick={() => setModal("tiers")}>Set up L1 / L2 / L3</Btn>} />
        ) : (
          <div className="flex flex-col gap-3">
            <div id="sg-ladders" />
            {Array.from(ladders.entries()).map(([stem, list]) => {
              const sorted = [...list].sort((a, b) => a.tier - b.tier);
              const missingTiers = [1, 2, 3].filter((t) => !list.some((g) => g.tier === t));
              return (
                <Card key={stem} title={`${sorted[0]?.name?.replace(/\s*L[1-3]$/i, "") || stem} escalation ladder`}
                  subtitle={missingTiers.length ? `Missing level ${missingTiers.map((t) => `L${t}`).join(", ")}: add it with Add support group` : "L1 → L2 → L3 on a missed SLA deadline"}>
                  <div className="flex flex-col gap-2">
                    {sorted.map((g) => <div key={g.id} id={`sg-${g.id}`}><GroupRow g={g} tier={g.tier} teams={teams} busy={busy} onPick={pick} onDelete={remove} /></div>)}
                  </div>
                </Card>
              );
            })}
            {others.length > 0 && (
              <Card title="Other groups" subtitle="Routing targets without an escalation level">
                <div className="flex flex-col gap-2">
                  {others.map((g) => <div key={g.id} id={`sg-${g.id}`}><GroupRow g={g} teams={teams} busy={busy} onPick={pick} onDelete={remove} /></div>)}
                </div>
              </Card>
            )}
          </div>
        )}
      </Gate>
      {modal === "one" && <SupportGroupModal teams={teams} onClose={() => setModal(null)} onSaved={() => { setModal(null); hd.reload(); }} />}
      {modal === "tiers" && <SupportTiersModal teams={teams} onClose={() => setModal(null)} onSaved={() => { setModal(null); hd.reload(); }} />}
    </Section>
  );
}

function TeamPick({ value, onChange, teams, label }: { value: string; onChange: (v: string) => void; teams: any[]; label: string }) {
  return (
    <Select value={value} onChange={(e) => onChange(e.target.value)} aria-label={label}>
      <option value="">Pick a team</option>
      {teams.filter((t) => !t.disabled).map((t) => <option key={t.id} value={String(t.id)}>{t.team_name || t.name}</option>)}
    </Select>
  );
}

function SupportGroupModal({ teams, onClose, onSaved }: { teams: any[]; onClose: () => void; onSaved: () => void }) {
  const [code, setCode] = useState("GRP-");
  const [name, setName] = useState("");
  const [team, setTeam] = useState("");
  const { saving, err, save } = useSave(onSaved);
  const valid = /^GRP-[A-Z0-9]{1,20}(-L[1-3])?$/.test(code) && !!name.trim();
  const submit = () => save(() => call("post", `${G}/support-groups`, { code, name: name.trim(), team_id: team ? Number(team) : null }));
  return (
    <Modal open onClose={onClose} title="Add support group"
      footer={<>
        <Btn onClick={onClose}>Cancel</Btn>
        <Btn variant="primary" busy={saving} onClick={submit} disabled={!valid}>Add group</Btn>
      </>}>
      <FormError msg={err} />
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Code" required hint="GRP-NAME, or GRP-NAME-L1 / -L2 / -L3 for an escalation level. Capitals and digits.">
          <Input value={code} onChange={(e) => setCode(e.target.value.toUpperCase().replace(/[^A-Z0-9-]/g, ""))} placeholder="GRP-NETWORK-L1" />
        </Field>
        <Field label="Name" required><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Network L1" /></Field>
        <Field label="Team" hint="The CAIVA team that works tickets in this group."><TeamPick value={team} onChange={setTeam} teams={teams} label="Team" /></Field>
      </div>
    </Modal>
  );
}

function SupportTiersModal({ teams, onClose, onSaved }: { teams: any[]; onClose: () => void; onSaved: () => void }) {
  const [label, setLabel] = useState("Service Desk");
  const [stem, setStem] = useState("SD");
  const [l1, setL1] = useState("");
  const [l2, setL2] = useState("");
  const [l3, setL3] = useState("");
  const { saving, err, save } = useSave(onSaved);
  const valid = /^[A-Z0-9]{1,20}$/.test(stem) && !!label.trim() && !!l1 && !!l2 && !!l3;
  const submit = () => save(() => call("post", `${G}/support-groups/tiers`, {
    stem, label: label.trim(), l1_team_id: Number(l1), l2_team_id: Number(l2), l3_team_id: Number(l3),
  }));
  return (
    <Modal open onClose={onClose} title="Set up L1 / L2 / L3"
      footer={<>
        <Btn onClick={onClose}>Cancel</Btn>
        <Btn variant="primary" busy={saving} onClick={submit} disabled={!valid}>Create the three levels</Btn>
      </>}>
      <FormError msg={err} />
      <p className="mb-3 text-[13px] text-slate-600">
        Creates GRP-{stem || "…"}-L1, -L2 and -L3. A ticket starts at L1; when it misses its SLA deadline it moves to L2,
        then L3, and the new level&apos;s team auto-assigns an agent. The same team can serve more than one level.
      </p>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Name" required><Input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="e.g. Service Desk" /></Field>
        <Field label="Short code" required hint="Capitals and digits, used in GRP-CODE-L1.">
          <Input value={stem} onChange={(e) => setStem(e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 20))} placeholder="SD" />
        </Field>
        <Field label="L1 team (first line)" required><TeamPick value={l1} onChange={setL1} teams={teams} label="L1 team" /></Field>
        <Field label="L2 team" required><TeamPick value={l2} onChange={setL2} teams={teams} label="L2 team" /></Field>
        <Field label="L3 team" required><TeamPick value={l3} onChange={setL3} teams={teams} label="L3 team" /></Field>
      </div>
    </Modal>
  );
}
