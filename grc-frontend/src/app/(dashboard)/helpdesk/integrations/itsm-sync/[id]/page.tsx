"use client";

// Integrations > Two-way ITSM sync > one connection: on/off, conflict rule, field
// directions, status / priority / team maps, the inbound webhook, and the sync log
// with Retry. Backend: /itsm-integrations/sync/connections/{id} (sync_router.py).
import { useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { ArrowLeft, ArrowLeftRight, Check, Copy, KeyRound, Plus, RefreshCw, RotateCcw, Trash2 } from "lucide-react";
import { Btn, Field, FormError, Input, Note, Section, Select, Toggle, hdCall } from "../../../_admin";
import { Empty, ErrorBanner, Loading, PageHeader, Table, timeAgo, useHd } from "../../../_ui";
import { HowThisWorks } from "../../../_how";
import { confirmDialog } from "../../../_confirm";

type Row = { hd: string; ext: string };
type Cfg = {
  connection: { id: number; name: string; label: string; provider: string; active: boolean };
  enabled: boolean; auto_create: boolean; conflict_rule: string;
  status_map: Row[]; priority_map: Row[]; group_map: Row[]; directions: Record<string, string>;
  suggested: { status_map: Row[]; priority_map: Row[] };
  capabilities: { readable: string[]; writable: string[]; attachments: boolean; webhook: string | null };
  options: { statuses: { label: string; category: string }[]; priorities: string[]; teams: string[] };
  webhook: { mode: string | null; has_secret: boolean; path: string | null; help: string | null; setup: string | null };
  last_poll_at: string | null;
};
const FIELDS: [string, string][] = [["status", "Status"], ["priority", "Priority"], ["assignee", "Assignee (by email)"],
  ["group", "Team / assignment group"], ["resolution", "Resolution notes"], ["comments", "Comments and work notes"],
  ["attachments", "Attachments"]];
const DIR: Record<string, string> = { both: "Both ways", out: "Help Desk → tool only", in: "Tool → Help Desk only", off: "Off" };
const RESULT_CHIP: Record<string, string> = {
  ok: "bg-emerald-50 text-emerald-700", error: "bg-rose-50 text-rose-700", conflict: "bg-amber-50 text-amber-800",
  skipped: "bg-slate-100 text-slate-600", rejected: "bg-rose-50 text-rose-700",
};

function MapEditor({ title, description, rows, onChange, hdOptions, extPlaceholder, suggested }: {
  title: string; description: string; rows: Row[]; onChange: (r: Row[]) => void; hdOptions: string[];
  extPlaceholder: string; suggested?: Row[];
}) {
  const set = (i: number, patch: Partial<Row>) => onChange(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  return (
    <Section title={title} description={description}
      action={<div className="flex gap-1">
        {suggested && suggested.length > 0 && <Btn variant="subtle" icon={<RotateCcw size={14} />} onClick={() => onChange(suggested)}>Use suggested</Btn>}
        <Btn variant="ghost" icon={<Plus size={14} />} onClick={() => onChange([...rows, { hd: hdOptions[0] || "", ext: "" }])}>Add row</Btn>
      </div>}>
      {rows.length === 0 ? (
        <p className="m-0 rounded-lg border border-dashed border-slate-300 bg-white px-4 py-3 text-[12.5px] text-slate-500">
          No rows yet, so this field is not synced. Add a row for each value, e.g. your “{hdOptions[0] || "value"}” = their “{extPlaceholder}”.
        </p>
      ) : (
        <Table head={["Help Desk", "In the tool", ""]}>
          {rows.map((r, i) => (
            <tr key={i}>
              <td className="px-4 py-2"><Select value={r.hd} onChange={(e) => set(i, { hd: e.target.value })} aria-label="Help Desk value">
                {!hdOptions.includes(r.hd) && <option value={r.hd}>{r.hd || "Pick…"}</option>}
                {hdOptions.map((o) => <option key={o} value={o}>{o}</option>)}
              </Select></td>
              <td className="px-4 py-2"><Input value={r.ext} placeholder={extPlaceholder} aria-label="Value in the tool"
                onChange={(e) => set(i, { ext: e.target.value })} /></td>
              <td className="px-4 py-2 text-right"><Btn variant="danger" icon={<Trash2 size={14} />} aria-label="Remove row"
                onClick={() => onChange(rows.filter((_, j) => j !== i))}>Remove</Btn></td>
            </tr>
          ))}
        </Table>
      )}
    </Section>
  );
}

function Webhook({ cfg, onRotated }: { cfg: Cfg; onRotated: () => void }) {
  const [secret, setSecret] = useState<string | null>(null);
  const [copied, setCopied] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const tool = cfg.connection.label;
  if (!cfg.webhook.mode) {
    return <Note>{tool} has no outgoing webhooks, so its changes come back with the scheduled poll every 5 minutes. Use “Sync now” to pull them immediately.</Note>;
  }
  const url = typeof window !== "undefined" ? `${window.location.origin}/api${cfg.webhook.path}` : `/api${cfg.webhook.path}`;
  const copy = (what: string, v: string) => { navigator.clipboard?.writeText(v); setCopied(what); };
  const rotate = async () => {
    if (cfg.webhook.has_secret && !(await confirmDialog({ message: `Replace the secret? ${tool} must be updated with the new one, or its calls will be refused.`, confirmLabel: "Replace secret", danger: true }))) return;
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/itsm-integrations/sync/connections/${cfg.connection.id}/webhook-secret`);
    setBusy(false);
    if (r.ok) { setSecret(r.data.secret); onRotated(); } else setErr(r.error || "Could not create the secret.");
  };
  return (
    <div className="space-y-3 rounded-xl border border-[#EEF1F5] bg-white p-4 text-[12.5px] text-slate-600">
      <Field label="Webhook URL" hint="Changes made in the tool reach the Help Desk within seconds. The 5-minute poll still runs as a safety net.">
        <div className="flex items-center gap-2 rounded-lg border border-[#E2E5EC] bg-[#F6F7FB] px-3 py-2">
          <code className="min-w-0 flex-1 break-all text-[12.5px]">{url}</code>
          <Btn variant="ghost" icon={copied === "url" ? <Check size={14} /> : <Copy size={14} />} onClick={() => copy("url", url)}>{copied === "url" ? "Copied" : "Copy"}</Btn>
        </div>
      </Field>
      {secret ? (
        <div className="space-y-2">
          <Note>This is the webhook secret. It is not shown again, so paste it into {tool} now.</Note>
          <div className="flex items-center gap-2 rounded-lg border border-[#E2E5EC] bg-[#F6F7FB] px-3 py-2">
            <code className="min-w-0 flex-1 break-all text-[12.5px]">{secret}</code>
            <Btn variant="ghost" icon={copied === "s" ? <Check size={14} /> : <Copy size={14} />} onClick={() => copy("s", secret)}>{copied === "s" ? "Copied" : "Copy"}</Btn>
          </div>
        </div>
      ) : (
        <div className="flex items-center gap-3">
          <Btn variant={cfg.webhook.has_secret ? "ghost" : "primary"} icon={<KeyRound size={14} />} busy={busy} onClick={rotate}>
            {cfg.webhook.has_secret ? "Replace secret" : "Create webhook secret"}
          </Btn>
          <span>{cfg.webhook.has_secret ? "A secret is set. Calls without it are refused and logged." : "No secret yet: every webhook call is refused until you create one."}</span>
        </div>
      )}
      <FormError msg={err} />
      {cfg.webhook.help && <p className="m-0"><b>How {tool} calls it:</b> {cfg.webhook.help}</p>}
      {cfg.webhook.setup && <p className="m-0"><b>Setting it up in {tool}:</b> {cfg.webhook.setup}</p>}
    </div>
  );
}

function SyncLog({ id, tool }: { id: string; tool: string }) {
  const [filter, setFilter] = useState("");
  const log = useHd<any[]>(`/itsm-integrations/sync/connections/${id}/log${filter ? `?result=${filter}` : ""}`);
  const [busy, setBusy] = useState<number | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const rows = Array.isArray(log.data) ? log.data : [];
  const retry = async (lid: number) => {
    setBusy(lid); setMsg(null);
    const r = await hdCall("post", `/itsm-integrations/sync/log/${lid}/retry`);
    setBusy(null);
    setMsg(r.ok ? (r.data.ok ? "Retried: the ticket is in sync again." : `Retried, still failing: ${r.data.error || (r.data.failed || []).join(", ")}`) : (r.error || "Retry failed."));
    log.reload();
  };
  const detail = (d: any) => {
    if (!d) return "";
    if (d.field) return `${d.field}: Help Desk “${d.help_desk ?? "—"}” vs ${tool} “${d.external ?? "—"}”, ${d.winner === "external" ? tool : "Help Desk"} won`;
    if (d.help_desk !== undefined || d.external !== undefined) return [d.help_desk, d.external].filter((x) => x != null).join(" → ");
    return d.external_id || d.file || (d.comment || d.external_comment ? (d.public === false ? "internal note" : "public comment") : "");
  };
  return (
    <Section title="Sync log" description="Every step in both directions. A failed step keeps its change pending; Retry sends it again."
      action={<div className="flex items-center gap-2">
        <Select value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Filter the log" className="!w-44">
          <option value="">All steps</option><option value="error">Errors</option><option value="conflict">Conflicts</option>
          <option value="skipped">Skipped</option><option value="rejected">Rejected webhooks</option>
        </Select>
        <Btn variant="ghost" icon={<RefreshCw size={14} />} onClick={log.reload}>Refresh</Btn>
      </div>}>
      {msg && <Note>{msg}</Note>}
      {log.error ? <ErrorBanner msg={log.error} /> : log.loading ? <Loading what="the sync log" /> : rows.length === 0 ? (
        <Empty icon={ArrowLeftRight} title={filter ? "Nothing matches this filter" : "No sync activity yet"}
          hint={filter ? "Pick “All steps” to see everything." : "Turn sync on and send a ticket to the tool (ticket page → External ITSM → Send), or switch on “every new ticket”."} />
      ) : (
        <Table head={["When", "Ticket", "Direction", "Step", "Result", "Details", ""]}>
          {rows.map((r) => (
            <tr key={r.id} className="align-top hover:bg-slate-50">
              <td className="whitespace-nowrap px-4 py-2.5 text-slate-600">{timeAgo(r.at)}</td>
              <td className="px-4 py-2.5">{r.ticket_id ? <Link href={`/helpdesk/tickets/${r.ticket_id}`} className="font-medium text-[#005B96] hover:underline">#{r.ticket_id}</Link> : "—"}</td>
              <td className="whitespace-nowrap px-4 py-2.5 text-slate-600">{r.direction === "out" ? `To ${tool}` : `From ${tool}`}</td>
              <td className="px-4 py-2.5 capitalize text-slate-700">{r.action}</td>
              <td className="px-4 py-2.5"><span className={`rounded-full px-2 py-0.5 text-[11.5px] font-semibold ${RESULT_CHIP[r.result] || ""}`}>{r.result}</span></td>
              <td className="max-w-[420px] px-4 py-2.5 text-[12.5px] text-slate-600">{detail(r.detail)}{r.error && <div className="text-rose-600">{r.error}</div>}</td>
              <td className="px-4 py-2.5 text-right">{r.can_retry && <Btn variant="ghost" icon={<RotateCcw size={14} />} busy={busy === r.id} onClick={() => retry(r.id)}>Retry</Btn>}
                {r.retried_at && <span className="text-[11.5px] text-slate-400">retried</span>}</td>
            </tr>
          ))}
        </Table>
      )}
    </Section>
  );
}

export default function ItsmSyncConnectionPage() {
  const { id } = useParams<{ id: string }>();
  const res = useHd<Cfg>(`/itsm-integrations/sync/connections/${id}`);
  const [d, setD] = useState<Cfg | null>(null);
  const [busy, setBusy] = useState<"save" | "poll" | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => { if (res.data) setD(res.data); }, [res.data]);

  if (res.error) return <div className="p-4"><ErrorBanner msg={res.error} /></div>;
  if (!d) return <Loading what="sync settings" />;
  const tool = d.connection.label;
  const can = (f: string) => f === "comments" || (f === "attachments" ? d.capabilities.attachments
    : f === "resolution" || d.capabilities.writable.includes(f) || d.capabilities.readable.includes(f));
  const set = (patch: Partial<Cfg>) => { setD({ ...d, ...patch }); setMsg(null); };

  const save = async () => {
    setBusy("save"); setErr(null); setMsg(null);
    const r = await hdCall("put", `/itsm-integrations/sync/connections/${id}`, {
      enabled: d.enabled, auto_create: d.auto_create, conflict_rule: d.conflict_rule, directions: d.directions,
      status_map: d.status_map, priority_map: d.priority_map, group_map: d.group_map,
    });
    setBusy(null);
    if (r.ok) { setD(r.data); setMsg("Saved. The next change on either side syncs with these settings."); } else setErr(r.error || "Save failed.");
  };
  const poll = async () => {
    setBusy("poll"); setErr(null); setMsg(null);
    const r = await hdCall("post", `/itsm-integrations/sync/connections/${id}/poll`);
    setBusy(null);
    if (r.ok) setMsg(`Synced ${r.data.links} linked ticket${r.data.links === 1 ? "" : "s"}${r.data.failed ? `, ${r.data.failed} with problems (see the log)` : ""}.`);
    else setErr(r.error || "Sync failed.");
  };

  return (
    <div className="space-y-8">
      <Link href="/helpdesk/integrations/itsm-sync" className="inline-flex items-center gap-1 text-[12.5px] font-medium text-[#005B96] hover:underline"><ArrowLeft size={14} /> Two-way ITSM sync</Link>
      <PageHeader icon={ArrowLeftRight} title={`Two-way sync: ${d.connection.name}`} subtitle={`${tool} ⇄ Help Desk`}
        actions={<>
          <Btn variant="ghost" icon={<RefreshCw size={14} />} busy={busy === "poll"} disabled={!res.data?.enabled} onClick={poll}>Sync now</Btn>
          <Btn variant="primary" busy={busy === "save"} onClick={save}>Save changes</Btn>
        </>} />
      <HowThisWorks id="itsm-sync">
        When sync is on, a Help Desk ticket sent to {tool} stays linked to its record there. Changes to status, priority,
        assignee and team, new replies (public comments) and internal notes (work notes), resolution notes and
        attachments go out as soon as they are saved. Changes made in {tool} come back through the webhook below, or the
        poll every 5 minutes, and show on the ticket marked “From {tool}”. A change that came from one side is never sent
        back to it. If both sides change the same field before a sync, the conflict rule decides and the log records it.
        <b> Start by</b> checking the status and priority maps (the suggested rows match {tool}’s defaults), adding your
        teams, then turning sync on. Send a ticket from its page (right rail → External ITSM), or choose “every new ticket”.
      </HowThisWorks>
      {!d.connection.active && <Note>This connector is paused in Administration → Connectors, so the scheduled poll skips it.</Note>}

      <Section title="Sync settings">
        <div className="grid gap-5 rounded-xl border border-[#EEF1F5] bg-white p-4 sm:grid-cols-3">
          <div className="space-y-3">
            <Toggle checked={d.enabled} onChange={(v) => set({ enabled: v })} label="Two-way sync on" />
            <Toggle checked={d.auto_create} onChange={(v) => set({ auto_create: v })} label={`Create every new ticket in ${tool}`} />
          </div>
          <Field label="When both sides changed the same field" hint="Latest wins compares the two update times.">
            <Select value={d.conflict_rule} onChange={(e) => set({ conflict_rule: e.target.value })}>
              <option value="latest_wins">Latest change wins (default)</option>
              <option value="hd_wins">Help Desk wins</option>
              <option value="external_wins">{tool} wins</option>
            </Select>
          </Field>
          <p className="m-0 text-[12.5px] text-slate-600">
            {tool} can sync: {Array.from(new Set([...d.capabilities.writable, ...d.capabilities.readable])).join(", ")}, comments
            {d.capabilities.attachments ? ", attachments (out)" : ""}. {d.capabilities.webhook ? "Webhook supported." : "Poll only (no webhooks)."}
            {!d.capabilities.readable.includes("resolution") && " Resolution notes go out as a comment."}
          </p>
        </div>
      </Section>

      <Section title="What syncs, and which way" description="Each field can sync both ways, one way, or not at all.">
        <Table head={["Field", "Direction"]}>
          {FIELDS.map(([f, label]) => (
            <tr key={f}>
              <td className="px-4 py-2.5 font-medium">{label}</td>
              <td className="px-4 py-2">{can(f) ? (
                <Select value={d.directions[f] || "both"} className="!w-64" aria-label={`${label} direction`}
                  onChange={(e) => set({ directions: { ...d.directions, [f]: e.target.value } })}>
                  {Object.entries(DIR).filter(([k]) => f !== "attachments" || k === "out" || k === "off").map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                </Select>) : <span className="text-[12.5px] text-slate-400">{tool} has no such field</span>}</td>
            </tr>
          ))}
        </Table>
      </Section>

      <MapEditor title="Status map" rows={d.status_map} onChange={(r) => set({ status_map: r })} suggested={d.suggested.status_map}
        description={`Outbound uses the row for the ticket's status. Inbound uses the first row with ${tool}'s value, so keep the main status for each value on top.`}
        hdOptions={d.options.statuses.map((s) => s.label)} extPlaceholder={d.suggested.status_map[0]?.ext || "status"} />
      <MapEditor title="Priority map" rows={d.priority_map} onChange={(r) => set({ priority_map: r })} suggested={d.suggested.priority_map}
        description={`Your Help Desk priorities on the left, ${tool}'s priority values on the right.`}
        hdOptions={d.options.priorities} extPlaceholder={d.suggested.priority_map[0]?.ext || "priority"} />
      {can("group") ? (
        <MapEditor title="Team / assignment group map" rows={d.group_map} onChange={(r) => set({ group_map: r })}
          description={`Pair each Help Desk team with its group in ${tool}${["freshservice", "zendesk"].includes(d.connection.provider) ? " (the numeric group id)" : " (the group name)"}. Assignees match by email.`}
          hdOptions={d.options.teams} extPlaceholder={["freshservice", "zendesk"].includes(d.connection.provider) ? "17" : "Service Desk L2"} />
      ) : <Note>{tool} has no assignment groups, so teams are not synced. Assignees sync by email.</Note>}

      <FormError msg={err} />
      {msg && <Note>{msg}</Note>}
      <div className="flex justify-end"><Btn variant="primary" busy={busy === "save"} onClick={save}>Save changes</Btn></div>

      <Section title={`Changes from ${tool}`} description={d.last_poll_at ? `Last scheduled poll ${timeAgo(d.last_poll_at)}.` : "The scheduled poll runs every 5 minutes once sync is on."}>
        <Webhook cfg={d} onRotated={res.reload} />
      </Section>

      <SyncLog id={id} tool={tool} />
    </div>
  );
}
