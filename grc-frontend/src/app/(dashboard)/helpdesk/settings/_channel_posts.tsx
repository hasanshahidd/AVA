"use client";

/**
 * Settings → Notifications: post chosen Help Desk events to a Teams / Slack / Webex /
 * Mattermost / Rocket.Chat channel through a connection set up under Integrations.
 * Backend: helpdesk_native/collab_posts.py (/helpdesk/collab-posts).
 */
import { useState } from "react";
import Link from "next/link";
import { MessageSquareText, Pencil, Trash2 } from "lucide-react";
import { Empty, ErrorBanner, Loading, Table, timeAgo, useHd } from "../_ui";
import { Btn, Field, FormError, Input, Modal, NewBtn, Section, Select, Toggle, hdCall, useConfirmDelete } from "../_admin";
import { HowItWorks } from "./_guide";

const PROVIDER: Record<string, string> = {
  msteams: "Microsoft Teams", slack: "Slack", webex: "Webex", mattermost: "Mattermost", rocketchat: "Rocket.Chat", zulip: "Zulip",
};

export function ChannelPostsSection() {
  const { data, loading, error, reload } = useHd<{ posts: any[]; connections: any[]; events: any[] }>("/helpdesk/collab-posts");
  const del = useConfirmDelete();
  const [edit, setEdit] = useState<any | null | undefined>(undefined);
  const [testing, setTesting] = useState<number | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const posts = data?.posts || [];
  const conns = data?.connections || [];
  const events = data?.events || [];
  const label = (k: string) => events.find((e) => e.key === k)?.label || k;

  const test = async (p: any) => {
    setTesting(p.id); setMsg(null);
    const r = await hdCall("post", `/helpdesk/collab-posts/${p.id}/test`);
    setTesting(null);
    setMsg(r.ok && r.data?.status === "ok" ? "Test message sent. Check the channel." : `Test failed: ${r.data?.error || r.error || "unknown error"}`);
    reload();
  };

  return (
    <Section title="Channel posts" description="Post major incidents, P1 – Critical tickets and SLA breaches to a team chat channel."
      action={<NewBtn label="New channel post" onClick={() => setEdit(null)} disabled={!conns.length} />}>
      <HowItWorks>
        When one of the chosen events happens, the Help Desk posts a short card (ticket number, subject, priority,
        status, assignee and an Open link) to the channel of a connected Teams, Slack, Webex, Mattermost or Rocket.Chat
        connection. It fires on: a major incident declared, a major incident update posted, a new ticket created at
        P1 – Critical priority, and an SLA breach. Posting never delays the ticket action; if a post fails, the error shows in
        the Last result column. First add the connection under Integrations (for Teams, paste the channel's Workflows
        webhook URL), then add a channel post here and press Test.
      </HowItWorks>
      {error && <ErrorBanner msg={error} />}
      {msg && <div className="rounded-lg border border-[#E2E5EC] bg-white px-3 py-2 text-[12.5px] text-[#334155]">{msg}</div>}
      {loading ? <Loading what="channel posts" /> : !conns.length ? (
        <Empty icon={MessageSquareText} title="Connect Teams or Slack first"
          hint="Add a Microsoft Teams, Slack, Webex, Mattermost, Rocket.Chat or Zulip connection under Integrations, then come back here." />
      ) : posts.length === 0 ? (
        <Empty icon={MessageSquareText} title="Add your first channel post" hint="Pick a connection and the events that should post to it." />
      ) : (
        <Table head={["Connection", "Channel", "Events", "On", "Last result", ""]}>
          {posts.map((p) => (
            <tr key={p.id} className="align-top hover:bg-[#F9FAFC]">
              <td className="px-4 py-2.5 font-medium text-[#0F172A]">{p.connection_name || `#${p.connection_id}`}
                <div className="text-[11.5px] font-normal text-[#64748B]">{PROVIDER[p.provider] || p.provider}</div></td>
              <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{p.channel_id || "Connection default"}</td>
              <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{p.events.map(label).join(", ")}</td>
              <td className="px-4 py-2.5 text-[12.5px]">{p.enabled ? "Yes" : "No"}</td>
              <td className="px-4 py-2.5 text-[12px]">
                {!p.last_status ? <span className="text-[#94A3B8]">Not sent yet</span> : (
                  <span className={p.last_status === "ok" ? "text-emerald-700" : "text-rose-600"} title={p.last_error || ""}>
                    {p.last_status === "ok" ? "Delivered" : "Failed"} {timeAgo(p.last_sent_at)}
                    {p.last_error && <div className="max-w-xs truncate text-[#64748B]">{p.last_error}</div>}
                  </span>
                )}
              </td>
              <td className="px-4 py-2.5">
                <div className="flex justify-end gap-1">
                  <Btn busy={testing === p.id} onClick={() => test(p)}>Test</Btn>
                  <button aria-label="Edit" onClick={() => setEdit(p)} className="grid h-8 w-8 place-items-center rounded-lg text-[#64748B] hover:bg-[#F6F7FB]"><Pencil size={14} /></button>
                  <button aria-label="Delete" disabled={del.pending === String(p.id)}
                    onClick={() => del.run(String(p.id), `channel post to ${p.connection_name}`, () => hdCall("delete", `/helpdesk/collab-posts/${p.id}`), reload)}
                    className="grid h-8 w-8 place-items-center rounded-lg text-rose-500 hover:bg-rose-50 disabled:opacity-40"><Trash2 size={14} /></button>
                </div>
              </td>
            </tr>
          ))}
        </Table>
      )}
      <p className="m-0 text-[12px] text-[#64748B]">
        Need a connection? <Link href="/integrations" className="font-semibold text-[#005B96] hover:underline">Open Integrations</Link>.
        Per-agent bell and email choices live in Help Desk → My notifications.
      </p>
      {edit !== undefined && (
        <PostForm row={edit} conns={conns} events={events} onClose={() => setEdit(undefined)} onSaved={() => { setEdit(undefined); reload(); }} />
      )}
    </Section>
  );
}

function PostForm({ row, conns, events, onClose, onSaved }: { row: any | null; conns: any[]; events: any[]; onClose: () => void; onSaved: () => void }) {
  const [connId, setConnId] = useState<string>(row ? String(row.connection_id) : String(conns[0]?.id ?? ""));
  const [channel, setChannel] = useState(row?.channel_id || "");
  const [picked, setPicked] = useState<string[]>(row?.events || events.map((e) => e.key));
  const [enabled, setEnabled] = useState(row?.enabled ?? true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const provider = conns.find((c) => String(c.id) === connId)?.provider;

  const save = async () => {
    if (!picked.length) { setErr("Pick at least one event."); return; }
    setBusy(true); setErr(null);
    const body = { connection_id: Number(connId), channel_id: channel.trim() || null, events: picked, enabled };
    const r = row ? await hdCall("put", `/helpdesk/collab-posts/${row.id}`, body) : await hdCall("post", "/helpdesk/collab-posts", body);
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Save failed.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title={row ? "Edit channel post" : "New channel post"}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" onClick={save} busy={busy}>Save</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <Field label="Connection" required>
          <Select value={connId} onChange={(e) => setConnId(e.target.value)}>
            {conns.map((c) => <option key={c.id} value={c.id}>{c.name} ({PROVIDER[c.provider] || c.provider}){c.active ? "" : " (inactive)"}</option>)}
          </Select>
        </Field>
        <Field label="Channel" hint={provider === "msteams"
          ? "Leave blank to post to the connection's webhook. Only fill in a Graph channel id if the connection has no webhook."
          : "Leave blank to use the connection's default channel, or enter a channel / room id."}>
          <Input value={channel} maxLength={200} onChange={(e) => setChannel(e.target.value)} placeholder={provider === "slack" ? "C0123456789" : ""} />
        </Field>
        <div>
          <div className="mb-1.5 text-[11.5px] font-semibold text-[#475569]">Post when</div>
          <div className="flex flex-col gap-1.5">
            {events.map((e) => (
              <label key={e.key} className="inline-flex items-center gap-2 text-[12.5px] text-[#334155]">
                <input type="checkbox" checked={picked.includes(e.key)}
                  onChange={(ev) => setPicked(ev.target.checked ? [...picked, e.key] : picked.filter((k) => k !== e.key))} />
                {e.label}
              </label>
            ))}
          </div>
        </div>
        <Toggle checked={enabled} onChange={setEnabled} label="Posting is on" />
      </div>
    </Modal>
  );
}
