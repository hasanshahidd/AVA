'use client';

/** Network alarms: what is wrong right now, worst first, with the operator's lifecycle
 * (acknowledge, assign, comment, Help Desk ticket, resolve). Symptoms of an upstream outage are grouped
 * under their root cause so one broken switch reads as one problem, not fifty. */
import { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { BellOff, Check, CheckCheck, ChevronRight, MessageSquare, Search, Ticket, UserPlus, Wrench, X } from 'lucide-react';
import { netmonApi, type AlarmSeverity, type NetAlarm } from '@/lib/netmonApi';
import { CARD_SHADOW, Empty, Loading } from '../../dashboard/_components/kit';

export const SEV: Record<AlarmSeverity, { label: string; c: string; bg: string; ink: string }> = {
  critical: { label: 'Critical', c: '#DC2626', bg: '#FEF2F2', ink: '#991B1B' },
  major: { label: 'Major', c: '#EA580C', bg: '#FFF4EC', ink: '#9A3412' },
  minor: { label: 'Minor', c: '#D97706', bg: '#FEF7E6', ink: '#92400E' },
  warning: { label: 'Warning', c: '#CA8A04', bg: '#FEFCE8', ink: '#854D0E' },
  info: { label: 'Info', c: '#64748B', bg: '#F1F5F9', ink: '#334155' },
};
const KIND_LABEL: Record<string, string> = {
  unreachable: 'Device not answering', link_down: 'Link down', utilization: 'Link busy', errors: 'Interface errors',
  restart: 'Device restarted', trap: 'SNMP trap', syslog: 'Syslog',
  config_change: 'Config changed without an approved change ticket', cpu: 'High CPU', memory: 'High memory', ap_down: 'Access point down',
  ups: 'UPS on battery', supplies: 'Printer toner or paper',
};
const SOURCE_LABEL = { poll: 'Polling', trap: 'SNMP trap', syslog: 'Syslog' } as const;
const errText = (e: unknown) => (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail ?? 'Request failed';
export const ago = (iso?: string | null) => {
  if (!iso) return '—';
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  return s < 60 ? 'just now' : s < 3600 ? `${Math.floor(s / 60)} min ago` : s < 86400 ? `${Math.floor(s / 3600)} h ago` : `${Math.floor(s / 86400)} d ago`;
};

export function SevPill({ s }: { s: AlarmSeverity }) {
  const t = SEV[s];
  return <span className="inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-semibold" style={{ background: t.bg, color: t.ink }}>
    <i className="h-1.5 w-1.5 rounded-full" style={{ background: t.c }} />{t.label}</span>;
}

export default function Alarms() {
  const linked = Number(useSearchParams()?.get('alarm')) || null;      // ?alarm=12: a notification or the assistant points here
  const [state, setState] = useState<'active' | 'resolved' | 'all'>(linked ? 'all' : 'active');
  const [sev, setSev] = useState<AlarmSeverity | ''>('');
  const [q, setQ] = useState('');
  const [sel, setSel] = useState<number | null>(linked);
  useEffect(() => { if (linked) { setSel(linked); setState('all'); } }, [linked]);
  const [showSymptoms, setShowSymptoms] = useState(false);
  const list = useQuery({ queryKey: ['netmon', 'alarms', state, sev, q], refetchInterval: 30_000,
    queryFn: () => netmonApi.alarms({ state, severity: sev || undefined, q: q.trim() || undefined }).then((r) => r.data) });
  const items = list.data?.items ?? [];
  const byId = useMemo(() => new Map(items.map((a) => [a.id, a])), [items]);
  const roots = items.filter((a) => !a.root_cause_id || !byId.has(a.root_cause_id) || a.state === 'resolved');
  const kids = (id: number) => items.filter((a) => a.root_cause_id === id && a.state !== 'resolved');
  const s = list.data?.summary;
  const picked = sel != null ? byId.get(sel) : undefined;

  return (
    <div className="flex flex-col gap-3">
      {list.data?.in_maintenance && <p className="m-0 flex items-center gap-2 rounded-[12px] bg-[#EEF4FB] px-4 py-2.5 text-[12.5px] text-[#1E3A5F]">
        <Wrench size={14} aria-hidden />A maintenance window is running: alarms of the devices in it are recorded but nobody is notified.</p>}
      <section className="grid grid-cols-2 gap-3 md:grid-cols-5" aria-label="Alarm summary">
        {(['critical', 'major', 'minor', 'warning'] as AlarmSeverity[]).map((k) => (
          <button key={k} type="button" onClick={() => { setSev(sev === k ? '' : k); setState('active'); }}
            className={`rounded-[14px] bg-white px-4 py-3 text-left ${CARD_SHADOW} ${sev === k ? 'ring-2 ring-[#28578F]' : ''}`}>
            <span className="flex items-center gap-1.5 text-[12px] font-semibold text-[#334155]"><i className="h-2 w-2 rounded-full" style={{ background: SEV[k].c }} />{SEV[k].label}</span>
            <b className="mt-1 block text-[24px] leading-none tabular-nums" style={{ color: s?.[k] ? SEV[k].ink : '#0F172A' }}>{s?.[k] ?? '—'}</b>
            <span className="text-[11.5px] text-[#64748B]">active</span></button>))}
        <div className={`rounded-[14px] bg-white px-4 py-3 ${CARD_SHADOW}`}>
          <span className="text-[12px] font-semibold text-[#334155]">Not acknowledged</span>
          <b className="mt-1 block text-[24px] leading-none tabular-nums text-[#0F172A]">{s?.unacknowledged ?? '—'}</b>
          <span className="text-[11.5px] text-[#64748B]">{s?.symptoms ? `+ ${s.symptoms} symptom${s.symptoms === 1 ? '' : 's'} of these` : 'nobody has looked yet'}</span></div>
      </section>

      <section className={`overflow-hidden rounded-[14px] bg-white ${CARD_SHADOW}`}>
        <div className="flex flex-wrap items-center gap-2 border-b border-[#EEF1F5] px-4 py-3">
          <div className="inline-flex rounded-[10px] bg-[#F1F5F9] p-0.5" role="tablist" aria-label="Alarm state">
            {(['active', 'resolved', 'all'] as const).map((k) => (
              <button key={k} type="button" role="tab" aria-selected={state === k} onClick={() => setState(k)}
                className={`h-8 rounded-[8px] px-3 text-[12px] font-medium ${state === k ? 'bg-white text-[#0F172A] shadow-sm' : 'text-[#64748B]'}`}>
                {k === 'active' ? 'Active' : k === 'resolved' ? 'Resolved' : 'All'}</button>))}
          </div>
          <label className="relative flex min-w-[200px] flex-1 items-center md:max-w-[320px]">
            <Search size={14} className="pointer-events-none absolute left-2.5 text-[#94A3B8]" aria-hidden />
            <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search alarms" aria-label="Search alarms"
              className="h-9 w-full rounded-[10px] border border-[#D7DCE3] bg-white pl-8 pr-3 text-[12.5px] outline-none focus:border-[#28578F]" />
          </label>
          {sev && <button type="button" onClick={() => setSev('')} className="inline-flex h-8 items-center gap-1 rounded-full bg-[#EAF1F9] px-3 text-[12px] text-[#28578F]">
            {SEV[sev].label} only <X size={12} aria-hidden /></button>}
          <label className="ml-auto inline-flex items-center gap-2 text-[12px] text-[#475569]">
            <input type="checkbox" checked={showSymptoms} onChange={(e) => setShowSymptoms(e.target.checked)} />Show symptoms under their cause</label>
        </div>
        <div className="grid xl:grid-cols-[minmax(0,1fr)_400px]">
          <div className="min-h-[360px]">
            {list.isLoading ? <div className="p-6"><Loading rows={5} /></div>
              : list.isError ? <p role="alert" className="m-4 rounded-[10px] bg-[#FEF2F2] px-3 py-2 text-[12.5px] text-[#991B1B]">Could not load alarms: {errText(list.error)}</p>
              : !roots.length ? <div className="p-6"><Empty icon={<CheckCheck size={18} />} title={state === 'active' ? 'No active alarms' : 'Nothing here'}
                  body={state === 'active' ? 'Every polled device answers, every enabled link is up and no port is over its limits.' : 'No alarm matches these filters.'} /></div>
              : <ul className="m-0 list-none divide-y divide-[#EEF1F5] p-0">
                  {roots.map((a) => { const ks = kids(a.id); return (
                    <li key={a.id}>
                      <Row a={a} on={sel === a.id} onClick={() => setSel(a.id)} symptoms={ks.length} />
                      {showSymptoms && ks.length > 0 && <ul className="m-0 list-none border-l-2 border-[#E2E8F0] p-0 pl-4">
                        {ks.map((k) => <li key={k.id}><Row a={k} on={sel === k.id} onClick={() => setSel(k.id)} symptom /></li>)}</ul>}
                    </li>); })}
                </ul>}
          </div>
          <aside className="border-t border-[#EEF1F5] bg-[#FCFDFE] p-4 xl:border-l xl:border-t-0">
            {picked ? <AlarmDetail a={picked} cause={picked.root_cause_id ? byId.get(picked.root_cause_id) : undefined}
              symptoms={kids(picked.id)} onPick={setSel} onClose={() => setSel(null)} />
              : <Help />}
          </aside>
        </div>
      </section>
    </div>
  );
}

function Row({ a, on, onClick, symptoms = 0, symptom }: { a: NetAlarm; on: boolean; onClick: () => void; symptoms?: number; symptom?: boolean }) {
  return (
    <button type="button" onClick={onClick} className={`flex w-full items-start gap-3 px-4 py-2.5 text-left hover:bg-[#F8FAFC] ${on ? 'bg-[#F1F6FC]' : ''}`}>
      <SevPill s={a.severity} />
      <span className="min-w-0 flex-1">
        <b className={`block truncate text-[13px] ${a.state === 'resolved' ? 'text-[#64748B] line-through decoration-[#CBD5E1]' : 'text-[#0F172A]'}`}>{a.title}</b>
        <span className="mt-0.5 flex flex-wrap items-center gap-x-2 text-[11.5px] text-[#64748B]">
          <span>{KIND_LABEL[a.kind] ?? a.kind}</span><span>· {SOURCE_LABEL[a.source] ?? a.source}</span>
          {a.asset && <span>· {a.asset.name}{a.asset.ip ? ` (${a.asset.ip})` : ''}</span>}
          <span>· {a.state === 'resolved' ? `resolved ${ago(a.resolved_at)}` : `since ${ago(a.first_seen)}`}</span>
          {a.count > 1 && <span>· {a.count}×</span>}
          {(a.detail as { flapping?: boolean })?.flapping && <span className="rounded bg-[#FEF7E6] px-1 text-[#92400E]">flapping</span>}
        </span>
      </span>
      <span className="flex shrink-0 flex-col items-end gap-1 text-[11px]">
        {a.state === 'acknowledged' && <span className="rounded-full bg-[#EAF1F9] px-2 py-0.5 text-[#28578F]">Acknowledged</span>}
        {a.state === 'open' && <span className="rounded-full bg-[#FDECEC] px-2 py-0.5 font-semibold text-[#991B1B]">New</span>}
        {a.in_maintenance && <span className="inline-flex items-center gap-1 rounded-full bg-[#F1F5F9] px-2 py-0.5 text-[#475569]"><BellOff size={11} />Maintenance</span>}
        {symptom && <span className="rounded-full bg-[#F1F5F9] px-2 py-0.5 text-[#475569]">Symptom</span>}
        {symptoms > 0 && <span className="rounded-full bg-[#FFF4EC] px-2 py-0.5 font-semibold text-[#9A3412]">Root cause of {symptoms}</span>}
        {a.ticket && <span className="rounded-full bg-[#F1F5F9] px-2 py-0.5 text-[#475569]">#{a.ticket}</span>}
      </span>
      <ChevronRight size={14} className="mt-1 shrink-0 text-[#CBD5E1]" aria-hidden />
    </button>
  );
}

function AlarmDetail({ a, cause, symptoms, onPick, onClose }: { a: NetAlarm; cause?: NetAlarm; symptoms: NetAlarm[]; onPick: (id: number) => void; onClose: () => void }) {
  const qc = useQueryClient();
  const [note, setNote] = useState('');
  const [err, setErr] = useState<string | null>(null);
  const people = useQuery({ queryKey: ['netmon', 'assignees'], queryFn: () => netmonApi.assignees().then((r) => r.data), staleTime: 300_000 });
  const done = () => { setErr(null); setNote(''); qc.invalidateQueries({ queryKey: ['netmon'] }); };
  const act = useMutation({ mutationFn: (f: () => Promise<unknown>) => f(), onSuccess: done, onError: (e) => setErr(errText(e)) });
  const open = a.state !== 'resolved';
  const d = a.detail as Record<string, unknown>;
  const facts: [string, React.ReactNode][] = [
    ['What', KIND_LABEL[a.kind] ?? a.kind], ['Seen by', SOURCE_LABEL[a.source] ?? a.source],
    ['Device', a.asset ? <Link key="d" href={`/assets/${a.asset_id}`} className="text-[#28578F] hover:underline">{a.asset.name}</Link> : '—'],
    ['Interface', a.if_name ?? '—'], ['First seen', new Date(a.first_seen).toLocaleString()], ['Last seen', ago(a.last_seen)],
    ['Occurrences', a.count], ['Notified', a.notified_at ? ago(a.notified_at) : a.in_maintenance ? 'No: maintenance' : a.root_cause_id ? 'No: symptom' : 'No'],
  ];
  if (typeof d?.in === 'string') facts.push(['Traffic', `in ${d.in} · out ${d.out}`]);
  if (typeof d?.error === 'string') facts.push(['Error', d.error as string]);
  return (
    <div className="flex flex-col gap-3">
      <header className="flex items-start gap-2">
        <div className="min-w-0 flex-1"><SevPill s={a.severity} /><h2 className="m-0 mt-1.5 !text-[14.5px] font-semibold text-[#0F172A]">{a.title}</h2>
          <p className="m-0 text-[12px] text-[#64748B]">{a.state === 'resolved' ? `Resolved by ${a.resolved_by} ${ago(a.resolved_at)}` : a.state === 'acknowledged' ? `Acknowledged by ${a.acked_by} ${ago(a.acked_at)}` : 'New: nobody has acknowledged it'}</p></div>
        <button type="button" onClick={onClose} aria-label="Close" className="grid h-8 w-8 place-items-center rounded-[8px] text-[#64748B] hover:bg-[#F1F5F9]"><X size={16} /></button>
      </header>
      {cause && <button type="button" onClick={() => onPick(cause.id)} className="rounded-[10px] border border-[#FED7AA] bg-[#FFF4EC] px-3 py-2 text-left text-[12px] text-[#9A3412]">
        <b>Probably caused by:</b> {cause.title}. Fix that first; this one clears with it.</button>}
      {symptoms.length > 0 && <div className="rounded-[10px] border border-[#FED7AA] bg-[#FFF4EC] px-3 py-2 text-[12px] text-[#9A3412]">
        <b>Root cause of {symptoms.length} more alarm{symptoms.length === 1 ? '' : 's'}</b> on devices behind it; they were not notified separately.
        <ul className="m-0 mt-1 list-disc pl-4">{symptoms.slice(0, 6).map((k) => <li key={k.id}><button type="button" className="underline" onClick={() => onPick(k.id)}>{k.title}</button></li>)}</ul></div>}
      <dl className="m-0 grid grid-cols-2 gap-1.5">{facts.map(([k, v]) => (
        <div key={k} className="min-w-0 rounded-[8px] bg-white px-2.5 py-1.5 ring-1 ring-[#EEF1F5]"><dt className="text-[10.5px] font-medium uppercase tracking-[0.04em] text-[#94A3B8]">{k}</dt>
          <dd className="m-0 break-words text-[12px] text-[#0F172A]">{v}</dd></div>))}</dl>

      {open && <div className="flex flex-wrap gap-1.5">
        {a.state === 'open' && <Btn icon={<Check size={13} />} label="Acknowledge" busy={act.isPending} onClick={() => act.mutate(() => netmonApi.ack(a.id, note || undefined))} primary />}
        <Btn icon={<CheckCheck size={13} />} label="Resolve" busy={act.isPending} onClick={() => act.mutate(() => netmonApi.resolve(a.id, note || undefined))} />
        {a.ticket ? <Link href={`/helpdesk/tickets/${encodeURIComponent(a.ticket)}`} className="inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-[#D7DCE3] bg-white px-2.5 text-[12px] font-medium text-[#28578F] hover:bg-[#F5F9FD]"><Ticket size={13} />Ticket #{a.ticket}</Link>
          : <Btn icon={<Ticket size={13} />} label="Open Help Desk ticket" busy={act.isPending} onClick={() => act.mutate(() => netmonApi.ticket(a.id))} />}
      </div>}
      {open && <label className="flex items-center gap-2 text-[12px] text-[#475569]"><UserPlus size={14} aria-hidden />
        <select value={a.assignee_id ?? ''} disabled={act.isPending} aria-label="Assign to"
          onChange={(e) => act.mutate(() => netmonApi.assign(a.id, e.target.value ? Number(e.target.value) : null))}
          className="h-8 min-w-0 flex-1 rounded-[9px] border border-[#D7DCE3] bg-white px-2 text-[12px]">
          <option value="">Not assigned</option>
          {(people.data ?? []).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select></label>}
      <div className="flex gap-1.5">
        <input value={note} onChange={(e) => setNote(e.target.value)} placeholder={open ? 'Add a note (saved with your next action, or as a comment)' : 'Add a comment'}
          aria-label="Note" className="h-8 min-w-0 flex-1 rounded-[9px] border border-[#D7DCE3] bg-white px-2.5 text-[12px] outline-none focus:border-[#28578F]" />
        <Btn icon={<MessageSquare size={13} />} label="Comment" busy={act.isPending} disabled={!note.trim()} onClick={() => act.mutate(() => netmonApi.comment(a.id, note))} />
      </div>
      {err && <p role="alert" className="m-0 rounded-[8px] bg-[#FEF2F2] px-2.5 py-1.5 text-[12px] text-[#991B1B]">{err}</p>}
      {a.comments.length > 0 && <section>
        <h3 className="m-0 mb-1 !text-[12.5px] font-semibold text-[#0F172A]">History</h3>
        <ol className="m-0 flex list-none flex-col gap-1.5 p-0">{[...a.comments].reverse().map((c, i) => (
          <li key={i} className="rounded-[8px] bg-white px-2.5 py-1.5 text-[12px] ring-1 ring-[#EEF1F5]"><span className="text-[11px] text-[#94A3B8]">{c.by} · {ago(c.at)}</span>
            <p className="m-0 text-[#334155]">{c.text}</p></li>))}</ol></section>}
    </div>
  );
}

function Btn({ icon, label, onClick, busy, disabled, primary }: { icon: React.ReactNode; label: string; onClick: () => void; busy?: boolean; disabled?: boolean; primary?: boolean }) {
  return <button type="button" onClick={onClick} disabled={busy || disabled} style={primary ? { color: '#fff' } : undefined}
    className={`inline-flex h-8 items-center gap-1.5 rounded-[9px] px-2.5 text-[12px] font-medium disabled:opacity-50 ${primary ? 'bg-[#28578F] hover:bg-[#1F4673]' : 'border border-[#D7DCE3] bg-white text-[#334155] hover:bg-[#F8FAFC]'}`}>{icon}{label}</button>;
}

function Help() {
  return (
    <div className="flex flex-col gap-2 text-[12px] text-[#475569]">
      <h2 className="m-0 !text-[13.5px] font-semibold text-[#0F172A]">How alarms work</h2>
      <p className="m-0">CAIVA polls every SNMP device every 5 minutes and listens for SNMP traps and syslog. A problem opens one alarm; it is repeated, not duplicated, while it lasts, and closes by itself when the condition clears.</p>
      <ul className="m-0 flex list-disc flex-col gap-1 pl-4">
        <li><b>Acknowledge</b>: &quot;I am on it&quot;. The alarm stays until the problem is gone.</li>
        <li><b>Root cause</b>: when a switch dies, the devices behind it are its symptoms. Only the switch notifies.</li>
        <li><b>Flapping</b>: a problem that clears and returns within 15 minutes reopens the same alarm.</li>
        <li><b>Maintenance</b>: planned work. Alarms are recorded but nobody is woken up.</li>
      </ul>
      <p className="m-0">Pick an alarm to work on it.</p>
    </div>
  );
}
