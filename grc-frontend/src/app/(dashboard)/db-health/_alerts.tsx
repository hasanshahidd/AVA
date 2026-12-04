'use client';

/** Alert history (every alert / recovery with per-channel delivery) and alert rules per login.
 * Data: GET /db-health/alerts/history, GET /db-health/alert-rules. Editing stays in the drawer settings. */
import { useState } from 'react';
import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { Bell, Mail, MessageSquare, Users, Webhook } from 'lucide-react';
import { dbHealthApi, ENGINE_LABEL, type AlertChannel, type AlertHistoryItem, type AlertRule, type HealthConnection } from '@/lib/dbHealthApi';
import { CARD_SHADOW, Empty, Loading, Pill, fmtWhen, nfmt, utc } from '../dashboard/_components/kit';
import { STATUS } from './_shared';
import { errText } from './_perf';

const box = `rounded-[14px] border border-[#E2E5EC] bg-white p-[16px] ${CARD_SHADOW}`;
const CH_LABEL: Record<AlertChannel, string> = { email: 'Email', slack: 'Slack', teams: 'Teams', webhook: 'Webhook', in_app: 'In CAIVA' };
const CH_ICON: Record<AlertChannel, typeof Mail> = { email: Mail, slack: MessageSquare, teams: Users, webhook: Webhook, in_app: Bell };
const sel = 'h-8 rounded-[8px] border border-[#D7DCE3] px-2 text-[12px]';

function ChannelBadge({ c }: { c: AlertHistoryItem['channels'][number] }) {
  const Icon = CH_ICON[c.channel] ?? Bell;
  const text = `${CH_LABEL[c.channel] ?? c.channel}${c.count > 1 ? ` ×${c.count}` : ''}`;
  return (
    <span title={c.ok ? `${text}: delivered` : `${text} failed${c.error ? `: ${c.error}` : ''}`}
      className="inline-flex items-center gap-1 whitespace-nowrap rounded-full px-1.5 py-[1px] text-[10.5px] font-semibold"
      style={c.ok ? { background: '#EAF7EE', color: '#166534' } : { background: '#FDECEC', color: '#991B1B' }}>
      <Icon size={11} aria-hidden />{text}
      <span className="sr-only">{c.ok ? ' delivered' : ` failed${c.error ? `: ${c.error}` : ''}`}</span>
    </span>
  );
}

export function AlertHistory({ conns, onOpen }: { conns: HealthConnection[]; onOpen: (id: number) => void }) {
  const [cid, setCid] = useState<number | ''>('');
  const [event, setEvent] = useState<'' | 'alert' | 'recovered'>('');
  const q = useInfiniteQuery({
    queryKey: ['db-health', 'alert-history', cid, event],
    queryFn: ({ pageParam }) => dbHealthApi.alertHistory({ connection_id: cid || undefined, event: event || undefined, limit: 100, before_id: pageParam }).then((r) => r.data),
    initialPageParam: undefined as number | undefined,
    getNextPageParam: (last) => last.next_before_id ?? undefined,
  });
  const items = q.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section className={box} aria-label="Alert history">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <h2 className="m-0 !text-[13.5px] font-semibold">Alert history</h2>
        <select aria-label="Login" value={cid} onChange={(e) => setCid(e.target.value ? Number(e.target.value) : '')} className={`${sel} ml-auto max-w-[240px]`}>
          <option value="">All logins</option>
          {conns.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </select>
        <select aria-label="Event" value={event} onChange={(e) => setEvent(e.target.value as 'alert')} className={sel}>
          <option value="">Alerts and recoveries</option><option value="alert">Alerts only</option><option value="recovered">Recoveries only</option>
        </select>
      </div>
      {q.isLoading ? <Loading /> : q.isError ? <p role="alert" className="m-0 text-[12px] text-[#991B1B]">{errText(q.error)}</p>
        : !items.length ? <Empty compact title="No alerts sent yet" body="An entry is recorded each time a login gets worse (alert) or recovers, with the delivery result per channel. Set channels in a login's Schedule and thresholds." />
        : (<>
          <div className="overflow-auto"><table className="w-full text-[12px]">
            <thead><tr className="text-left text-[#64748B]">
              <th className="py-1.5 pr-2">Time</th><th className="pr-2">Login</th><th className="pr-2">Event</th><th className="pr-2">Login status</th>
              <th className="pr-2">Subject</th><th className="pr-2">Channels</th><th>Checks</th></tr></thead>
            <tbody>{items.map((a) => (
              <tr key={a.id} className="border-t border-[#EEF1F5] align-top">
                <td className="whitespace-nowrap py-1.5 pr-2 text-[#475569]" title={utc(a.ts)?.toLocaleString()}>{fmtWhen(utc(a.ts))}</td>
                <td className="min-w-[150px] pr-2"><button type="button" onClick={() => onOpen(a.connection_id)} className="text-left font-medium text-[#28578F] hover:underline">{a.connection_name}</button>
                  <span className="block text-[11px] text-[#64748B]">{ENGINE_LABEL[a.engine] ?? a.engine}</span></td>
                <td className="whitespace-nowrap pr-2">{a.event === 'recovered' ? <span className="text-[#166534]">Recovered</span> : <span className="font-semibold text-[#991B1B]">Alert</span>}</td>
                <td className="pr-2"><Pill tone={STATUS[a.status] ?? STATUS.n_a} /></td>
                <td className="max-w-[280px] pr-2 text-[#334155]">{a.subject}</td>
                <td className="pr-2"><span className="flex flex-wrap gap-1">{a.channels.length ? a.channels.map((c, i) => <ChannelBadge key={i} c={c} />) : <span className="text-[#94A3B8]">none</span>}</span></td>
                <td className="text-[11.5px] text-[#475569]">{a.checks.map((c) => (
                  <span key={c.key} className="mr-2 inline-flex items-center gap-1 whitespace-nowrap">
                    <i aria-hidden className="inline-block h-[7px] w-[7px] rounded-full" style={{ background: (STATUS[c.status] ?? STATUS.n_a).c }} />
                    {c.label}{c.value != null && c.value !== '' ? ` ${typeof c.value === 'number' ? nfmt(c.value) : c.value}` : ''}
                    <span className="sr-only"> ({(STATUS[c.status] ?? STATUS.n_a).label})</span></span>))}</td>
              </tr>))}</tbody>
          </table></div>
          {q.hasNextPage && <button type="button" disabled={q.isFetchingNextPage} onClick={() => q.fetchNextPage()}
            className="mt-2 h-8 rounded-[8px] border border-[#D7DCE3] px-3 text-[12px] font-medium text-[#334155] hover:bg-[#F8FAFC] disabled:opacity-60">
            {q.isFetchingNextPage ? 'Loading…' : 'Load more'}</button>}
        </>)}
    </section>
  );
}

export function AlertRules({ onEdit }: { onEdit: (connectionId: number) => void }) {
  const q = useQuery({ queryKey: ['db-health', 'alert-rules'], queryFn: () => dbHealthApi.alertRules().then((r) => r.data.items) });
  return (
    <section className={box} aria-label="Alert rules">
      <h2 className="m-0 mb-1 !text-[13.5px] font-semibold">Alert rules</h2>
      <p className="m-0 mb-2 text-[11.5px] text-[#64748B]">Who is told, and when, for each login. Edit opens the login&apos;s Schedule and thresholds.</p>
      {q.isLoading ? <Loading /> : q.isError ? <p role="alert" className="m-0 text-[12px] text-[#991B1B]">{errText(q.error)}</p>
        : !q.data?.length ? <Empty compact title="No logins yet" body="Alert rules appear here for every monitored login." />
        : (
          <div className="overflow-auto"><table className="w-full text-[12px]">
            <thead><tr className="text-left text-[#64748B]">
              <th className="py-1.5 pr-2">Login</th><th className="pr-2">Engine</th><th className="pr-2">Alerting</th><th className="pr-2">Alert on</th>
              <th className="pr-2">Channels</th><th className="pr-2">Custom thresholds</th><th /></tr></thead>
            <tbody>{q.data.map((r) => <RuleRow key={r.connection_id} r={r} onEdit={() => onEdit(r.connection_id)} />)}</tbody>
          </table></div>)}
    </section>
  );
}

function RuleRow({ r, onEdit }: { r: AlertRule; onEdit: () => void }) {
  const ch = r.channels;
  const on: { k: AlertChannel; n?: number }[] = [
    ...(ch.email ? [{ k: 'email' as const, n: ch.email }] : []), ...(ch.slack ? [{ k: 'slack' as const }] : []),
    ...(ch.teams ? [{ k: 'teams' as const }] : []), ...(ch.webhook ? [{ k: 'webhook' as const }] : []),
    ...(ch.in_app ? [{ k: 'in_app' as const, n: ch.in_app }] : []),
  ];
  const custom = r.thresholds.filter((t) => t.custom);
  return (
    <tr className="border-t border-[#EEF1F5] align-top">
      <td className="py-1.5 pr-2 font-medium text-[#0F172A]">{r.name}</td>
      <td className="pr-2 text-[#475569]">{ENGINE_LABEL[r.engine] ?? r.engine}</td>
      <td className="pr-2">{r.enabled ? <span className="text-[#166534]">On</span> : <span className="text-[#64748B]" title={on.length ? 'Scheduled checks are paused' : 'Add a channel to get alerts'}>{on.length ? 'Paused' : 'Off'}</span>}</td>
      <td className="whitespace-nowrap pr-2">{r.on === 'warn' ? 'Warning or worse' : 'Critical'}</td>
      <td className="pr-2">{on.length ? <span className="flex flex-wrap gap-1.5">{on.map(({ k, n }) => { const Icon = CH_ICON[k]; return (
        <span key={k} className="inline-flex items-center gap-1 whitespace-nowrap rounded-full bg-[#F1F5F9] px-1.5 py-[1px] text-[11px] text-[#334155]" title={CH_LABEL[k]}>
          <Icon size={11} aria-hidden />{CH_LABEL[k]}{n ? ` (${nfmt(n)})` : ''}</span>); })}</span>
        : <span className="text-[#B45309]">No channel set</span>}</td>
      <td className="pr-2">{custom.length ? (
        <details><summary className="cursor-pointer text-[#28578F]">{custom.length} custom</summary>
          <ul className="m-0 mt-1 pl-4 text-[11.5px] text-[#475569]">{custom.map((t) => (
            <li key={t.key}>{t.label}: warn {t.warn ?? '—'} · crit {t.crit ?? '—'}</li>))}</ul></details>)
        : <span className="text-[#64748B]">Defaults</span>}</td>
      <td className="text-right"><button type="button" onClick={onEdit} className="h-7 rounded-[8px] border border-[#D7DCE3] px-2 text-[11.5px] font-medium text-[#334155] hover:bg-[#F8FAFC]">Edit</button></td>
    </tr>
  );
}
