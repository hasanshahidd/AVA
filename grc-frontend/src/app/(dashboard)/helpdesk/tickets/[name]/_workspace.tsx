"use client";

/**
 * Ticket-detail workspace extras (wave C), kept out of page.tsx:
 *   - MoreMenu     header "More ▾": Watch / Unwatch, Merge into…, Split a message…,
 *                  plus "Merged into #N" / "Split from #N" link chips.
 *   - WatchersCard right-rail list of followers (add by email, remove).
 *   - TimeCard     right-rail worklog: total, entries, log time, delete own; which
 *                  contract hours bank billable time draws from (night-f).
 * Endpoints: /helpdesk/tickets/{id}/watch|watchers|worklogs|merge|split.
 */
import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ChevronDown, Clock, Eye, EyeOff, GitMerge, Scissors, Trash2, Users, X } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { timeAgo, useHd } from "../../_ui";
import { Btn, Field, FormError, Input, Modal, Textarea, Toggle, hdCall } from "../../_admin";
import { AiSuggest } from "../../_ai_assist";

const WATCH_EVENT = "hd:watchers-changed"; // menu toggle → rail card refresh
const plain = (h?: string | null) => (h || "").replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();
const fmtMinutes = (m: number) => (m >= 60 ? `${Math.floor(m / 60)}h${m % 60 ? ` ${m % 60}m` : ""}` : `${m}m`);
const CARD = "rounded-lg border border-slate-200 bg-white p-3";
const HEAD = "mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-slate-400";

function useWatchers(name: string) {
  const w = useHd<{ watchers: any[]; watching: boolean }>(`/helpdesk/tickets/${encodeURIComponent(name)}/watchers`);
  const { reload } = w;
  useEffect(() => {
    const on = () => reload();
    window.addEventListener(WATCH_EVENT, on);
    return () => window.removeEventListener(WATCH_EVENT, on);
  }, [reload]);
  return w;
}
const watchersChanged = () => window.dispatchEvent(new Event(WATCH_EVENT));

// ── header menu ──────────────────────────────────────────────────────────────
/** One header More-menu action (owner #30): Escalate, Convert, Raise change, Declare major, Incident report. */
export type MoreItem = { key: string; label: string; title: string; icon: React.ReactNode; onClick: () => void; danger?: boolean };

export function MoreMenu({ name, data, items = [] }: { name: string; data: any; items?: MoreItem[] }) {
  const router = useRouter();
  const { hasPermission } = usePermissions();
  const canEdit = hasPermission("helpdesk:tickets:edit");
  const { data: w } = useWatchers(name);
  const [open, setOpen] = useState(false);
  const [dialog, setDialog] = useState<"merge" | "split" | null>(null);
  useEffect(() => { // qa5: Escape closes it, like the AI menu
    if (!open) return;
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("keydown", esc);
    return () => document.removeEventListener("keydown", esc);
  }, [open]);
  const [err, setErr] = useState<string | null>(null);
  const links = data?.merge_links || {};
  const id = encodeURIComponent(name);

  const toggleWatch = async () => {
    setOpen(false);
    const r = await hdCall("post", `/helpdesk/tickets/${id}/watch`);
    if (r.ok) watchersChanged(); else setErr(r.error || "Couldn't change watching.");
  };
  const item = "flex w-full items-center gap-2 px-3 py-2 text-left text-[13px] text-slate-700 hover:bg-slate-50 disabled:opacity-40";
  const chip = (label: string, to: number) => (
    <Link key={label + to} href={`/helpdesk/tickets/${to}`} className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-600 hover:text-[var(--color-base)]">
      {label} #{to}
    </Link>
  );

  return (
    <>
      {links.merged_into && chip("Merged into", links.merged_into)}
      {links.split_from && chip("Split from", links.split_from)}
      <div className="relative">
        <button onClick={() => setOpen((o) => !o)} aria-haspopup="menu" aria-expanded={open} title="More actions: escalate, convert, watch, merge, split"
          className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-[13px] text-slate-600 hover:bg-slate-50">
          More <ChevronDown size={14} />
        </button>
        {open && (
          <div role="menu" className="absolute right-0 z-30 mt-1 w-64 overflow-hidden rounded-lg border border-slate-200 bg-white py-1 shadow-lg">
            {items.map((it) => (
              <button key={it.key} role="menuitem" title={it.title} className={`${item} ${it.danger ? "!text-red-700" : ""}`}
                onClick={() => { setOpen(false); it.onClick(); }}>
                {it.icon} {it.label}
              </button>
            ))}
            {items.length > 0 && <div className="my-1 border-t border-slate-100" />}
            <button role="menuitem" className={item} onClick={toggleWatch} title="Get notified of every reply and change on this ticket">
              {w?.watching ? <><EyeOff size={14} /> Stop watching</> : <><Eye size={14} /> Watch this ticket</>}
            </button>
            <button role="menuitem" className={item} disabled={!canEdit || !!links.merged_into} title="Close this ticket as a duplicate of another and move its thread there" onClick={() => { setOpen(false); setDialog("merge"); }}>
              <GitMerge size={14} /> Merge into another ticket…
            </button>
            <button role="menuitem" className={item} disabled={!canEdit} title="Make a new ticket from one message of this thread" onClick={() => { setOpen(false); setDialog("split"); }}>
              <Scissors size={14} /> Split a message out…
            </button>
          </div>
        )}
        {err && <div className="absolute right-0 top-9 z-30 w-60 rounded-md bg-rose-50 px-2 py-1 text-xs text-rose-700" onClick={() => setErr(null)}>{err}</div>}
      </div>
      {dialog === "merge" && <MergeDialog name={name} onClose={() => setDialog(null)} onDone={(to) => router.push(`/helpdesk/tickets/${to}`)} />}
      {dialog === "split" && <SplitDialog name={name} conversation={data?.conversation || []} onClose={() => setDialog(null)} onDone={(to) => router.push(`/helpdesk/tickets/${to}`)} />}
    </>
  );
}

function MergeDialog({ name, onClose, onDone }: { name: string; onClose: () => void; onDone: (to: string) => void }) {
  const [target, setTarget] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const t = target.trim().replace(/^#/, "");
  const submit = async () => {
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/tickets/${encodeURIComponent(name)}/merge`, { target: t });
    setBusy(false);
    if (r.ok) onDone(r.data?.name || t); else setErr(r.error || "Merge failed.");
  };
  return (
    <Modal open onClose={onClose} title={`Merge #${name} into another ticket`}
      subtitle="This ticket is the duplicate: its replies, notes and attachments are copied to the target, then it is closed."
      footer={<><Btn onClick={onClose}>Cancel</Btn><Btn variant="primary" className="!bg-[#005B96] !text-white" busy={busy} disabled={!/^\d+$/.test(t) || t === name} onClick={submit}>Merge</Btn></>}>
      <FormError msg={err} />
      <Field label="Target ticket #" required hint="The ticket that stays open.">
        <Input value={target} onChange={(e) => setTarget(e.target.value)} placeholder="e.g. 1042" autoFocus />
      </Field>
    </Modal>
  );
}

function SplitDialog({ name, conversation, onClose, onDone }: { name: string; conversation: any[]; onClose: () => void; onDone: (to: string) => void }) {
  const msgs = useMemo(() => conversation.filter((m) => m.id && /sent|received|comment/.test(m.type || "")), [conversation]);
  const [pick, setPick] = useState<string>("");
  const [subject, setSubject] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const chosen = msgs.find((m) => `${m.type}:${m.id}` === pick);
  const submit = async () => {
    if (!chosen) return;
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/tickets/${encodeURIComponent(name)}/split`,
      { kind: chosen.type === "comment" ? "comment" : "reply", id: chosen.id, subject: subject.trim() });
    setBusy(false);
    if (r.ok) onDone(r.data?.name); else setErr(r.error || "Split failed.");
  };
  return (
    <Modal open wide onClose={onClose} title={`Split a message out of #${name}`}
      subtitle="The chosen reply or note becomes the description of a new ticket, linked back to this one."
      footer={<><Btn onClick={onClose}>Cancel</Btn><Btn variant="primary" className="!bg-[#005B96] !text-white" busy={busy} disabled={!chosen || !subject.trim()} onClick={submit}>Create ticket</Btn></>}>
      <FormError msg={err} />
      {msgs.length === 0 ? <p className="text-sm text-slate-500">This ticket has no replies or notes to split out.</p> : (
        <div className="mb-3 max-h-64 space-y-1.5 overflow-y-auto">
          {msgs.map((m) => {
            const k = `${m.type}:${m.id}`;
            return (
              <label key={k} className={`flex cursor-pointer gap-2 rounded-md border px-2.5 py-2 text-[12.5px] ${pick === k ? "border-[#005B96] bg-[#005B96]/5" : "border-slate-200"}`}>
                <input type="radio" name="split-msg" checked={pick === k} className="mt-0.5 accent-[#005B96]"
                  onChange={() => { setPick(k); if (!subject) setSubject(plain(m.content).slice(0, 80)); }} />
                <span className="min-w-0">
                  <span className="font-semibold text-slate-700">{m.sender || "Unknown"}</span>
                  <span className="ml-1.5 text-slate-400">{m.type === "comment" ? "internal note" : m.type === "sent" ? "reply" : "customer"} · {timeAgo(m.date)}</span>
                  <span className="block truncate text-slate-500">{plain(m.content) || "(empty)"}</span>
                </span>
              </label>
            );
          })}
        </div>
      )}
      <Field label="New ticket subject" required>
        <Input value={subject} maxLength={255} onChange={(e) => setSubject(e.target.value)} />
      </Field>
    </Modal>
  );
}

// ── right rail: watchers ─────────────────────────────────────────────────────
export function WatchersCard({ name }: { name: string }) {
  const { hasPermission } = usePermissions();
  const canEdit = hasPermission("helpdesk:tickets:edit");
  const { data } = useWatchers(name);
  const [email, setEmail] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const base = `/helpdesk/tickets/${encodeURIComponent(name)}`;
  const list: any[] = data?.watchers || [];

  const call = async (fn: () => ReturnType<typeof hdCall>) => {
    setErr(null);
    const r = await fn();
    if (r.ok) { setEmail(""); watchersChanged(); } else setErr(r.error || "Couldn't update watchers.");
  };
  return (
    <div className={CARD}>
      <div className={HEAD}>
        <Users size={13} /> Watchers <span className="font-normal normal-case">({list.length})</span>
        <button onClick={() => call(() => hdCall("post", `${base}/watch`))} className="ml-auto font-semibold normal-case text-[var(--color-base)] hover:underline">
          {data?.watching ? "Unwatch" : "Watch"}
        </button>
      </div>
      {list.length === 0 && <p className="text-xs text-slate-400">Nobody is following this ticket.</p>}
      <ul className="space-y-1">
        {list.map((w) => (
          <li key={w.id} className="flex items-center gap-1.5 text-[12.5px] text-slate-600">
            <span className="min-w-0 flex-1 truncate" title={w.email}>{w.email}</span>
            {canEdit && (
              <button onClick={() => call(() => hdCall("delete", `${base}/watchers/${w.id}`))} aria-label={`Remove ${w.email}`} className="text-slate-300 hover:text-rose-500"><X size={13} /></button>
            )}
          </li>
        ))}
      </ul>
      {canEdit && (
        <form className="mt-2 flex gap-1.5" onSubmit={(e) => { e.preventDefault(); call(() => hdCall("post", `${base}/watchers`, { email: email.trim() })); }}>
          <Input type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="Add by email" aria-label="Add watcher by email" className="!py-1 !text-[12px]" />
          <Btn type="submit" disabled={!email.trim()}>Add</Btn>
        </form>
      )}
      {err && <p className="mt-1.5 text-xs text-rose-600">{err}</p>}
    </div>
  );
}

// ── right rail: time tracking ────────────────────────────────────────────────
export function TimeCard({ name }: { name: string }) {
  const { hasPermission } = usePermissions();
  const canEdit = hasPermission("helpdesk:tickets:edit");
  const base = `/helpdesk/tickets/${encodeURIComponent(name)}/worklogs`;
  const { data, reload } = useHd<{ worklogs: any[]; total_minutes: number; billable_minutes: number; draws_from: any; contract_refs: Record<string, string> }>(base);
  const bank = data?.draws_from;
  const { data: me } = useHd<any>("/auth/me");
  const myEmail = (me?.user?.email || "").toLowerCase();
  const [adding, setAdding] = useState(false);
  const [confirmId, setConfirmId] = useState<number | null>(null);
  const [form, setForm] = useState({ minutes: "", note: "", work_date: "", billable: false });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const rows: any[] = data?.worklogs || [];

  const save = async () => {
    setBusy(true); setErr(null);
    const r = await hdCall("post", base, { minutes: Number(form.minutes), note: form.note || null, work_date: form.work_date || null, billable: form.billable });
    setBusy(false);
    if (r.ok) { setAdding(false); setForm({ minutes: "", note: "", work_date: "", billable: false }); reload(); } else setErr(r.error || "Couldn't log time.");
  };
  const remove = async (id: number) => {
    setConfirmId(null);
    const r = await hdCall("delete", `${base}/${id}`);
    if (r.ok) reload(); else setErr(r.error || "Couldn't delete.");
  };
  const mins = Number(form.minutes);
  return (
    <div className={CARD}>
      <div className={HEAD}>
        <Clock size={13} /> Time <span className="font-normal normal-case text-slate-600">{fmtMinutes(data?.total_minutes || 0)}</span>
        {!!data?.billable_minutes && <span className="font-normal normal-case">({fmtMinutes(data.billable_minutes)} billable)</span>}
        {canEdit && <button onClick={() => setAdding(true)} className="ml-auto font-semibold normal-case text-[var(--color-base)] hover:underline">Log time</button>}
      </div>
      {bank && (
        <p className="mb-1.5 text-[11.5px] text-slate-500">
          Billable time draws from <Link href="/helpdesk/contracts" className="font-semibold text-[var(--color-base)] hover:underline">{bank.reference}</Link>:{" "}
          <span className={bank.remaining_minutes < 0 ? "font-semibold text-rose-600" : ""}>
            {bank.remaining_minutes < 0 ? `over by ${fmtMinutes(-bank.remaining_minutes)}` : `${fmtMinutes(bank.remaining_minutes)} left`}
          </span>{bank.period === "one_off" ? "" : ` this ${bank.period === "yearly" ? "year" : "month"}`}.
        </p>
      )}
      {rows.length === 0 && <p className="text-xs text-slate-400">No time logged yet.</p>}
      <ul className="space-y-1.5">
        {rows.map((w) => (
          <li key={w.id} className="text-[12px] text-slate-600">
            <div className="flex items-center gap-1.5">
              <span className="font-semibold text-slate-700">{fmtMinutes(w.minutes)}</span>
              {w.billable && <span className="rounded bg-emerald-50 px-1 text-[10px] font-semibold text-emerald-700">BILLABLE</span>}
              {w.contract_id && data?.contract_refs?.[w.contract_id] && <span className="rounded bg-blue-50 px-1 text-[10px] font-semibold text-blue-700" title="Drawn from this contract's hours bank">{data.contract_refs[w.contract_id]}</span>}
              <span className="min-w-0 flex-1 truncate text-slate-400" title={w.agent}>{w.agent} · {w.work_date}</span>
              {canEdit && (w.agent || "").toLowerCase() === myEmail && (confirmId === w.id ? (
                <span className="flex gap-1 text-[11px]">
                  <button onClick={() => remove(w.id)} className="font-semibold text-rose-600">Delete</button>
                  <button onClick={() => setConfirmId(null)} className="text-slate-400">Keep</button>
                </span>
              ) : (
                <button onClick={() => setConfirmId(w.id)} aria-label="Delete time entry" className="text-slate-300 hover:text-rose-500"><Trash2 size={12} /></button>
              ))}
            </div>
            {w.note && <p className="break-words text-slate-500">{w.note}</p>}
          </li>
        ))}
      </ul>
      {err && <p className="mt-1.5 text-xs text-rose-600">{err}</p>}
      <Modal open={adding} onClose={() => setAdding(false)} title={`Log time on #${name}`}
        footer={<><Btn onClick={() => setAdding(false)}>Cancel</Btn><Btn variant="primary" className="!bg-[#005B96] !text-white" busy={busy} disabled={!(mins >= 1 && mins <= 1440)} onClick={save}>Save</Btn></>}>
        <FormError msg={err} />
        <div className="grid gap-3">
          <div className="grid grid-cols-2 gap-3">
            <Field label="Minutes" required hint="1 to 1440"><Input type="number" min={1} max={1440} value={form.minutes} onChange={(e) => setForm({ ...form, minutes: e.target.value })} autoFocus /></Field>
            <Field label="Date" hint="Defaults to today"><Input type="date" value={form.work_date} onChange={(e) => setForm({ ...form, work_date: e.target.value })} /></Field>
          </div>
          <Field label="Note"><Textarea maxLength={2000} value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} /></Field>
          <AiSuggest form="worklog" ticket={name} text={{ note: form.note }} fields={{ note: [form.note, (v: string) => setForm((f) => ({ ...f, note: v }))] }} />
          <Toggle checked={form.billable} onChange={(v) => setForm({ ...form, billable: v })} label="Billable" />
          {form.billable && <p className="m-0 text-[12px] text-slate-500">{bank ? `Billable time is taken from contract ${bank.reference}'s pre-paid hours.` : "No contract with pre-paid hours covers this ticket, so this time is not taken from any hours bank."}</p>}
        </div>
      </Modal>
    </div>
  );
}

// ── right rail footer (owner #32) ────────────────────────────────────────────
/** "Source: Portal · Created 24 Nov 2026, 23:39 · Watchers 0 · Time 0m" with Watch / Log time as small actions;
 *  the watcher list and the worklog open in place. */
export function RailFooter({ t, name, created }: { t: any; name: string; created: string }) {
  const { data: w } = useWatchers(name);
  const { data: time } = useHd<{ total_minutes: number }>(`/helpdesk/tickets/${encodeURIComponent(name)}/worklogs`);
  const [open, setOpen] = useState<"watchers" | "time" | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const watch = async () => {
    setErr(null);
    const r = await hdCall("post", `/helpdesk/tickets/${encodeURIComponent(name)}/watch`);
    if (r.ok) watchersChanged(); else setErr(r.error || "Couldn't change watching.");
  };
  const link = "font-semibold text-[var(--color-base)] hover:underline";
  const toggle = (k: "watchers" | "time") => setOpen((o) => (o === k ? null : k));
  return (
    <div className="space-y-2 px-0.5 text-[11.5px] text-[#64748B]">
      <p className="m-0 leading-relaxed">
        {t.source ? <>Source: <span className="text-[#334155]">{t.source}</span> · </> : null}Created {created} ·{" "}
        <button onClick={() => toggle("watchers")} className={link} title="Who follows this ticket">Watchers {(w?.watchers || []).length}</button> ·{" "}
        <button onClick={() => toggle("time")} className={link} title="Time logged on this ticket">Time {fmtMinutes(time?.total_minutes || 0)}</button>
      </p>
      <p className="m-0 flex gap-3">
        <button onClick={watch} className={link} title="Get notified of every reply and change">{w?.watching ? "Unwatch" : "Watch"}</button>
        <button onClick={() => setOpen("time")} className={link} title="Record time you spent on this ticket">Log time</button>
      </p>
      {err && <p className="m-0 text-rose-600">{err}</p>}
      {open === "watchers" && <WatchersCard name={name} />}
      {open === "time" && <TimeCard name={name} />}
    </div>
  );
}
