"use client";

/**
 * Bulk actions for the ticket list. Each change goes through the SAME per-ticket
 * endpoints the detail page uses (status / update / assign), so RBAC, transition
 * rules, audit, SLA recompute and notifications all apply per ticket. Results are
 * reported per ticket: a refused transition on one never blocks the others.
 * Reply sends one text reply to every selected ticket (POST /tickets/bulk-reply).
 */
import { useState } from "react";
import { CheckCircle2, MessageSquare, X } from "lucide-react";
import { Btn, Field, FormError, Modal, Select, hdCall } from "../_admin";
import { useHd } from "../_ui";
import { RichEditor } from "@/components/editor/RichEditor";

type Kind = "status" | "priority" | "team" | "agent";

const CALL: Record<Kind, (v: string) => { path: (n: string) => string; body: any }> = {
  status: (v) => ({ path: (n) => `/helpdesk/tickets/${n}/status`, body: { status: v } }),
  priority: (v) => ({ path: (n) => `/helpdesk/tickets/${n}/update`, body: { priority: v } }),
  team: (v) => ({ path: (n) => `/helpdesk/tickets/${n}/assign`, body: { team: v } }),
  agent: (v) => ({ path: (n) => `/helpdesk/tickets/${n}/assign`, body: { agent: v } }),
};

const BATCH = 5; // concurrent requests, so "select all" can't flood the API / DB pool

async function applyAll(names: string[], kind: Kind, value: string) {
  const { path, body } = CALL[kind](value);
  const failed: { name: string; err: string }[] = [];
  for (let i = 0; i < names.length; i += BATCH) {
    await Promise.all(names.slice(i, i + BATCH).map(async (n) => {
      const r = await hdCall("post", path(encodeURIComponent(n)), body);
      // a refused status change is a 409 whose detail says why in plain words (hdCall's error);
      // {ok:false} is still read for any endpoint that answers 200
      const err = !r.ok ? r.error : r.data?.ok === false ? r.data?.error || "it couldn't be changed" : null;
      if (err) failed.push({ name: n, err });
    }));
  }
  return failed;
}

const SEL =
  "h-8 rounded-[9px] border border-white/30 bg-white/10 px-2 text-[12.5px] text-white outline-none [&>option]:text-[#0F172A]";

export function BulkBar({ selected, statuses, resolving = [], priorities, teams, agents, onDone, onClear }: {
  selected: string[];
  statuses: string[];
  resolving?: string[];  // r9: statuses that resolve: they go through the bulk Resolve dialog (code + notes)
  priorities: string[];
  teams: string[];
  agents: { email: string; label: string }[];
  onDone: (msg: string) => void;
  onClear: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [replying, setReplying] = useState(false);
  const [resolveTo, setResolveTo] = useState<string | null>(null);
  if (!selected.length) return null;

  const run = async (kind: Kind, value: string) => {
    if (!value) return;
    if (kind === "status" && resolving.includes(value)) return setResolveTo(value);
    setBusy(true);
    const failed = await applyAll(selected, kind, value);
    setBusy(false);
    const okCount = selected.length - failed.length;
    onDone(
      failed.length
        ? `Updated ${okCount} of ${selected.length}. Not changed: ${failed.map((f) => `#${f.name} (${f.err})`).join("; ")}`
        : `Updated ${okCount} ticket${okCount === 1 ? "" : "s"}.`,
    );
  };

  const pick = (kind: Kind, label: string, opts: { v: string; l: string }[]) => (
    <select aria-label={label} disabled={busy} value="" className={SEL}
      onChange={(e) => run(kind, e.target.value)}>
      <option value="">{label}…</option>
      {opts.map((o) => <option key={o.v} value={o.v}>{o.l}</option>)}
    </select>
  );
  const plain = (xs: string[]) => xs.map((x) => ({ v: x, l: x }));

  return (<>
    <div role="region" aria-label="Bulk actions"
      className="sticky top-0 z-10 flex flex-wrap items-center gap-2 rounded-xl !bg-[#005B96] px-4 py-2.5 text-white shadow-sm">
      <span className="text-[13px] font-semibold">{selected.length} selected</span>
      {pick("status", "Set status", plain(statuses))}
      {pick("priority", "Set priority", plain(priorities))}
      {pick("team", "Assign team", plain(teams))}
      {pick("agent", "Assign agent", agents.map((a) => ({ v: a.email, l: a.label })))}
      <button onClick={() => setReplying(true)} disabled={busy}
        className="inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-white/30 bg-white/10 px-2.5 text-[12.5px] text-white hover:bg-white/20 disabled:opacity-50">
        <MessageSquare size={14} /> Reply…
      </button>
      {busy && <span className="text-[12px] opacity-80">Applying…</span>}
      <button onClick={onClear} className="ml-auto inline-flex items-center gap-1 text-[12.5px] opacity-90 hover:opacity-100">
        <X size={14} /> Clear selection
      </button>
    </div>
    {replying && <BulkReply names={selected} onClose={() => setReplying(false)}
      onDone={(msg) => { setReplying(false); onDone(msg); }} />}
    {resolveTo && <BulkResolve names={selected} onClose={() => setResolveTo(null)}
      onDone={(msg) => { setResolveTo(null); onDone(msg); }} />}
  </>);
}


/** One plain-text reply to every selected ticket; the requester of each gets it like a normal reply. */
function BulkReply({ names, onClose, onDone }: { names: string[]; onClose: () => void; onDone: (msg: string) => void }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const send = async () => {
    if (!text.trim()) return setErr("Write the reply first.");
    setBusy(true); setErr(null);
    const r = await hdCall("post", "/helpdesk/tickets/bulk-reply", { ticket_ids: names, message: text });
    setBusy(false);
    if (!r.ok || r.data?.ok === false) return setErr(r.data?.error || r.error || "The reply couldn't be sent.");
    const failed: { name: string; error: string }[] = r.data?.failed || [];
    onDone(failed.length
      ? `Replied on ${r.data?.replied ?? 0} of ${names.length}. Not sent: ${failed.map((f) => `#${f.name} (${f.error})`).join("; ")}`
      : `Reply sent on ${r.data?.replied ?? names.length} ticket${names.length === 1 ? "" : "s"}.`);
  };

  return (
    <Modal open wide onClose={() => !busy && onClose()} title={`Reply to ${names.length} ticket${names.length === 1 ? "" : "s"}`}
      subtitle={`#${names.slice(0, 8).join(", #")}${names.length > 8 ? ` and ${names.length - 8} more` : ""}`}
      footer={<>
        <Btn onClick={onClose} disabled={busy}>Cancel</Btn>
        <Btn variant="primary" busy={busy} icon={<MessageSquare size={14} />} onClick={send}>Send to all</Btn>
      </>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3">
        <p className="m-0 rounded-lg bg-slate-50 px-3 py-2 text-[12px] text-slate-600">
          The same reply is posted on every selected ticket and emailed to each requester, exactly like replying on the ticket
          (first-response SLA and watchers included). Text only: to send files, attach them on each ticket.
        </p>
        <Field label="Reply" required>
          <RichEditor value={text} onChange={setText} autoFocus maxChars={20000} minHeight={150}
            placeholder="e.g. We've identified the outage and expect service back within the hour." />
        </Field>
      </div>
    </Modal>
  );
}


/** r9: resolving needs a resolution code + notes, so a bulk resolve collects them once and resolves
 *  each ticket through POST /tickets/{n}/resolve, the same rule as the ticket's own Resolve. */
function BulkResolve({ names, onClose, onDone }: { names: string[]; onClose: () => void; onDone: (msg: string) => void }) {
  const { data } = useHd<{ codes: string[] }>("/helpdesk/resolution-codes");
  const [code, setCode] = useState("");
  const [notes, setNotes] = useState("");
  const [notify, setNotify] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const submit = async () => {
    if (!code) return setErr("Pick a resolution code.");
    if (!notes.replace(/<[^>]*>/g, "").trim()) return setErr("Describe how these were resolved.");
    setBusy(true); setErr(null);
    const failed: { name: string; err: string }[] = [];
    for (let i = 0; i < names.length; i += BATCH) {
      await Promise.all(names.slice(i, i + BATCH).map(async (n) => {
        const r = await hdCall("post", `/helpdesk/tickets/${encodeURIComponent(n)}/resolve`,
          { resolution_code: code, notes: notes.trim(), notify_requester: notify });
        const e = !r.ok ? r.error : r.data?.ok === false ? r.data?.error || "it couldn't be resolved" : null;
        if (e) failed.push({ name: n, err: e });
      }));
    }
    setBusy(false);
    const okCount = names.length - failed.length;
    onDone(failed.length
      ? `Resolved ${okCount} of ${names.length}. Not resolved: ${failed.map((f) => `#${f.name} (${f.err})`).join("; ")}`
      : `Resolved ${okCount} ticket${okCount === 1 ? "" : "s"}: ${code}.`);
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title={`Resolve ${names.length} ticket${names.length === 1 ? "" : "s"}`}
      subtitle={`#${names.slice(0, 8).join(", #")}${names.length > 8 ? ` and ${names.length - 8} more` : ""}`}
      footer={<>
        <Btn onClick={onClose} disabled={busy}>Cancel</Btn>
        <Btn variant="primary" busy={busy} icon={<CheckCircle2 size={14} />} onClick={submit}>Resolve all</Btn>
      </>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <p className="m-0 rounded-lg bg-slate-50 px-3 py-2 text-[12px] text-slate-600">
          Resolving records a resolution code and notes on every selected ticket, exactly like Resolve on a ticket.
          A ticket its workflow can&apos;t resolve yet is left as it is and listed afterwards.
        </p>
        <Field label="Resolution code" required>
          <Select value={code} onChange={(e) => setCode(e.target.value)} autoFocus>
            <option value="">— Select —</option>
            {(data?.codes || []).map((c) => <option key={c} value={c}>{c}</option>)}
          </Select>
        </Field>
        <Field label="Resolution notes" required hint="What was wrong and what fixed it. Kept on each ticket.">
          <RichEditor value={notes} onChange={setNotes} maxChars={10000} minHeight={120} placeholder="What was wrong and what fixed it…" />
        </Field>
        <label className="flex items-center gap-2 text-[12.5px] text-[#334155]">
          <input type="checkbox" checked={notify} onChange={(e) => setNotify(e.target.checked)} className="h-4 w-4 accent-[#005B96]" />
          Email these notes to each requester
        </label>
      </div>
    </Modal>
  );
}
