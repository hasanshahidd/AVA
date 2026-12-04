'use client';

/** Business services: "Is the Email service healthy?" A service is the set of devices it needs (all of them);
 * its availability comes from the network alarms of those devices, planned maintenance excluded. */
import { useMemo, useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Briefcase, Check, Map as MapIcon, Pencil, Plus, Search, Trash2, X } from 'lucide-react';
import type { MapHighlight } from '@/lib/netflowApi';
import { networkMapApi } from '@/lib/networkMapApi';
import { errText, netsvcApi, type NetServiceRow, type ServiceIn, type SlaStatus } from '@/lib/netsvcApi';
import { CARD_SHADOW, Empty, Loading } from '../../dashboard/_components/kit';

const SLA: Record<SlaStatus, { label: string; c: string; bg: string; ink: string; help: string }> = {
  ok: { label: 'Meeting SLA', c: '#16A34A', bg: '#EAF7EE', ink: '#166534', help: 'Up enough over the last 30 days.' },
  at_risk: { label: 'At risk', c: '#D97706', bg: '#FEF7E6', ink: '#92400E', help: 'A device is down now or the last 7 days were below target.' },
  breached: { label: 'SLA breached', c: '#DC2626', bg: '#FEF2F2', ink: '#991B1B', help: 'Below the target over the last 30 days.' },
};
const TARGETS = [{ v: 99, help: 'about 7 hours down a month' }, { v: 99.5, help: 'about 3.5 hours down a month' },
  { v: 99.9, help: 'about 43 minutes down a month' }, { v: 99.99, help: 'about 4 minutes down a month' }];
const fmtPct = (p: number) => `${p >= 99.995 ? '100' : p.toFixed(p >= 99 ? 2 : 1)}%`;
const fmtDur = (s: number) => (s < 60 ? `${s} s` : s < 3600 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`);
const allowed = (t: number) => fmtDur(Math.round(((100 - t) / 100) * 30 * 86400));

export default function Services({ onShowOnMap }: { onShowOnMap: (id: number) => void }) {
  const q = useQuery({ queryKey: ['netsvc', 'services'], queryFn: () => netsvcApi.services().then((r) => r.data.items), refetchInterval: 60_000 });
  const [editing, setEditing] = useState<NetServiceRow | 'new' | null>(null);
  const items = q.data ?? [];
  const bad = items.filter((s) => s.report.status !== 'ok');
  return (
    <div className="flex flex-col gap-3">
      <header className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="m-0 !text-[15px] font-semibold text-[#0F172A]">Are your business services healthy?</h2>
          <p className="m-0 mt-0.5 max-w-[760px] text-[12.5px] text-[#64748B]">A service, like Email, needs several devices (mail server, domain controller, firewall, switch). If any of them is down, the service is down.
            Availability is measured from network alarms; planned maintenance does not count.</p>
        </div>
        <button type="button" onClick={() => setEditing('new')} style={{ color: '#fff' }}
          className="inline-flex h-9 items-center gap-1.5 rounded-[10px] bg-[#28578F] px-3.5 text-[12.5px] font-semibold hover:bg-[#1F4673]"><Plus size={14} aria-hidden />New service</button>
      </header>
      {items.length > 0 && <p role="status" className="m-0 rounded-[12px] px-4 py-2.5 text-[12.5px]"
        style={{ background: bad.length ? SLA[bad.some((s) => s.report.status === 'breached') ? 'breached' : 'at_risk'].bg : SLA.ok.bg, color: bad.length ? '#7C2D12' : SLA.ok.ink }}>
        {bad.length === 1 ? `${bad[0].name} needs attention.`
          : bad.length ? `${bad.length} of ${items.length} services need attention: ${bad.map((s) => s.name).join(', ')}.`
          : items.length === 1 ? `${items[0].name} is meeting its SLA.` : `All ${items.length} services are meeting their SLA.`}</p>}
      {q.isLoading ? <div className={`rounded-[14px] bg-white p-6 ${CARD_SHADOW}`}><Loading rows={4} /></div>
        : q.isError ? <p role="alert" className="m-0 rounded-[12px] bg-[#FEF2F2] px-4 py-3 text-[13px] text-[#991B1B]">{errText(q.error, 'Could not load the services.')}</p>
        : !items.length ? <div className={`rounded-[14px] bg-white p-6 ${CARD_SHADOW}`}>
            <Empty icon={<Briefcase size={18} />} title="No services yet" body="Create one for each thing the business relies on (Email, ERP, Internet access): pick the devices it needs and the availability you promise. CAIVA tracks it from then on." />
            <div className="mt-3 text-center"><button type="button" onClick={() => setEditing('new')} className="text-[12.5px] font-semibold text-[#28578F] underline">Create the first service</button></div></div>
        : <div className="grid gap-3 lg:grid-cols-2">{items.map((s) => <Card key={s.id} s={s} onEdit={() => setEditing(s)} onMap={() => onShowOnMap(s.id)} />)}</div>}
      {editing && <Wizard initial={editing === 'new' ? null : editing} onClose={() => setEditing(null)} />}
    </div>
  );
}

function Card({ s, onEdit, onMap }: { s: NetServiceRow; onEdit: () => void; onMap: () => void }) {
  const r = s.report, t = SLA[r.status];
  const qc = useQueryClient();
  const del = useMutation({ mutationFn: () => netsvcApi.deleteService(s.id), onSuccess: () => qc.invalidateQueries({ queryKey: ['netsvc'] }) });
  const down = new Set(r.down_now);
  return (
    <section className={`flex flex-col gap-3 rounded-[14px] bg-white p-4 ${CARD_SHADOW}`} aria-label={`${s.name}: ${t.label}`}>
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <h3 className="m-0 truncate !text-[14px] font-semibold text-[#0F172A]" title={s.name}>{s.name}</h3>
          <p className="m-0 truncate text-[11.5px] text-[#64748B]" title={s.description ?? ''}>{s.description || `${s.members.length} device${s.members.length === 1 ? '' : 's'}`}
            {s.hd_service && <> · Help Desk: <Link href="/helpdesk" className="text-[#28578F] underline">{s.hd_service.name}</Link></>}</p>
        </div>
        <span className="inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[11.5px] font-semibold" style={{ background: t.bg, color: t.ink }} title={t.help}>
          <i className="h-1.5 w-1.5 rounded-full" style={{ background: t.c }} />{t.label}</span>
      </div>
      <div className="flex flex-wrap items-end gap-x-6 gap-y-2">
        <div><b className="block text-[30px] leading-none tabular-nums text-[#0F172A]">{fmtPct(r.month.pct)}</b>
          <span className="text-[11.5px] text-[#64748B]">available, last 30 days · target {s.sla_target}%</span></div>
        <dl className="m-0 flex gap-4 text-[11.5px] text-[#64748B]">
          <div><dt>Today</dt><dd className="m-0 font-semibold tabular-nums text-[#0F172A]">{fmtPct(r.day.pct)}</dd></div>
          <div><dt>7 days</dt><dd className="m-0 font-semibold tabular-nums text-[#0F172A]">{fmtPct(r.week.pct)}</dd></div>
          <div><dt>Down (30 d)</dt><dd className="m-0 font-semibold tabular-nums text-[#0F172A]">{fmtDur(r.month.down_seconds)}</dd></div>
          <div><dt>Allowed</dt><dd className="m-0 font-semibold tabular-nums text-[#0F172A]">{allowed(s.sla_target)}</dd></div>
        </dl>
      </div>
      <div>
        <div className="flex h-7 items-end gap-[2px]" role="img" aria-label={`Daily availability for the last 30 days: ${r.daily.filter((d) => d.pct < s.sla_target).length} days below target`}>
          {r.daily.map((d) => { const c = d.pct >= 99.995 ? '#16A34A' : d.pct >= s.sla_target ? '#D97706' : '#DC2626'; return (
            <span key={d.date} className="flex-1 rounded-[2px]" style={{ background: c, height: d.pct >= 99.995 ? '100%' : '70%' }}
              title={`${new Date(d.date).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })}: ${fmtPct(d.pct)}${d.down_seconds ? ` (down ${fmtDur(d.down_seconds)})` : ''}`} />); })}
        </div>
        <p className="m-0 mt-1 flex justify-between text-[10.5px] text-[#94A3B8]"><span>30 days ago</span><span>Green: no downtime · amber: some, within target · red: below target</span><span>Today</span></p>
      </div>
      <ul className="m-0 flex list-none flex-wrap gap-1.5 p-0" aria-label="Devices this service needs">
        {s.members.map((m) => <li key={m.id}><Link href={`/assets/${m.id}`} title={m.ip ?? ''}
          className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11.5px] ${down.has(m.id) ? 'border-[#FCA5A5] bg-[#FEF2F2] text-[#991B1B]' : 'border-[#E2E5EC] text-[#334155] hover:bg-[#F8FAFC]'}`}>
          <i className="h-1.5 w-1.5 rounded-full" style={{ background: down.has(m.id) ? '#DC2626' : '#16A34A' }} />{m.name}{down.has(m.id) && ' (down)'}</Link></li>)}
      </ul>
      <div className="flex flex-wrap items-center gap-2 border-t border-[#EEF1F5] pt-3">
        <button type="button" onClick={onMap} className="inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-[#D7DCE3] px-2.5 text-[12px] font-medium text-[#334155] hover:bg-[#F8FAFC]"><MapIcon size={13} aria-hidden />Show on map</button>
        <button type="button" onClick={onEdit} className="inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-[#D7DCE3] px-2.5 text-[12px] font-medium text-[#334155] hover:bg-[#F8FAFC]"><Pencil size={13} aria-hidden />Edit</button>
        <button type="button" disabled={del.isPending} onClick={() => { if (window.confirm(`Delete the service "${s.name}"? Its availability history is computed from alarms, so nothing else is lost.`)) del.mutate(); }}
          className="ml-auto inline-flex h-8 items-center gap-1.5 rounded-[9px] px-2.5 text-[12px] text-[#991B1B] hover:bg-[#FEF2F2]" aria-label={`Delete ${s.name}`}><Trash2 size={13} aria-hidden />Delete</button>
        {del.isError && <span role="alert" className="w-full text-[12px] text-[#991B1B]">{errText(del.error)}</span>}
      </div>
    </section>);
}

function Wizard({ initial, onClose }: { initial: NetServiceRow | null; onClose: () => void }) {
  const qc = useQueryClient();
  const [step, setStep] = useState(0);
  const [f, setF] = useState<ServiceIn>({ name: initial?.name ?? '', description: initial?.description ?? '', asset_ids: initial?.asset_ids ?? [],
    sla_target: initial?.sla_target ?? 99.9, hd_business_service_id: initial?.hd_service?.id ?? null });
  const [find, setFind] = useState('');
  const map = useQuery({ queryKey: ['network-map'], queryFn: () => networkMapApi.get().then((r) => r.data), staleTime: 60_000 });
  const hd = useQuery({ queryKey: ['netsvc', 'hd'], queryFn: () => netsvcApi.hdServices().then((r) => r.data.items) });
  const devices = useMemo(() => [...(map.data?.nodes ?? []).filter((n) => n.asset_id), ...(map.data?.unplaced ?? []).map((u) => ({ ...u, id: `a${u.asset_id}`, ip: null }))]
    .sort((a, b) => a.name.localeCompare(b.name)), [map.data]);
  const shown = devices.filter((d) => `${d.name} ${d.ip ?? ''} ${d.kind}`.toLowerCase().includes(find.trim().toLowerCase())).slice(0, 200);
  const save = useMutation({
    mutationFn: () => (initial ? netsvcApi.updateService(initial.id, f) : netsvcApi.createService(f)),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ['netsvc'] }); onClose(); },
  });
  const steps = ['Name', 'Devices it needs', 'Availability target'];
  const can = [f.name.trim().length > 0, f.asset_ids.length > 0, f.sla_target >= 50 && f.sla_target <= 100];
  const toggle = (id: number) => setF({ ...f, asset_ids: f.asset_ids.includes(id) ? f.asset_ids.filter((x) => x !== id) : [...f.asset_ids, id] });
  return (
    <div className="fixed inset-0 z-[120] flex justify-end bg-[#0F172A]/30" role="dialog" aria-modal="true" aria-label={initial ? `Edit ${initial.name}` : 'New service'}
      onKeyDown={(e) => e.key === 'Escape' && onClose()}>
      <form className="flex h-full w-full max-w-[520px] flex-col bg-white shadow-xl" onSubmit={(e) => { e.preventDefault(); if (step < 2) setStep(step + 1); else save.mutate(); }}>
        <div className="flex items-center gap-2 border-b border-[#EEF1F5] px-5 py-4">
          <h2 className="m-0 flex-1 !text-[15px] font-semibold text-[#0F172A]">{initial ? `Edit ${initial.name}` : 'New service'}</h2>
          <button type="button" onClick={onClose} aria-label="Close" className="grid h-8 w-8 place-items-center rounded-[8px] text-[#64748B] hover:bg-[#F1F5F9]"><X size={16} /></button>
        </div>
        <ol className="m-0 flex list-none gap-2 border-b border-[#EEF1F5] px-5 py-3 text-[12px]">
          {steps.map((l, i) => <li key={l}><button type="button" disabled={i > step && !can.slice(0, i).every(Boolean)} onClick={() => setStep(i)}
            className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 ${i === step ? 'bg-[#EAF1F9] font-semibold text-[#1E3A5F]' : 'text-[#64748B]'}`} aria-current={i === step ? 'step' : undefined}>
            <span className="grid h-4 w-4 place-items-center rounded-full border text-[10px]" style={{ borderColor: '#94A3B8' }}>{i < step ? <Check size={10} /> : i + 1}</span>{l}</button></li>)}
        </ol>
        <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto px-5 py-4 text-[12.5px]">
          {step === 0 && <>
            <label className="flex flex-col gap-1 font-medium text-[#334155]">What is the service called?
              <input autoFocus value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="e.g. Email" maxLength={200}
                className="h-9 rounded-[9px] border border-[#D7DCE3] px-2.5 font-normal" /></label>
            <label className="flex flex-col gap-1 font-medium text-[#334155]">Short description <span className="font-normal text-[#64748B]">(optional)</span>
              <input value={f.description ?? ''} onChange={(e) => setF({ ...f, description: e.target.value })} placeholder="e.g. Exchange mail for all staff" maxLength={2000}
                className="h-9 rounded-[9px] border border-[#D7DCE3] px-2.5 font-normal" /></label>
            {!!hd.data?.length && <label className="flex flex-col gap-1 font-medium text-[#334155]">Same service in the Help Desk catalogue <span className="font-normal text-[#64748B]">(optional, links the two)</span>
              <select value={f.hd_business_service_id ?? ''} onChange={(e) => setF({ ...f, hd_business_service_id: e.target.value ? Number(e.target.value) : null })}
                className="h-9 rounded-[9px] border border-[#D7DCE3] bg-white px-2 font-normal"><option value="">Not linked</option>
                {hd.data.map((h) => <option key={h.id} value={h.id}>{h.name} ({h.code})</option>)}</select></label>}
          </>}
          {step === 1 && <>
            <p className="m-0 text-[#475569]">Tick every device the service cannot work without. {f.asset_ids.length} selected.</p>
            <label className="relative flex items-center"><Search size={14} className="pointer-events-none absolute left-2.5 text-[#94A3B8]" aria-hidden />
              <input value={find} onChange={(e) => setFind(e.target.value)} placeholder="Find a device by name or IP" aria-label="Find a device"
                className="h-9 w-full rounded-[9px] border border-[#D7DCE3] pl-8 pr-2.5" /></label>
            {map.isLoading ? <Loading rows={4} /> : <ul className="m-0 flex list-none flex-col gap-0.5 p-0">
              {shown.map((d) => <li key={d.asset_id}><label className="flex cursor-pointer items-center gap-2 rounded-[8px] px-2 py-1.5 hover:bg-[#F8FAFC]">
                <input type="checkbox" checked={f.asset_ids.includes(d.asset_id!)} onChange={() => toggle(d.asset_id!)} />
                <span className="min-w-0 flex-1 truncate text-[#0F172A]" title={d.name}>{d.name}</span>
                <span className="shrink-0 text-[11px] capitalize text-[#64748B]">{d.kind}{d.ip ? ` · ${d.ip}` : ''}</span></label></li>)}
              {!shown.length && <li className="px-2 py-2 text-[#64748B]">No device matches.</li>}</ul>}
          </>}
          {step === 2 && <>
            <p className="m-0 text-[#475569]">How available should {f.name || 'the service'} be over 30 days? Below this, CAIVA raises an &quot;SLA breached&quot; alarm.</p>
            <div className="flex flex-col gap-1.5" role="radiogroup" aria-label="Availability target">
              {TARGETS.map((t) => <label key={t.v} className={`flex cursor-pointer items-center gap-2 rounded-[10px] border px-3 py-2 ${f.sla_target === t.v ? 'border-[#28578F] bg-[#EAF1F9]' : 'border-[#E2E5EC]'}`}>
                <input type="radio" name="sla" checked={f.sla_target === t.v} onChange={() => setF({ ...f, sla_target: t.v })} />
                <b className="w-14 tabular-nums">{t.v}%</b><span className="text-[#64748B]">{t.help}</span></label>)}
            </div>
            <label className="flex items-center gap-2 text-[#334155]">Other target
              <input type="number" min={50} max={100} step={0.01} value={f.sla_target} onChange={(e) => setF({ ...f, sla_target: Number(e.target.value) })}
                className="h-9 w-24 rounded-[9px] border border-[#D7DCE3] px-2.5" />% <span className="text-[#64748B]">= up to {allowed(f.sla_target)} down a month</span></label>
          </>}
          {save.isError && <p role="alert" className="m-0 rounded-[10px] bg-[#FEF2F2] px-3 py-2 text-[#991B1B]">{errText(save.error, 'Could not save the service.')}</p>}
        </div>
        <div className="flex items-center gap-2 border-t border-[#EEF1F5] px-5 py-3">
          {step > 0 && <button type="button" onClick={() => setStep(step - 1)} className="h-9 rounded-[10px] border border-[#D7DCE3] px-3 text-[12.5px] font-medium text-[#334155]">Back</button>}
          <button type="submit" disabled={!can[step] || save.isPending} style={{ color: '#fff' }}
            className="ml-auto h-9 rounded-[10px] bg-[#28578F] px-4 text-[12.5px] font-semibold hover:bg-[#1F4673] disabled:opacity-60">
            {step < 2 ? 'Next' : save.isPending ? 'Saving…' : initial ? 'Save changes' : 'Create service'}</button>
        </div>
      </form>
    </div>);
}

/** Map toolbar: pick a service to highlight its devices and the paths between them. */
export function ServiceFilter({ value, onChange }: { value: number | null; onChange: (id: number | null) => void }) {
  const q = useQuery({ queryKey: ['netsvc', 'services'], queryFn: () => netsvcApi.services().then((r) => r.data.items), staleTime: 60_000 });
  if (!q.data?.length) return null;
  return (<label className="inline-flex items-center gap-1.5 text-[12px] text-[#334155]">Service
    <select value={value ?? ''} onChange={(e) => onChange(e.target.value ? Number(e.target.value) : null)} aria-label="Highlight a service on the map"
      className="h-8 max-w-[180px] rounded-[8px] border border-[#D7DCE3] bg-white px-2 text-[12px]">
      <option value="">None</option>{q.data.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>);
}

export function useServiceHighlight(id: number | null, onClear: () => void): MapHighlight | null {
  const svc = useQuery({ queryKey: ['netsvc', 'services'], queryFn: () => netsvcApi.services().then((r) => r.data.items), staleTime: 60_000, enabled: id != null });
  const m = useQuery({ queryKey: ['netsvc', 'map', id], queryFn: () => netsvcApi.serviceMap(id!).then((r) => r.data), enabled: id != null });
  if (id == null || !m.data) return null;
  const name = svc.data?.find((s) => s.id === id)?.name ?? 'Service';
  return { label: `${name}: the devices it needs and the links between them${m.data.missing ? ` (${m.data.missing} not on the map)` : ''}`,
    nodes: m.data.nodes, edges: m.data.edges, onClear };
}
