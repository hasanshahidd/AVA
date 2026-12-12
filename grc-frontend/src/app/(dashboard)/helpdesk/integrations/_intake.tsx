"use client";

// Integrations sub-pages for Help Desk intake: API keys for machine callers (ticket and alert
// intake), outbound webhooks (signed JSON or a Microsoft Teams channel) and directory sync.
// Keys and webhook secrets are shown ONCE, right after they are created. Private file: not a route.
import { useState } from "react";
import { Check, Copy, KeyRound, Send, Trash2, Webhook } from "lucide-react";
import { Btn, Field, FormError, Input, Modal, NewBtn, Note, Section, Select, Toggle, hdCall, useConfirmDelete } from "../_admin";
import { ErrorBanner, Loading, Table, useHd } from "../_ui";
import { EmptyCta } from "../_kit";
import { HowThisWorks } from "../_how";
import { fmtDateTime } from "../_dates";
import { KeyRoutingDialog, KeyRoutingFields, routingLabel, type Routing } from "./_key_routing";

type Meta = { scopes: string[]; events: string[]; kinds: string[]; api_objects: Record<string, string[]> };
const SCOPE_LABEL: Record<string, string> = { "tickets:create": "Create tickets", "alerts:ingest": "Send alerts", "alerts:auto_resolve": "Resolve on recovery", "reporting:read": "Power BI / OData (read-only)", "reporting:free_text": "incl. free text" };
const EVENT_LABEL: Record<string, string> = {
  ticket_created: "Ticket created", ticket_assigned: "Ticket assigned", status_changed: "Status changed",
  ticket_resolved: "Ticket resolved", reply_added: "Reply added", sla_breached: "SLA breached",
  ticket_updated: "Ticket updated", change_approved: "Change approved", problem_known_error: "Known error recorded",
  major_incident_declared: "Major incident declared", major_incident_updated: "Major incident update",
};
// r18-api: REST API objects (backend service.API_OBJECTS); each can be read and/or written
const OBJECT_LABEL: Record<string, string> = {
  tickets: "Tickets (all processes)", comments: "Comments and notes", changes: "Change actions", problems: "Problem actions",
  kb: "Knowledge base", cmdb: "CMDB items", catalogue: "Service catalogue", users: "People lookup",
};
const isApiScope = (s: string) => /:(read|write)$/.test(s) && !s.startsWith("reporting:");
/** "Tickets (all processes): read, write · CMDB items: read" for the keys table. */
function apiAccess(scopes: string[]) {
  const by: Record<string, string[]> = {};
  scopes.filter(isApiScope).forEach((s) => { const [o, m] = s.split(":"); (by[o] ||= []).push(m); });
  return Object.entries(by).map(([o, ms]) => `${OBJECT_LABEL[o] || o}: ${ms.sort().join(", ")}`).join(" · ");
}
const inAYear = () => new Date(Date.now() + 365 * 864e5).toISOString().slice(0, 10);
const when = (iso?: string | null) => fmtDateTime(iso, "Never");

function Secret({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="space-y-2">
      <Note>{label} It is not shown again. Store it somewhere safe now.</Note>
      <div className="flex items-center gap-2 rounded-lg border border-[#E2E5EC] bg-[#F6F7FB] px-3 py-2">
        <code className="min-w-0 flex-1 break-all text-[12.5px]">{value}</code>
        <Btn variant="ghost" icon={copied ? <Check size={14} /> : <Copy size={14} />}
          onClick={() => { navigator.clipboard?.writeText(value); setCopied(true); }}>{copied ? "Copied" : "Copy"}</Btn>
      </div>
    </div>
  );
}

function Checks({ options, labels, value, onChange }: { options: string[]; labels: Record<string, string>; value: string[]; onChange: (v: string[]) => void }) {
  return (
    <div className="flex flex-wrap gap-x-4 gap-y-2">
      {options.map((o) => (
        <label key={o} className="flex cursor-pointer items-center gap-2 text-[13px]">
          <input type="checkbox" checked={value.includes(o)}
            onChange={() => onChange(value.includes(o) ? value.filter((x) => x !== o) : [...value, o])} />
          {labels[o] || o}
        </label>
      ))}
    </div>
  );
}

function KeyDialog({ meta, onClose, onDone }: { meta: Meta; onClose: () => void; onDone: () => void }) {
  const [name, setName] = useState("");
  const [scopes, setScopes] = useState<string[]>(["tickets:create"]);
  const [routing, setRouting] = useState<Routing>({ default_department_id: null, default_team_id: null });
  const [actingAs, setActingAs] = useState("");
  const [ips, setIps] = useState("");
  const [expires, setExpires] = useState(inAYear());
  const users = useHd<{ email: string; name: string }[]>("/itsm-integrations/service-users");
  const rest = scopes.some(isApiScope);
  const intake = meta.scopes.filter((s) => !s.startsWith("reporting:") && !isApiScope(s));
  const toggle = (s: string) => setScopes(scopes.includes(s) ? scopes.filter((x) => x !== s) : [...scopes, s]);
  const [raw, setRaw] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const save = async () => {
    if (!name.trim()) return setErr("Give the key a name, for example the tool that will use it.");
    if (!scopes.length) return setErr("Tick at least one thing this key is allowed to do.");
    if (rest && !actingAs) return setErr("Pick the service user the key acts as.");
    setBusy(true); setErr(null);
    const ip_allow = ips.split(/[\s,]+/).map((x) => x.trim()).filter(Boolean);
    const r = await hdCall("post", "/itsm-integrations/api-keys", {
      name: name.trim(), scopes, ...routing, acting_as: rest ? actingAs : null, ip_allow,
      expires_at: expires ? `${expires}T23:59:59` : null,
    });
    setBusy(false);
    if (r.ok) { setRaw(r.data.key); onDone(); } else setErr(r.error || "Could not create the key.");
  };
  return (
    <Modal open onClose={onClose} title="New API key" subtitle="For a monitoring tool, SIEM, script or another system that works with the Help Desk."
      footer={raw ? <Btn variant="primary" onClick={onClose}>Done</Btn> : <>
        <Btn variant="ghost" onClick={onClose}>Cancel</Btn>
        <Btn variant="primary" busy={busy} onClick={save}>Create key</Btn></>}>
      {raw ? <Secret label="This is the API key." value={raw} /> : (
        <div className="space-y-4">
          <Field label="Name" required hint="Who uses it, e.g. “Wazuh manager” or “PRTG”."><Input value={name} onChange={(e) => setName(e.target.value)} /></Field>
          <Field label="Ticket and alert intake"><Checks options={intake} labels={SCOPE_LABEL} value={scopes} onChange={setScopes} /></Field>
          {scopes.some((s) => intake.includes(s)) && <KeyRoutingFields value={routing} onChange={setRouting} />}
          <Field label="REST API access" hint="Any REST key can read published knowledge articles.">
            <div className="grid grid-cols-[1fr_auto_auto] items-center gap-x-5 gap-y-1.5 text-[13px]">
              <span className="text-[11.5px] font-semibold uppercase text-slate-500">Object</span>
              <span className="text-[11.5px] font-semibold uppercase text-slate-500">Read</span>
              <span className="text-[11.5px] font-semibold uppercase text-slate-500">Write</span>
              {Object.entries(meta.api_objects || {}).map(([o, ms]) => (
                <div key={o} className="contents">
                  <span>{OBJECT_LABEL[o] || o}</span>
                  {["read", "write"].map((m) => (
                    <input key={m} type="checkbox" aria-label={`${OBJECT_LABEL[o] || o}: ${m}`} disabled={!ms.includes(m)}
                      checked={scopes.includes(`${o}:${m}`)} onChange={() => toggle(`${o}:${m}`)} className="justify-self-center" />
                  ))}
                </div>
              ))}
            </div>
          </Field>
          {rest && (
            <Field label="Acts as" required hint="The service user the key works as. It never does more than this user may, and the audit log names the user and the key.">
              <Select value={actingAs} onChange={(e) => setActingAs(e.target.value)}>
                <option value="">Pick a user</option>
                {(users.data || []).map((u) => <option key={u.email} value={u.email}>{u.name === u.email ? u.email : `${u.name} (${u.email})`}</option>)}
              </Select>
            </Field>
          )}
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Allowed IP addresses" hint="Optional. Addresses or ranges such as 10.20.0.0/16, separated by commas.">
              <Input value={ips} onChange={(e) => setIps(e.target.value)} placeholder="Any address" />
            </Field>
            <Field label="Expires" hint="Leave empty for a key that never expires.">
              <Input type="date" value={expires} min={new Date().toISOString().slice(0, 10)} onChange={(e) => setExpires(e.target.value)} />
            </Field>
          </div>
          <p className="m-0 text-[12px] text-slate-500">For Power BI or Excel reporting, use “Create read-only key” in the Power BI / OData section below instead.</p>
          <FormError msg={err} />
        </div>
      )}
    </Modal>
  );
}

function HookDialog({ meta, onClose, onDone }: { meta: Meta; onClose: () => void; onDone: () => void }) {
  const [f, setF] = useState({ name: "", kind: "generic", url: "", events: ["ticket_created"] as string[] });
  const [secret, setSecret] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true); setErr(null);
    const { url, ...rest } = f;
    const r = await hdCall("post", "/itsm-integrations/webhooks", { ...rest, secret_url: url });
    setBusy(false);
    if (!r.ok) return setErr(r.error || "Could not save the webhook.");
    onDone();
    if (r.data.secret) setSecret(r.data.secret); else onClose();
  };
  return (
    <Modal open onClose={onClose} title="New webhook" subtitle="Send Help Desk events to another system or a Teams channel."
      footer={secret ? <Btn variant="primary" onClick={onClose}>Done</Btn> : <>
        <Btn variant="ghost" onClick={onClose}>Cancel</Btn>
        <Btn variant="primary" busy={busy} onClick={save}>Save webhook</Btn></>}>
      {secret ? <Secret label="This is the signing secret. The receiver checks the X-CAIVA-Signature header (HMAC-SHA256 of the body) with it." value={secret} /> : (
        <div className="space-y-4">
          <Field label="Name" required><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
          <Field label="Type">
            <Select value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })}>
              <option value="generic">Generic (signed JSON)</option>
              <option value="teams">Microsoft Teams channel</option>
            </Select>
          </Field>
          <Field label="URL" required hint={f.kind === "teams" ? "The Teams channel's Workflows webhook URL." : "The address that receives a POST for each event."}>
            <Input value={f.url} onChange={(e) => setF({ ...f, url: e.target.value })} placeholder="https://" />
          </Field>
          <Field label="Send when"><Checks options={meta.events} labels={EVENT_LABEL} value={f.events} onChange={(events) => setF({ ...f, events })} /></Field>
          {f.events.includes("sla_breached") && <Note>“SLA breached” starts sending once the breach sweep is added to the escalation engine.</Note>}
          <FormError msg={err} />
        </div>
      )}
    </Modal>
  );
}

const RESULT_LABEL: Record<string, string> = {
  seen: "People read", contacts_created: "Contacts created", contacts_updated: "Contacts filled in",
  agents_activated: "Agents activated", agents_deactivated: "Agents deactivated",
  needs_account: "Agents without a CAIVA account", left_directory: "No longer in the directory", skipped_no_email: "Skipped (no email)",
  skipped_upn_only: "Skipped (login name, no mailbox)", group_members: "Agent group members",
  disabled_in_directory: "Disabled in the directory", accounts_disabled: "CAIVA accounts disabled",
  admins_kept: "Administrators left active", accounts_created: "CAIVA accounts created",
};
const MAX_PW = 1024;
const SCHEDULE_LABEL: Record<string, string> = {
  off: "Off (only when I press Run sync)", "5m": "Every 5 minutes", "15m": "Every 15 minutes",
  "30m": "Every 30 minutes", hourly: "Every hour", "4h": "Every 4 hours", "12h": "Every 12 hours", daily: "Every day",
};

const STATUS_TEXT: Record<string, string> = { ok: "finished", blocked: "stopped (nothing changed)", failed: "failed" };

export function DirectorySync() {
  const dir = useHd<any>("/itsm-integrations/directory");
  const people = useHd<any[]>("/itsm-integrations/directory/people");
  const [group, setGroup] = useState<string | null>(null);
  const [insecure, setInsecure] = useState<boolean | null>(null);
  const [source, setSource] = useState<string | null>(null);
  const [conn, setConn] = useState<number | null | undefined>(undefined);
  const [schedule, setSchedule] = useState<string | null>(null);
  const [password, setPassword] = useState("");
  const [savedPw, setSavedPw] = useState("");
  const [replacing, setReplacing] = useState(false);
  const [busy, setBusy] = useState<"save" | "preview" | "run" | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [result, setResult] = useState<any>(null);
  const d = dir.data || {};
  const g = group ?? d.agent_group_dn ?? "";
  const ins = insecure ?? !!d.allow_insecure;
  const src = source ?? d.source ?? "ldap";
  const cid = conn === undefined ? d.entra_connection_id ?? null : conn;
  const sch = schedule ?? d.schedule ?? "off";
  const entra = src === "entra";
  const conns: { id: number; name: string }[] = d.entra_connections || [];
  const pwSaved = !!d.bind_password_saved;
  const canTimer = !!d.can_change_timer;   // timers are Administrator-only
  const timerOn = (d.schedule || "off") !== "off";
  const ready = entra ? !!cid && cid === d.entra_connection_id && d.source === "entra" : d.ldap_configured && (!!password || pwSaved);
  const pwTooLong = password.length > MAX_PW || savedPw.length > MAX_PW;
  const peopleRows = Array.isArray(people.data) ? people.data : [];

  const save = async (extra: Record<string, unknown> = {}) => {
    if (pwTooLong) return setErr("The bind password is too long.");
    if (!entra && sch !== "off" && !pwSaved && !savedPw && !("forget_bind_password" in extra)) {
      return setErr("To run Active Directory / LDAP on a schedule, enter the bind password to save first.");
    }
    setBusy("save"); setErr(null);
    const r = await hdCall("put", "/itsm-integrations/directory", {
      agent_group_dn: g, allow_insecure: ins, source: src, entra_connection_id: cid, ...(canTimer ? { schedule: sch } : {}),
      ...(!entra && savedPw ? { bind_password: savedPw } : {}), ...extra,
    });
    setBusy(null);
    if (r.ok) { setSource(null); setConn(undefined); setSchedule(null); setSavedPw(""); setReplacing(false); dir.reload(); }
    else setErr(r.error || "Save failed.");
  };
  const run = async (dry: boolean, force = false) => {
    if (pwTooLong) return setErr("The bind password is too long.");
    setBusy(dry ? "preview" : "run"); setErr(null); setResult(null);
    const r = await hdCall("post", "/itsm-integrations/directory/sync", { password, dry_run: dry, force });
    setBusy(null);
    dir.reload();
    if (!r.ok) return setErr(r.error || "Sync failed.");
    setResult(r.data);
    if (!dry && !r.data.blocked) { setPassword(""); people.reload(); }
  };

  return (
    <Section title="Directory sync" description="Bring people from Active Directory / LDAP or Microsoft Entra ID into the Help Desk as contacts. Nothing is ever deleted.">
      <HowThisWorks id="hd-directory-sync">
        Pick where people come from. <b>Active Directory / LDAP</b> uses the LDAP connection in Administration. Type its
        bind password for a single run, or save it to let the sync run by itself every hour or day: it is stored encrypted
        and never shown again (Replace changes it). <b>Microsoft Entra ID</b> uses a Microsoft Entra ID connection from
        Administration → Connectors (its app needs the User.Read.All and GroupMember.Read.All application permissions
        with admin consent) and can also run every hour or day.
        Each person becomes a Help Desk contact; their department and manager are recorded. With an agent group set
        (a DN for AD, the group&apos;s Object ID for Entra), its members, including members of nested groups, become agents
        if they already have a CAIVA account. A CAIVA account that came from the directory is disabled when the person is
        removed from the synced OU or filter, or disabled in the directory; each one is written to the audit log. An
        account the sync switched off is switched back on when the person is enabled in the directory again, and email
        and display name follow the directory. A scheduled Active Directory / LDAP run also creates CAIVA accounts for
        new, enabled people, the same way the AD / LDAP import in Administration does. Local accounts and Administrators
        are never disabled. Preview first: it
        shows the counts without changing anything. A run that would switch off more than a fifth of the people stops
        and asks you to confirm; one that would disable more than a fifth of the accounts disables none of them and says
        so. A scheduled run never confirms on its own, so check the last-run line below. Only Administrators can change
        the timer.
      </HowThisWorks>
      {dir.error ? <ErrorBanner msg={dir.error} /> : dir.loading ? <Loading what="directory settings" /> : (
        <div className="space-y-4 rounded-xl border border-[#EEF1F5] bg-white p-4">
          <div className="grid gap-4 sm:grid-cols-3">
            <Field label="Source">
              <Select value={src} onChange={(e) => setSource(e.target.value)}>
                <option value="ldap">Active Directory / LDAP</option>
                <option value="entra">Microsoft Entra ID</option>
              </Select>
            </Field>
            {entra && (
              <Field label="Entra ID connection" hint={conns.length ? undefined : "Add a Microsoft Entra ID connector in Administration → Connectors first."}>
                <Select value={cid ?? ""} onChange={(e) => setConn(e.target.value ? Number(e.target.value) : null)}>
                  <option value="">Pick a connection</option>
                  {conns.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                </Select>
              </Field>
            )}
            {(
              <Field label="Run automatically" hint={!canTimer ? "Only Administrators can change the timer." : entra ? undefined : "Needs the bind password saved below."}>
                {canTimer ? (
                  <Select value={sch} onChange={(e) => setSchedule(e.target.value)}>
                    {Object.entries(SCHEDULE_LABEL).map(([v, label]) => <option key={v} value={v}>{label}</option>)}
                  </Select>
                ) : <p className="m-0 py-2 text-[12.5px] text-slate-700">{SCHEDULE_LABEL[sch] || sch}</p>}
              </Field>
            )}
          </div>
          {!entra && !d.ldap_configured && <Note>Set up the LDAP connection first in Administration (server, base DN and bind DN).</Note>}
          {!entra && d.ldap_configured && <p className="m-0 text-[12.5px] text-slate-600">Directory: <code>{d.ldap_server}</code> · <code>{d.ldap_base_dn}</code></p>}
          {!entra && d.ldap_configured && (
            <Field label="Saved bind password (for scheduled runs)" hint={pwSaved && !replacing ? undefined : "Stored encrypted when you press Save settings; never shown again."}>
              {pwSaved && !replacing ? (
                <div className="flex items-center gap-2 text-[12.5px] text-slate-700">
                  <Check size={14} className="text-emerald-600" /> Saved
                  <Btn variant="ghost" onClick={() => setReplacing(true)}>Replace</Btn>
                  {canTimer || !timerOn ? (
                    <Btn variant="ghost" busy={busy === "save"} onClick={() => save({ forget_bind_password: true, ...(canTimer ? { schedule: "off" } : {}) })}>Remove</Btn>
                  ) : <span className="text-slate-500">(the timer uses it: an Administrator can turn the timer off and remove it)</span>}
                </div>
              ) : (
                <div className="flex items-center gap-2">
                  <Input type="password" autoComplete="new-password" maxLength={MAX_PW} value={savedPw} onChange={(e) => setSavedPw(e.target.value)} placeholder="Service account password" />
                  {replacing && <Btn variant="ghost" onClick={() => { setReplacing(false); setSavedPw(""); }}>Cancel</Btn>}
                </div>
              )}
            </Field>
          )}
          {!entra && savedPw && d.encryption_key_set === false && (
            <Note>This server has no encryption key set (CONNECTOR_MASTER_KEY), so a saved password is only encoded. Ask your administrator to set the key before saving a real password.</Note>
          )}
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Agent group (optional)" hint={entra ? "The Entra group's Object ID. Members (nested groups too) become Help Desk agents if they already have a CAIVA account. Blank = contacts only." : "Members (nested groups too) become Help Desk agents if they already have a CAIVA account. Blank = contacts only."}>
              <Input value={g} onChange={(e) => setGroup(e.target.value)} placeholder={entra ? "00000000-0000-0000-0000-000000000000" : "CN=Service Desk,OU=Groups,DC=bank,DC=local"} />
            </Field>
            <div className="flex flex-col justify-end gap-2 pb-1">
              {!entra && <Toggle checked={ins} onChange={setInsecure} label="Allow an unencrypted ldap:// connection (not recommended)" />}
              <div><Btn variant="ghost" busy={busy === "save"} onClick={() => save()}>Save settings</Btn></div>
            </div>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            {!entra ? (
              <Field label="Bind password for this run" hint={pwSaved ? "Optional: leave blank to use the saved password." : "Used for this run only."}>
                <Input type="password" autoComplete="off" maxLength={MAX_PW} value={password} onChange={(e) => setPassword(e.target.value)} />
              </Field>
            ) : <p className="m-0 self-end pb-2 text-[12.5px] text-slate-600">{ready ? "Uses the saved Entra ID connection." : "Save the source and connection first."}</p>}
            <div className="flex items-end gap-2 pb-1">
              <Btn variant="ghost" busy={busy === "preview"} disabled={!ready} onClick={() => run(true)}>Preview changes</Btn>
              <Btn variant="primary" busy={busy === "run"} disabled={!ready} onClick={() => run(false)}>Run sync</Btn>
            </div>
          </div>
          <FormError msg={err} />
          {result && (
            <div className="rounded-lg border border-[#EEF1F5] bg-[#F6F7FB] p-3 text-[12.5px]">
              <p className="m-0 mb-2 font-semibold text-[#0F172A]">{result.blocked ? "Stopped: nothing has been changed" : result.dry_run ? "Preview: nothing has been changed yet" : "Sync finished"}{result.agents_enabled ? "" : " (contacts only: no agent group set)"}</p>
              {(result.warnings || []).map((w: string) => <div key={w} className="mb-2"><Note>{w}</Note></div>)}
              {result.blocked && !result.dry_run && result.seen > 0 && (
                <div className="mb-2"><Btn variant="danger" busy={busy === "run"} disabled={!ready} onClick={() => run(false, true)}>Run anyway</Btn></div>
              )}
              <div className="grid grid-cols-2 gap-x-6 gap-y-1 sm:grid-cols-4">
                {Object.entries(RESULT_LABEL).map(([k, label]) => <div key={k}><span className="text-slate-500">{label}:</span> <b>{result[k] ?? 0}</b></div>)}
              </div>
              {(result.needs_account_emails || []).length > 0 && (
                <p className="m-0 mt-2 text-slate-600">Create CAIVA accounts in Administration for: {result.needs_account_emails.join(", ")}</p>
              )}
            </div>
          )}
          {d.last_run_at && (
            <p className={`m-0 text-[12px] ${d.last_status === "failed" ? "text-rose-600" : d.last_status === "blocked" ? "text-amber-700" : "text-slate-500"}`}>
              Last run: {when(d.last_run_at)} ({d.last_trigger === "schedule" ? "scheduled" : "by hand"}) {STATUS_TEXT[d.last_status] || ""}
              {d.last_error ? `: ${d.last_error}` : ""}
            </p>
          )}
          {d.next_run_at && <p className="m-0 text-[12px] text-slate-500">Next scheduled run: around {when(d.next_run_at)}</p>}
          {peopleRows.length === 0 && !result && <p className="m-0 text-[12px] text-slate-500">No one synced yet: run a sync (Preview first) to see the people it brings in.</p>}
          {peopleRows.length > 0 && (
            <div>
              <p className="m-0 mb-2 text-[12px] font-semibold text-[#475569]">People from the directory (latest {peopleRows.length})</p>
              <Table head={["Email", "Department", "Manager", "In directory", "Agent"]}>
                {peopleRows.map((p) => (
                  <tr key={p.email} className="hover:bg-slate-50">
                    <td className="px-4 py-2 text-[12.5px]">{p.email}</td>
                    <td className="px-4 py-2 text-[12.5px] text-slate-600">{p.department || "—"}</td>
                    <td className="px-4 py-2 text-[12.5px] text-slate-600">{p.manager_email || "—"}</td>
                    <td className="px-4 py-2 text-[12.5px]">{p.in_directory ? "Yes" : "Left"}</td>
                    <td className="px-4 py-2 text-[12.5px]">{p.agent_managed ? "Synced agent" : "—"}</td>
                  </tr>
                ))}
              </Table>
            </div>
          )}
        </div>
      )}
    </Section>
  );
}

/** The intake address shown in the "how to send" notes. */
export const intakeBase = () =>
  typeof window !== "undefined" ? `${window.location.origin}/api/itsm-integrations` : "/api/itsm-integrations";

// ── Integrations → API keys ─────────────────────────────────────────────────
export function ApiKeysPage() {
  const meta = useHd<Meta>("/itsm-integrations/meta");
  const keys = useHd<any[]>("/itsm-integrations/api-keys");
  const del = useConfirmDelete();
  const [dialog, setDialog] = useState(false);
  const [routeKey, setRouteKey] = useState<any | null>(null);
  const keyRows = Array.isArray(keys.data) ? keys.data : [];
  const base = intakeBase();

  return (
    <div className="space-y-4">
      {meta.error && <ErrorBanner msg={meta.error} />}
      <Section title="API keys" description="A monitoring tool, SIEM, script or other system sends its key in the X-API-Key header."
        action={meta.data && <NewBtn label="New API key" onClick={() => setDialog(true)} />}>
        <HowThisWorks id="int-api-keys">
          <b>API keys</b> let a monitoring tool, SIEM or script raise tickets or alerts (a repeat of the same alert adds a
          note to its open ticket), and let another system use the <b>REST API</b> (see API reference): a REST key acts
          as a service user, never does more than that user may, and can be limited to IP addresses and given an expiry.
          Give each intake key a <b>Routing</b> (a department or a team) so its tickets reach a team and
          are auto-assigned; with “Resolve on recovery”, the tool&apos;s up/recovery alert resolves the ticket and says so on
          its timeline. A key is shown once, right after it is created, so copy it when it appears.
        </HowThisWorks>
        {keys.error ? <ErrorBanner msg={keys.error} /> : keys.loading ? <Loading what="API keys" /> : keyRows.length === 0 ? (
          <EmptyCta icon={KeyRound} title="No API keys yet" hint="Create one, then give it to the tool that will raise tickets or send alerts."
            action={meta.data && <NewBtn label="New API key" onClick={() => setDialog(true)} />} />
        ) : (
          <Table head={["Name", "Key", "Allowed to", "Routes to", "Expires", "Last used", ""]}>
            {keyRows.map((k) => (
              <tr key={k.id} className={k.revoked || k.expired ? "opacity-50" : "hover:bg-slate-50"}>
                <td className="px-4 py-2.5 font-medium">{k.name}{k.revoked ? <span className="ml-2 text-xs text-rose-600">Revoked</span> : k.expired && <span className="ml-2 text-xs text-rose-600">Expired</span>}
                  {k.acting_as && <div className="text-[12px] font-normal text-slate-500">Acts as {k.acting_as}</div>}</td>
                <td className="px-4 py-2.5"><code className="text-[12px]">{k.key_prefix}…</code>
                  {(k.ip_allow || []).length > 0 && <div className="text-[12px] text-slate-500" title={k.ip_allow.join(", ")}>From {k.ip_allow.length === 1 ? k.ip_allow[0] : `${k.ip_allow.length} ranges`}</div>}</td>
                <td className="px-4 py-2.5 text-slate-600">{[(k.scopes || []).filter((s: string) => !isApiScope(s)).map((s: string) => SCOPE_LABEL[s] || s).join(", "), apiAccess(k.scopes || [])].filter(Boolean).join(" · ")}</td>
                <td className="px-4 py-2.5 text-slate-600">{(k.scopes || []).includes("reporting:read") ? "Not used for reporting keys" : (k.scopes || []).some((s: string) => !isApiScope(s)) ? routingLabel(k) : "—"}</td>
                <td className="px-4 py-2.5 text-slate-600">{k.expires_at ? fmtDateTime(k.expires_at) : "Never"}</td>
                <td className="px-4 py-2.5 text-slate-600">{when(k.last_used_at)}{k.last_used_ip && <div className="text-[12px] text-slate-500">from {k.last_used_ip}</div>}</td>
                <td className="px-4 py-2.5 text-right">{!k.revoked && (<div className="flex justify-end gap-1.5">
                  {(k.scopes || []).some((s: string) => !isApiScope(s) && !s.startsWith("reporting:")) && <Btn onClick={() => setRouteKey(k)}>Routing</Btn>}
                  <Btn variant="danger" icon={<Trash2 size={14} />} busy={del.pending === `k${k.id}`}
                    onClick={() => del.run(`k${k.id}`, k.name, () => hdCall("delete", `/itsm-integrations/api-keys/${k.id}`), keys.reload)}>Revoke</Btn></div>)}</td>
              </tr>
            ))}
          </Table>
        )}
        <details className="rounded-lg border border-[#EEF1F5] bg-white px-4 py-3 text-[12.5px] text-slate-600">
          <summary className="cursor-pointer font-medium text-[#0F172A]">How to send tickets and alerts</summary>
          <div className="mt-2 space-y-2">
            <p className="m-0">Send JSON with the headers <code>X-API-Key</code> and <code>X-Tenant-Slug</code> (your tenant ID).</p>
            <p className="m-0"><b>Ticket:</b> POST <code>{base}/intake/tickets</code> with <code>subject</code> (required), <code>description</code>, <code>process</code>, <code>impact</code>/<code>urgency</code> (high, medium, low), <code>host</code> or <code>ip</code> (links the asset), <code>reporter_email</code>.</p>
            <p className="m-0"><b>Alert:</b> POST <code>{base}/intake/alerts</code> with a Wazuh or Splunk alert as-is, a network monitoring template, or <code>source</code>, <code>alert_id</code>, <code>title</code>, <code>severity</code>, <code>host</code>/<code>ip</code>, <code>status</code> (firing or resolved). The same alert again adds a note to its open ticket instead of a new ticket.</p>
          </div>
        </details>
      </Section>
      {dialog && meta.data && <KeyDialog meta={meta.data} onClose={() => setDialog(false)} onDone={keys.reload} />}
      {routeKey && <KeyRoutingDialog apiKey={routeKey} onClose={() => setRouteKey(null)} onSaved={() => { setRouteKey(null); keys.reload(); }} />}
    </div>
  );
}

// ── Integrations → Webhooks ─────────────────────────────────────────────────
export function WebhooksPage() {
  const meta = useHd<Meta>("/itsm-integrations/meta");
  const hooks = useHd<any[]>("/itsm-integrations/webhooks");
  const del = useConfirmDelete();
  const [dialog, setDialog] = useState(false);
  const [testing, setTesting] = useState<number | null>(null);
  const [testMsg, setTestMsg] = useState<Record<number, string>>({});
  const [err, setErr] = useState<string | null>(null);
  const hookRows = Array.isArray(hooks.data) ? hooks.data : [];

  const toggle = async (h: any) => {
    setErr(null);
    const r = await hdCall("put", `/itsm-integrations/webhooks/${h.id}`, { enabled: !h.enabled });
    if (r.ok) hooks.reload(); else setErr(r.error || "The webhook was not switched. Please try again.");
  };
  const test = async (h: any) => {
    setTesting(h.id);
    const r = await hdCall("post", `/itsm-integrations/webhooks/${h.id}/test`);
    setTesting(null);
    setTestMsg((m) => ({ ...m, [h.id]: r.ok ? (r.data.error ? `Not delivered (${r.data.status}): ${r.data.error}` : `Delivered (${r.data.status})`) : (r.error || "The test did not run.") }));
    hooks.reload();
  };

  return (
    <div className="space-y-4">
      {meta.error && <ErrorBanner msg={meta.error} />}
      <FormError msg={err} />
      <Section title="Webhooks" description="Each event is sent once, in the background; the last result is shown here."
        action={meta.data && <NewBtn label="New webhook" onClick={() => setDialog(true)} />}>
        <HowThisWorks id="int-webhooks">
          <b>Webhooks</b> post an event to another system or a Teams channel each time it happens; use <b>Test</b> to check
          delivery. A generic webhook is signed: the receiver checks the X-CAIVA-Signature header with the signing secret,
          which is shown once when the webhook is saved.
        </HowThisWorks>
        {hooks.error ? <ErrorBanner msg={hooks.error} /> : hooks.loading ? <Loading what="webhooks" /> : hookRows.length === 0 ? (
          <EmptyCta icon={Webhook} title="No webhooks yet" hint="Add one to send ticket events to another system or a Microsoft Teams channel."
            action={meta.data && <NewBtn label="New webhook" onClick={() => setDialog(true)} />} />
        ) : (
          <Table head={["Name", "Sends to", "Events", "Last result", "On", ""]}>
            {hookRows.map((h) => (
              <tr key={h.id} className="hover:bg-slate-50">
                <td className="px-4 py-2.5 font-medium">{h.name}<div className="text-[12px] font-normal text-slate-500">{h.kind === "teams" ? "Microsoft Teams" : "Generic JSON"}</div></td>
                <td className="max-w-[260px] break-all px-4 py-2.5 text-slate-600">{h.target}</td>
                <td className="px-4 py-2.5 text-slate-600">{(h.events || []).map((e: string) => EVENT_LABEL[e] || e).join(", ")}</td>
                <td className="px-4 py-2.5 text-slate-600" title={h.last_error || ""}>
                  {testMsg[h.id] || (h.last_status ? `${h.last_status} · ${when(h.last_sent_at)}` : "Not sent yet")}
                </td>
                <td className="px-4 py-2.5"><Toggle checked={!!h.enabled} onChange={() => toggle(h)} ariaLabel={`Send events to ${h.name}`} /></td>
                <td className="px-4 py-2.5 text-right"><div className="flex justify-end gap-1">
                  <Btn variant="subtle" icon={<Send size={14} />} busy={testing === h.id} onClick={() => test(h)}>Test</Btn>
                  <Btn variant="danger" icon={<Trash2 size={14} />} busy={del.pending === `h${h.id}`}
                    onClick={() => del.run(`h${h.id}`, h.name, () => hdCall("delete", `/itsm-integrations/webhooks/${h.id}`), hooks.reload)}>Delete</Btn>
                </div></td>
              </tr>
            ))}
          </Table>
        )}
      </Section>
      {dialog && meta.data && <HookDialog meta={meta.data} onClose={() => setDialog(false)} onDone={hooks.reload} />}
    </div>
  );
}
