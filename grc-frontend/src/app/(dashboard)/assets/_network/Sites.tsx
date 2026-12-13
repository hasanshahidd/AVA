'use client';

/** Sites: "Which branches have their own collector?" A CAIVA agent at a branch receives that site's traps, syslog
 * and traffic data locally and forwards them, so devices that the central server cannot reach are still monitored. */
import { useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Building2, Pencil, Plus, Trash2, X } from 'lucide-react';
import { errText, netsvcApi, type NetSiteRow, type SiteIn } from '@/lib/netsvcApi';
import { CARD_SHADOW, Empty, Loading } from '../../dashboard/_components/kit';
import { ago } from './Alarms';

export default function Sites() {
  const q = useQuery({ queryKey: ['netsvc', 'sites'], queryFn: () => netsvcApi.sites().then((r) => r.data), refetchInterval: 60_000 });
  const [editing, setEditing] = useState<NetSiteRow | 'new' | null>(null);
  const items = q.data?.items ?? [];
  const stale = items.filter((s) => s.collector && (!s.last_ingest_at || Date.now() - new Date(s.last_ingest_at).getTime() > 15 * 60_000));
  return (
    <div className="flex flex-col gap-3">
      <header className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="m-0 !text-[15px] font-semibold text-[#0F172A]">Which sites have their own collector?</h2>
          <p className="m-0 mt-0.5 max-w-[760px] text-[12.5px] text-[#64748B]">For a branch office the CAIVA server cannot reach directly, install a CAIVA agent there and make it the site&apos;s collector.
            Devices at the site send their alerts and traffic data to that agent, which forwards them to CAIVA.</p>
        </div>
        <button type="button" onClick={() => setEditing('new')} style={{ color: '#fff' }}
          className="inline-flex h-9 items-center gap-1.5 rounded-[10px] bg-[#28578F] px-3.5 text-[12.5px] font-semibold hover:bg-[#1F4673]"><Plus size={14} aria-hidden />Add site</button>
      </header>
      {stale.length > 0 && <p role="status" className="m-0 rounded-[12px] bg-[#FEF7E6] px-4 py-2.5 text-[12.5px] text-[#92400E]">
        No data for 15 minutes from the collector of {stale.map((s) => s.name).join(', ')}. Check that the agent is running there (<code>complyverse_agent netcollect</code>).</p>}
      {q.isLoading ? <div className={`rounded-[14px] bg-white p-6 ${CARD_SHADOW}`}><Loading rows={3} /></div>
        : q.isError ? <p role="alert" className="m-0 rounded-[12px] bg-[#FEF2F2] px-4 py-3 text-[13px] text-[#991B1B]">{errText(q.error, 'Could not load the sites.')}</p>
        : !items.length ? <div className={`rounded-[14px] bg-white p-6 ${CARD_SHADOW}`}>
            <Empty icon={<Building2 size={18} />} title="All devices are monitored from the central server"
              body="That is fine for one office. Add a site when a branch has devices CAIVA cannot reach, or to keep its alert traffic local." /></div>
        : <section className={`overflow-x-auto rounded-[14px] bg-white ${CARD_SHADOW}`}>
          <table className="w-full min-w-[880px] border-collapse text-[12.5px]">
            <thead><tr className="border-b border-[#EEF1F5] text-left text-[11.5px] text-[#64748B]">
              <th className="px-4 py-2 font-medium">Site</th><th className="px-2 py-2 font-medium">Collector</th><th className="px-2 py-2 font-medium">Subnets</th>
              <th className="px-2 py-2 text-right font-medium">Devices</th><th className="px-2 py-2 font-medium">Last data</th>
              <th className="px-2 py-2 font-medium">Device polling</th><th className="px-4 py-2" /></tr></thead>
            <tbody>{items.map((s) => <Row key={s.id} s={s} onEdit={() => setEditing(s)} />)}</tbody>
          </table></section>}
      <details className={`rounded-[14px] bg-white px-4 py-3 ${CARD_SHADOW}`}>
        <summary className="cursor-pointer text-[12.5px] font-semibold text-[#334155]">How to set up a branch collector</summary>
        <ol className="m-0 mt-2 flex flex-col gap-1.5 pl-5 text-[12.5px] text-[#334155]">
          <li>Enroll a CAIVA agent on a always-on machine at the branch (<Link href="/agents?tab=install" className="text-[#28578F] underline">Agents</Link>).</li>
          <li>Add the site here: its subnets (for example 10.20.0.0/16) and that agent as the collector.</li>
          <li>Save each branch device&apos;s SNMP login (v2c community or v3 user) in <Link href="/db-health?tab=list" className="text-[#28578F] underline">DB & Device Health</Link>. The agent picks them up by itself.</li>
          <li>On the agent machine run <code className="rounded bg-[#F1F5F9] px-1">complyverse_agent netcollect</code> (as administrator / root: it listens on UDP 162, 514, 2055 and 6343).</li>
          <li>Point the branch devices&apos; SNMP traps, syslog, NetFlow / IPFIX and sFlow at the agent machine instead of the CAIVA server, and allow SNMP (UDP 161) from the agent machine.</li>
        </ol>
        <p className="m-0 mt-2 text-[12px] text-[#64748B]">Once a site has a collector, its agent reads the site&apos;s SNMP devices every 5 minutes (ports, traffic, CPU and memory) instead of the central server.
          SNMP logins are sent only to that agent over the encrypted connection and kept in its memory, never on its disk. If CAIVA is unreachable, the agent keeps the readings and sends them later.</p>
      </details>
      {editing && <SiteForm initial={editing === 'new' ? null : editing} agents={q.data?.agents ?? []} onClose={() => setEditing(null)} />}
    </div>
  );
}

/** Status first, then the next step: polled devices, the one failing, or what to do when nothing was polled yet. */
function Polling({ s }: { s: NetSiteRow }) {
  if (!s.collector) return <span className="text-[#64748B]">Central server</span>;
  const li = s.last_ingest;
  const polled = Number(li.devices_polled ?? 0), failed = Number(li.devices_failed ?? 0);
  if (!li.last_poll_at) return <span className="text-[#64748B]">Waiting for the first poll
    <span className="block text-[11px]">{s.devices ? 'Starts within 5 minutes of running netcollect, with logins from DB & Device Health.' : 'No devices at this site yet: add its subnets or devices.'}</span></span>;
  const err = typeof li.last_error === 'string' ? li.last_error : '';
  return <>
    <span className="inline-flex items-center gap-1.5"><i className="h-2 w-2 shrink-0 rounded-full" style={{ background: failed ? '#D97706' : polled ? '#16A34A' : '#94A3B8' }} />
      {polled ? `${polled - failed} of ${polled} answering` : 'No SNMP logins for this site'}</span>
    <span className="block text-[11px] text-[#64748B]">{ago(String(li.last_poll_at))}{!polled && ' · add them in DB & Device Health'}</span>
    {err && <span title={err} className="block truncate text-[11px] text-[#92400E]">{err}</span>}
  </>;
}

function Row({ s, onEdit }: { s: NetSiteRow; onEdit: () => void }) {
  const qc = useQueryClient();
  const del = useMutation({ mutationFn: () => netsvcApi.deleteSite(s.id), onSuccess: () => qc.invalidateQueries({ queryKey: ['netsvc'] }) });
  const ok = s.collector?.status === 'active';
  return (
    <tr className="border-b border-[#F1F5F9] align-top">
      <td className="px-4 py-2.5 font-semibold text-[#0F172A]">{s.name}</td>
      <td className="px-2 py-2.5">{s.collector ? <><span className="inline-flex items-center gap-1.5"><i className="h-2 w-2 rounded-full" style={{ background: ok ? '#16A34A' : '#D97706' }} />
        {s.collector.name}</span><span className="block text-[11px] text-[#64748B]">{ok ? 'online' : s.collector.status} · seen {ago(s.collector.last_heartbeat_at)}</span></>
        : <span className="text-[#64748B]">Central server</span>}</td>
      <td className="px-2 py-2.5 text-[#334155]">{s.subnets.join(', ') || '—'}</td>
      <td className="px-2 py-2.5 text-right tabular-nums">{s.devices}</td>
      <td className="px-2 py-2.5 text-[#334155]">{s.collector ? (s.last_ingest_at ? <>{ago(s.last_ingest_at)}<span className="block text-[11px] text-[#64748B]">
        {['traps', 'syslog', 'flows', 'polls'].map((k) => `${s.last_ingest[k] ?? 0} ${k}`).join(' · ')}{s.last_ingest.dropped ? ` · ${s.last_ingest.dropped} from unknown devices` : ''}</span></> : 'Nothing yet') : '—'}</td>
      <td className="max-w-[260px] px-2 py-2.5 text-[#334155]"><Polling s={s} /></td>
      <td className="whitespace-nowrap px-4 py-2.5 text-right">
        <button type="button" onClick={onEdit} aria-label={`Edit ${s.name}`} className="rounded-[8px] p-1.5 text-[#475569] hover:bg-[#F1F5F9]"><Pencil size={14} /></button>
        <button type="button" disabled={del.isPending} aria-label={`Delete ${s.name}`} onClick={() => { if (window.confirm(`Delete the site "${s.name}"? Its devices go back to the central server.`)) del.mutate(); }}
          className="rounded-[8px] p-1.5 text-[#991B1B] hover:bg-[#FEF2F2]"><Trash2 size={14} /></button>
        {del.isError && <span role="alert" className="block text-[11px] text-[#991B1B]">{errText(del.error)}</span>}
      </td>
    </tr>);
}

function SiteForm({ initial, agents, onClose }: { initial: NetSiteRow | null; agents: NetSiteRow['collector'][]; onClose: () => void }) {
  const qc = useQueryClient();
  const [f, setF] = useState<SiteIn>({ name: initial?.name ?? '', collector_agent_id: initial?.collector_agent_id ?? null, subnets: initial?.subnets ?? [], asset_ids: initial?.asset_ids ?? [] });
  const [subnets, setSubnets] = useState((initial?.subnets ?? []).join('\n'));
  const save = useMutation({
    mutationFn: () => { const b = { ...f, subnets: subnets.split(/[\s,;]+/).map((x) => x.trim()).filter(Boolean) }; return initial ? netsvcApi.updateSite(initial.id, b) : netsvcApi.createSite(b); },
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ['netsvc'] }); onClose(); },
  });
  return (
    <div className="fixed inset-0 z-[120] flex justify-end bg-[#0F172A]/30" role="dialog" aria-modal="true" aria-label={initial ? `Edit ${initial.name}` : 'Add site'} onKeyDown={(e) => e.key === 'Escape' && onClose()}>
      <form className="flex h-full w-full max-w-[460px] flex-col bg-white shadow-xl" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
        <div className="flex items-center gap-2 border-b border-[#EEF1F5] px-5 py-4">
          <h2 className="m-0 flex-1 !text-[15px] font-semibold text-[#0F172A]">{initial ? `Edit ${initial.name}` : 'Add site'}</h2>
          <button type="button" onClick={onClose} aria-label="Close" className="grid h-8 w-8 place-items-center rounded-[8px] text-[#64748B] hover:bg-[#F1F5F9]"><X size={16} /></button>
        </div>
        <div className="flex flex-1 flex-col gap-3 overflow-y-auto px-5 py-4 text-[12.5px]">
          <label className="flex flex-col gap-1 font-medium text-[#334155]">Site name
            <input autoFocus required maxLength={200} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="e.g. Lahore branch" className="h-9 rounded-[9px] border border-[#D7DCE3] px-2.5 font-normal" /></label>
          <label className="flex flex-col gap-1 font-medium text-[#334155]">Subnets at this site <span className="font-normal text-[#64748B]">one per line; every inventory device with an address inside belongs to the site</span>
            <textarea rows={4} value={subnets} onChange={(e) => setSubnets(e.target.value)} placeholder={'10.20.0.0/16\n192.168.50.0/24'} className="rounded-[9px] border border-[#D7DCE3] px-2.5 py-2 font-mono font-normal" /></label>
          <label className="flex flex-col gap-1 font-medium text-[#334155]">Collector
            <select value={f.collector_agent_id ?? ''} onChange={(e) => setF({ ...f, collector_agent_id: e.target.value ? Number(e.target.value) : null })} className="h-9 rounded-[9px] border border-[#D7DCE3] bg-white px-2 font-normal">
              <option value="">None: monitored from the central server</option>
              {agents.filter(Boolean).map((a) => <option key={a!.id} value={a!.id}>{a!.name}{a!.hostname ? ` (${a!.hostname})` : ''}{a!.status !== 'active' ? ` · ${a!.status}` : ''}</option>)}</select>
            {!agents.length && <span className="font-normal text-[#64748B]">No agent is enrolled yet: enroll one at the branch first (<Link href="/agents?tab=install" className="text-[#28578F] underline">Agents</Link>).</span>}</label>
          {save.isError && <p role="alert" className="m-0 rounded-[10px] bg-[#FEF2F2] px-3 py-2 text-[#991B1B]">{errText(save.error, 'Could not save the site.')}</p>}
        </div>
        <div className="flex border-t border-[#EEF1F5] px-5 py-3">
          <button type="submit" disabled={!f.name.trim() || save.isPending} style={{ color: '#fff' }} className="ml-auto h-9 rounded-[10px] bg-[#28578F] px-4 text-[12.5px] font-semibold hover:bg-[#1F4673] disabled:opacity-60">
            {save.isPending ? 'Saving…' : initial ? 'Save changes' : 'Add site'}</button>
        </div>
      </form>
    </div>);
}
