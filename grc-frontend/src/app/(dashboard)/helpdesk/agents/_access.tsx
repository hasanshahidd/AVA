"use client";

// Agents → Help Desk access: grant/revoke the three Help Desk access levels
// (requester / agent / admin) per user. GET /helpdesk/hd-roles,
// POST /helpdesk/hd-roles/grant|revoke {user_id, role}. These are the preset RBAC
// roles, so this is a narrowed view of Administration → Users, not a second
// role system. Shown only to Help Desk admins (helpdesk:settings:manage).
import { useMemo, useState } from "react";
import Link from "next/link";
import { Search, ShieldCheck } from "lucide-react";
import { Empty, ErrorBanner, Loading, Table, useHd } from "../_ui";
import { FormError, Section, Toggle, hdCall } from "../_admin";
import { HowThisWorks } from "../_how";

type HdUser = { id: number; email: string; display_name: string; roles: string[]; platform_admin: boolean };
type RolesRes = { roles: { key: string; label: string }[]; users: HdUser[] };

const ROLE_HINT: Record<string, string> = {
  requester: "Raise and track their own requests, read the knowledge base",
  agent: "Work the ticket queue; appears in the assignee list",
  admin: "Everything an agent can do, plus Service Desk Admin",
};

export function HelpDeskAccess({ onAgentsChanged }: { onAgentsChanged: () => void }) {
  const { data, loading, error, reload } = useHd<RolesRes>("/helpdesk/hd-roles");
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const roles = data?.roles || [];
  const users = useMemo(() => {
    const s = q.toLowerCase();
    return (data?.users || []).filter((u) => !s || [u.display_name, u.email].some((v) => (v || "").toLowerCase().includes(s)));
  }, [data, q]);

  const toggle = async (u: HdUser, role: string, on: boolean) => {
    const key = `${u.id}:${role}`;
    if (busy) return;
    setBusy(key); setErr(null);
    const r = await hdCall("post", `/helpdesk/hd-roles/${on ? "grant" : "revoke"}`, { user_id: u.id, role });
    setBusy(null);
    if (!r.ok) { setErr(r.error || "Could not change access."); return; }
    reload();
    if (role === "agent") onAgentsChanged();
  };

  return (
    <Section title="Help Desk access" description="Who can use the Help Desk, and at which level."
      action={<div className="relative">
        <Search size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search users…" aria-label="Search users"
          className="w-60 rounded-lg border border-slate-200 bg-white py-1.5 pl-9 pr-3 text-sm outline-none focus:border-[var(--color-base)]" />
      </div>}>
      <HowThisWorks>
        switch a level on to grant it at once. <b>Requester</b> uses the end-user portal only. <b>Agent</b> works
        tickets and is added to the agent list above as an active assignee; switching it off marks them inactive
        there, so they are no longer offered as an assignee (their tickets stay as they are). <b>Admin</b> also opens Service Desk Admin; turn on Agent too if
        an admin should take tickets. These are the same roles as{" "}
        <Link href="/admin/users" className="font-medium text-[#005B96] hover:underline">Administration → Users</Link>,
        where other platform roles are managed. Platform administrators already have full access.
      </HowThisWorks>
      <FormError msg={err} />
      {error && <ErrorBanner msg={error} />}
      {loading && !data ? <Loading what="users" /> : users.length === 0 ? (
        <Empty icon={ShieldCheck} title={q ? "No users match" : "No users yet"}
          hint={q ? "Try a different search." : "Invite people in Administration → Users, then give them Help Desk access here."} />
      ) : (
        <Table head={["User", ...roles.map((r) => r.key[0].toUpperCase() + r.key.slice(1))]}>
          {users.map((u) => (
            <tr key={u.id} className="hover:bg-slate-50">
              <td className="px-4 py-2.5">
                <div className="font-medium text-[var(--color-text)]">{u.display_name}
                  {u.platform_admin && <span className="ml-2 rounded-full bg-sky-50 px-2 py-0.5 text-[11px] font-medium text-sky-700">Platform admin</span>}
                </div>
                <div className="text-xs text-slate-500">{u.email}</div>
              </td>
              {roles.map((r) => (
                <td key={r.key} className="px-4 py-2.5" title={ROLE_HINT[r.key] || r.label}>
                  <span className={busy === `${u.id}:${r.key}` ? "opacity-50" : ""}>
                    <Toggle checked={u.roles.includes(r.key)} onChange={(v) => toggle(u, r.key, v)} ariaLabel={`${r.label} for ${u.display_name}`} />
                  </span>
                </td>
              ))}
            </tr>
          ))}
        </Table>
      )}
    </Section>
  );
}
