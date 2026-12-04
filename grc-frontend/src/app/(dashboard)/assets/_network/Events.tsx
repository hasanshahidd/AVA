'use client';

/** Raw messages the devices sent: SNMP traps and syslog lines (kept 14 days by default). */
import { useState } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { Inbox, Search } from 'lucide-react';
import { netmonApi } from '@/lib/netmonApi';
import { CARD_SHADOW, Empty, Loading } from '../../dashboard/_components/kit';
import { SevPill } from './Alarms';

export default function Events({ onAlarm }: { onAlarm: (id: number) => void }) {
  const [kind, setKind] = useState<'' | 'trap' | 'syslog'>('');
  const [hours, setHours] = useState(24);
  const [q, setQ] = useState('');
  const [onlyBad, setOnlyBad] = useState(false);
  const ev = useQuery({ queryKey: ['netmon', 'events', kind, hours, q, onlyBad], refetchInterval: 30_000,
    queryFn: () => netmonApi.events({ kind: kind || undefined, hours, q: q.trim() || undefined,
      severity: onlyBad ? 'critical,major,minor,warning' : undefined }).then((r) => r.data) });
  const items = ev.data?.items ?? [];
  return (
    <section className={`overflow-hidden rounded-[14px] bg-white ${CARD_SHADOW}`}>
      <div className="flex flex-wrap items-center gap-2 border-b border-[#EEF1F5] px-4 py-3">
        <div className="inline-flex rounded-[10px] bg-[#F1F5F9] p-0.5" role="tablist" aria-label="Source">
          {([['', 'All'], ['trap', 'SNMP traps'], ['syslog', 'Syslog']] as const).map(([k, l]) => (
            <button key={k} type="button" role="tab" aria-selected={kind === k} onClick={() => setKind(k)}
              className={`h-8 rounded-[8px] px-3 text-[12px] font-medium ${kind === k ? 'bg-white text-[#0F172A] shadow-sm' : 'text-[#64748B]'}`}>{l}</button>))}
        </div>
        <label className="relative flex min-w-[200px] flex-1 items-center md:max-w-[320px]">
          <Search size={14} className="pointer-events-none absolute left-2.5 text-[#94A3B8]" aria-hidden />
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search message, device IP or tag" aria-label="Search events"
            className="h-9 w-full rounded-[10px] border border-[#D7DCE3] bg-white pl-8 pr-3 text-[12.5px] outline-none focus:border-[#28578F]" />
        </label>
        <select value={hours} onChange={(e) => setHours(Number(e.target.value))} aria-label="Time window"
          className="h-9 rounded-[10px] border border-[#D7DCE3] bg-white px-2 text-[12.5px]">
          <option value={1}>Last hour</option><option value={24}>Last 24 hours</option><option value={168}>Last 7 days</option><option value={336}>Last 14 days</option>
        </select>
        <label className="ml-auto inline-flex items-center gap-2 text-[12px] text-[#475569]">
          <input type="checkbox" checked={onlyBad} onChange={(e) => setOnlyBad(e.target.checked)} />Warnings and worse only</label>
      </div>
      {ev.isLoading ? <div className="p-6"><Loading rows={6} /></div>
        : ev.isError ? <p role="alert" className="m-4 rounded-[10px] bg-[#FEF2F2] px-3 py-2 text-[12.5px] text-[#991B1B]">Could not load events.</p>
        : !items.length ? <div className="p-6"><Empty icon={<Inbox size={18} />} title="No messages received"
            body="Point your switches, routers and firewalls at CAIVA: SNMP traps to UDP 162 and syslog to UDP 514 of the CAIVA collector. Only devices that are in the inventory are accepted." /></div>
        : <div className="max-h-[640px] overflow-auto">
            <table className="w-full border-collapse text-[12px]">
              <thead className="sticky top-0 bg-[#F8FAFC] text-left text-[11px] uppercase tracking-[0.04em] text-[#64748B]">
                <tr><th className="px-4 py-2 font-medium">Time</th><th className="px-2 py-2 font-medium">Severity</th><th className="px-2 py-2 font-medium">Device</th>
                  <th className="px-2 py-2 font-medium">Source</th><th className="px-2 py-2 font-medium">Message</th><th className="px-4 py-2 font-medium">Alarm</th></tr>
              </thead>
              <tbody>{items.map((e) => (
                <tr key={e.id} className="border-t border-[#EEF1F5] align-top hover:bg-[#FAFBFD]">
                  <td className="whitespace-nowrap px-4 py-2 tabular-nums text-[#475569]">{new Date(e.ts).toLocaleString()}</td>
                  <td className="px-2 py-2"><SevPill s={e.severity} /></td>
                  <td className="px-2 py-2">{e.asset_id && e.asset ? <Link href={`/assets/${e.asset_id}`} className="font-medium text-[#28578F] hover:underline">{e.asset.name}</Link> : null}
                    <span className="block text-[11px] text-[#94A3B8]">{e.source_ip}</span></td>
                  <td className="whitespace-nowrap px-2 py-2 text-[#475569]">{e.kind === 'trap' ? 'SNMP trap' : (e.kind as string) === 'flow' ? 'Traffic' : 'Syslog'}<span className="block text-[11px] text-[#94A3B8]">{e.name}</span></td>
                  <td className="px-2 py-2 text-[#0F172A]"><span className="line-clamp-3 break-words">{e.message}</span></td>
                  <td className="px-4 py-2">{e.alarm_id ? <button type="button" onClick={() => onAlarm(e.alarm_id!)} className="text-[#28578F] hover:underline">#{e.alarm_id}</button> : <span className="text-[#CBD5E1]">—</span>}</td>
                </tr>))}</tbody>
            </table>
          </div>}
    </section>
  );
}
