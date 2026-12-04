'use client';

/** Maintenance windows: planned work during which alarms are recorded but nobody is notified. */
import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { CalendarClock, Plus, Wrench, X } from 'lucide-react';
import { netmonApi, type MaintWindow } from '@/lib/netmonApi';
import { networkMapApi } from '@/lib/networkMapApi';
import { CARD_SHADOW, Empty, Loading } from '../../dashboard/_components/kit';

const errText = (e: unknown) => (e as { response?: { data?: { detail?: string | { msg: string }[] } } })?.response?.data?.detail;
const msg = (e: unknown) => { const d = errText(e); return typeof d === 'string' ? d : Array.isArray(d) ? d.map((x) => x.msg).join('; ') : 'Request failed'; };
const STATE = { active: { label: 'Running now', c: '#166534', bg: '#EAF7EE' }, planned: { label: 'Planned', c: '#1E3A5F', bg: '#EEF4FB' }, ended: { label: 'Ended', c: '#475569', bg: '#F1F5F9' } };
const local = (d: Date) => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);

export default function Maintenance() {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ['netmon', 'maintenance'], queryFn: () => netmonApi.maintenance().then((r) => r.data), refetchInterval: 60_000 });
  const [adding, setAdding] = useState(false);
  const end = useMutation({ mutationFn: (id: number) => netmonApi.endWindow(id), onSuccess: () => qc.invalidateQueries({ queryKey: ['netmon'] }) });
  const items = list.data?.items ?? [];
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <p className="m-0 min-w-0 flex-1 text-[12.5px] text-[#64748B]">Planned work (firmware upgrades, cabling, reboots): alarms of the devices in the window are still recorded, but no email, chat or in-app notification is sent.</p>
        {!adding && <button type="button" onClick={() => setAdding(true)} style={{ color: '#fff' }}
          className="inline-flex h-9 items-center gap-1.5 rounded-[10px] bg-[#28578F] px-3.5 text-[12.5px] font-semibold hover:bg-[#1F4673]"><Plus size={14} />Plan maintenance</button>}
      </div>
      {adding && <NewWindow onDone={() => { setAdding(false); qc.invalidateQueries({ queryKey: ['netmon'] }); }} onCancel={() => setAdding(false)} />}
      <section className={`overflow-hidden rounded-[14px] bg-white ${CARD_SHADOW}`}>
        {list.isLoading ? <div className="p-6"><Loading rows={3} /></div>
          : !items.length ? <div className="p-6"><Empty icon={<CalendarClock size={18} />} title="No maintenance windows" body="Plan one before working on the network so the on-call team is not paged for expected outages." /></div>
          : <ul className="m-0 list-none divide-y divide-[#EEF1F5] p-0">{items.map((w) => <WindowRow key={w.id} w={w} onEnd={() => end.mutate(w.id)} busy={end.isPending} />)}</ul>}
      </section>
    </div>
  );
}

function WindowRow({ w, onEnd, busy }: { w: MaintWindow; onEnd: () => void; busy: boolean }) {
  const t = STATE[w.state];
  return (
    <li className="flex flex-wrap items-start gap-3 px-4 py-3">
      <span className="grid h-9 w-9 shrink-0 place-items-center rounded-[10px] bg-[#F1F5F9] text-[#475569]"><Wrench size={16} aria-hidden /></span>
      <div className="min-w-0 flex-1">
        <b className="text-[13px] text-[#0F172A]">{w.name}</b>
        <span className="ml-2 rounded-full px-2 py-0.5 text-[11px] font-semibold" style={{ background: t.bg, color: t.c }}>{t.label}</span>
        <p className="m-0 text-[12px] text-[#475569]">{new Date(w.starts_at).toLocaleString()} → {new Date(w.ends_at).toLocaleString()}</p>
        <p className="m-0 text-[12px] text-[#64748B]">{w.asset_ids.length ? `Devices: ${w.assets.map((a) => a.name).join(', ')}` : 'The whole network'}{w.reason ? ` · ${w.reason}` : ''}{w.created_by ? ` · by ${w.created_by}` : ''}</p>
      </div>
      {w.state !== 'ended' && <button type="button" onClick={onEnd} disabled={busy}
        className="inline-flex h-8 items-center gap-1 rounded-[9px] border border-[#D7DCE3] bg-white px-2.5 text-[12px] font-medium text-[#334155] hover:bg-[#F8FAFC] disabled:opacity-50">
        <X size={13} />{w.state === 'planned' ? 'Cancel' : 'End now'}</button>}
    </li>
  );
}

function NewWindow({ onDone, onCancel }: { onDone: () => void; onCancel: () => void }) {
  const map = useQuery({ queryKey: ['network-map'], queryFn: () => networkMapApi.get().then((r) => r.data), staleTime: 60_000 });
  const now = new Date();
  const [name, setName] = useState('');
  const [reason, setReason] = useState('');
  const [starts, setStarts] = useState(local(now));
  const [ends, setEnds] = useState(local(new Date(now.getTime() + 2 * 3600_000)));
  const [whole, setWhole] = useState(false);
  const [picked, setPicked] = useState<number[]>([]);
  const [find, setFind] = useState('');
  const devices = useMemo(() => (map.data?.nodes ?? []).filter((n) => n.asset_id).sort((a, b) =>
    Number(!['firewall', 'router', 'switch'].includes(a.kind)) - Number(!['firewall', 'router', 'switch'].includes(b.kind)) || a.name.localeCompare(b.name)), [map.data]);
  const shown = devices.filter((d) => !find || `${d.name} ${d.ip ?? ''}`.toLowerCase().includes(find.toLowerCase())).slice(0, 200);
  const save = useMutation({
    mutationFn: () => netmonApi.createWindow({ name: name.trim(), reason: reason.trim() || undefined, asset_ids: whole ? [] : picked,
      starts_at: new Date(starts).toISOString(), ends_at: new Date(ends).toISOString() }),
    onSuccess: onDone,
  });
  const ok = name.trim() && starts && ends && (whole || picked.length > 0);
  return (
    <form className={`flex flex-col gap-3 rounded-[14px] bg-white p-4 ${CARD_SHADOW}`} onSubmit={(e) => { e.preventDefault(); if (ok) save.mutate(); }}>
      <h2 className="m-0 !text-[14px] font-semibold text-[#0F172A]">Plan maintenance</h2>
      <div className="grid gap-3 md:grid-cols-2">
        <label className="flex flex-col gap-1 text-[12px] font-medium text-[#334155]">Name
          <input required value={name} onChange={(e) => setName(e.target.value)} maxLength={200} placeholder="Core switch firmware upgrade"
            className="h-9 rounded-[9px] border border-[#D7DCE3] px-2.5 text-[12.5px] font-normal" /></label>
        <label className="flex flex-col gap-1 text-[12px] font-medium text-[#334155]">Reason (optional)
          <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={2000} placeholder="Change CHG-1042"
            className="h-9 rounded-[9px] border border-[#D7DCE3] px-2.5 text-[12.5px] font-normal" /></label>
        <label className="flex flex-col gap-1 text-[12px] font-medium text-[#334155]">Starts
          <input type="datetime-local" required value={starts} onChange={(e) => setStarts(e.target.value)} className="h-9 rounded-[9px] border border-[#D7DCE3] px-2.5 text-[12.5px] font-normal" /></label>
        <label className="flex flex-col gap-1 text-[12px] font-medium text-[#334155]">Ends
          <input type="datetime-local" required value={ends} onChange={(e) => setEnds(e.target.value)} className="h-9 rounded-[9px] border border-[#D7DCE3] px-2.5 text-[12.5px] font-normal" /></label>
      </div>
      <fieldset className="m-0 flex flex-col gap-2 border-0 p-0">
        <legend className="mb-1 text-[12px] font-medium text-[#334155]">Devices</legend>
        <label className="inline-flex items-center gap-2 text-[12.5px]"><input type="checkbox" checked={whole} onChange={(e) => setWhole(e.target.checked)} />The whole network</label>
        {!whole && <>
          <input value={find} onChange={(e) => setFind(e.target.value)} placeholder="Find a device" aria-label="Find a device"
            className="h-8 rounded-[9px] border border-[#D7DCE3] px-2.5 text-[12px] md:max-w-[320px]" />
          <div className="max-h-[200px] overflow-auto rounded-[10px] border border-[#EEF1F5] p-1">
            {map.isLoading ? <Loading rows={2} /> : shown.map((d) => (
              <label key={d.id} className="flex items-center gap-2 rounded-[7px] px-2 py-1 text-[12px] hover:bg-[#F8FAFC]">
                <input type="checkbox" checked={picked.includes(d.asset_id!)} onChange={(e) => setPicked((p) => e.target.checked ? [...p, d.asset_id!] : p.filter((x) => x !== d.asset_id))} />
                <span className="text-[#0F172A]">{d.name}</span><span className="text-[#94A3B8]">{d.ip ?? ''} · {d.kind}</span></label>))}
          </div>
          <span className="text-[11.5px] text-[#64748B]">{picked.length} selected. Devices behind a selected switch are covered too: their alarms become symptoms of it.</span>
        </>}
      </fieldset>
      {save.isError && <p role="alert" className="m-0 rounded-[8px] bg-[#FEF2F2] px-2.5 py-1.5 text-[12px] text-[#991B1B]">{msg(save.error)}</p>}
      <div className="flex gap-2">
        <button type="submit" disabled={!ok || save.isPending} style={{ color: '#fff' }} className="inline-flex h-9 items-center rounded-[10px] bg-[#28578F] px-3.5 text-[12.5px] font-semibold disabled:opacity-50">Save window</button>
        <button type="button" onClick={onCancel} className="inline-flex h-9 items-center rounded-[10px] border border-[#D7DCE3] bg-white px-3.5 text-[12.5px] font-medium text-[#334155]">Cancel</button>
      </div>
    </form>
  );
}
