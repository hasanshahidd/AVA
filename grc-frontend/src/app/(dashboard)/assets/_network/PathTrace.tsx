'use client';

/** Path trace: "How does traffic get from A to B?" Pick two devices (or type IP addresses), see every hop with its
 * ports, link load and warnings, and the path drawn on the map. Says plainly when part of the path is a guess. */
import { useEffect, useId, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { useQuery } from '@tanstack/react-query';
import { AlertTriangle, ArrowDownUp, Check, ChevronDown, CircleCheck, Route, Search, Unplug, X } from 'lucide-react';
import { netflowApi, type MapHighlight, type Trace } from '@/lib/netflowApi';
import { networkMapApi } from '@/lib/networkMapApi';
import { fmtBps, type NetAlarm } from '@/lib/netmonApi';
import { CARD_SHADOW, Empty, Loading } from '../../dashboard/_components/kit';
import { SevPill } from './Alarms';
import NetworkMapPanel from './NetworkMap';

const errText = (e: unknown) => { const d = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail; return typeof d === 'string' ? d : 'Could not trace the path. Try again.'; };
const EVIDENCE: Record<string, string> = { measured: 'Measured (read from the devices)', declared: 'Recorded by a person', inferred: 'Guessed from IP addresses' };

export default function PathTrace({ alarms, onAlarms }: { alarms: NetAlarm[]; onAlarms?: () => void }) {
  const map = useQuery({ queryKey: ['network-map'], queryFn: () => networkMapApi.get().then((r) => r.data), staleTime: 60_000 });
  const options = useMemo<Opt[]>(() => (map.data?.nodes ?? []).filter((n) => n.kind !== 'subnet')
    .map((n) => ({ id: n.asset_id ? String(n.asset_id) : n.id, name: n.name, ip: n.ip ?? undefined, kind: n.kind, label: n.ip ? `${n.name} (${n.ip})` : n.name }))
    .sort((a, b) => (RANK[a.kind] ?? 9) - (RANK[b.kind] ?? 9) || a.name.localeCompare(b.name)), [map.data]);
  const sp = useSearchParams();                                        // ?from=&to=: the assistant's "show the path" link
  const linkFrom = sp?.get('from') ?? '', linkTo = sp?.get('to') ?? '';
  const [from, setFrom] = useState(linkFrom);
  const [to, setTo] = useState(linkTo);
  const [asked, setAsked] = useState<[string, string] | null>(linkFrom && linkTo ? [linkFrom, linkTo] : null);
  useEffect(() => { if (linkFrom && linkTo) { setFrom(linkFrom); setTo(linkTo); setAsked([linkFrom, linkTo]); } }, [linkFrom, linkTo]);
  const id = (text: string) => options.find((o) => o.label === text.trim())?.id ?? text.trim();
  const q = useQuery({ queryKey: ['netflow', 'trace', asked], enabled: !!asked, queryFn: () => netflowApi.trace(asked![0], asked![1]).then((r) => r.data) });
  const [shown, setShown] = useState(true);
  const t = q.data;
  const highlight: MapHighlight | null = t?.found && shown ? {
    label: `Path from ${t.hops[0]?.name} to ${t.hops[t.hops.length - 1]?.name}: ${t.hops.length} device${t.hops.length === 1 ? '' : 's'}`,
    nodes: t.hops.map((h) => h.id), edges: t.links.map((l) => [l.source, l.target] as [string, string]), onClear: () => setShown(false),
  } : null;
  // the same two ends again = trace again: load, link state and alarms change from minute to minute
  const same = !!from.trim() && id(from) === id(to);
  const go = () => {
    if (!from.trim() || !to.trim() || same) return;
    const next: [string, string] = [id(from), id(to)];
    setShown(true);
    if (asked && asked[0] === next[0] && asked[1] === next[1]) void q.refetch(); else setAsked(next);
  };

  return (
    <div className="flex flex-col gap-3">
      <header>
        <h2 className="m-0 !text-[15px] font-semibold text-[#0F172A]">How does traffic get from A to B?</h2>
        <p className="m-0 mt-0.5 text-[12.5px] text-[#64748B]">Pick two devices or type IP addresses. CAIVA follows the links on the network map and shows every device on the way, its ports, how busy each link is and any alarms.</p>
      </header>
      <form className={`flex flex-wrap items-end gap-3 rounded-[14px] bg-white px-4 py-3 ${CARD_SHADOW}`} onSubmit={(e) => { e.preventDefault(); go(); }}>
        <Combo label="From" value={from} set={setFrom} options={options} loading={map.isLoading} />
        <button type="button" onClick={() => { setFrom(to); setTo(from); }} aria-label="Swap From and To"
          className="mb-0.5 grid h-8 w-8 place-items-center rounded-[8px] text-[#64748B] hover:bg-[#F1F5F9]"><ArrowDownUp size={15} className="rotate-90" /></button>
        <Combo label="To" value={to} set={setTo} options={options} loading={map.isLoading} />
        <button type="submit" disabled={!from.trim() || !to.trim() || same || q.isFetching} style={{ color: '#fff' }}
          className="ml-auto inline-flex h-9 items-center gap-1.5 rounded-[10px] bg-[#28578F] px-3.5 text-[12.5px] font-semibold hover:bg-[#1F4673] disabled:opacity-60">
          <Route size={14} aria-hidden />{q.isFetching ? 'Tracing…' : 'Trace path'}</button>
        {same && <p role="status" className="m-0 w-full text-[12px] text-[#92400E]">From and To are the same device. Pick two different devices.</p>}
      </form>

      {!asked ? <div className={`rounded-[14px] bg-white p-6 ${CARD_SHADOW}`}>
          <Empty icon={<Route size={18} />} title="Pick two devices to see the path" body="For example a PC and the firewall, or a server and an Internet address. The path is then drawn on the network map." /></div>
        : q.isLoading ? <div className={`rounded-[14px] bg-white p-6 ${CARD_SHADOW}`}><Loading rows={4} note="Following the links…" /></div>
        : q.isError ? <p role="alert" className="m-0 rounded-[12px] bg-[#FEF2F2] px-4 py-3 text-[13px] text-[#991B1B]">{errText(q.error)}</p>
        : t && !t.found ? <div className={`rounded-[14px] bg-white p-6 ${CARD_SHADOW}`}>
            <Empty icon={<Unplug size={18} />} title="No path found" body={t.notes.join(' ') || 'These two are not connected on the network map.'} /></div>
        : t && <Result t={t} />}

      {t?.found && !q.isError && <section aria-label="Path on the network map" className="flex flex-col gap-2">
        <h3 className="m-0 !text-[13.5px] font-semibold text-[#0F172A]">On the network map</h3>
        <NetworkMapPanel alarms={alarms} onAlarms={onAlarms} highlight={highlight} compact /></section>}
    </div>
  );
}

type Opt = { id: string; name: string; ip?: string; kind: string; label: string };
const RANK: Record<string, number> = { internet: 0, firewall: 1, router: 2, switch: 3, server: 4 };

/** Searchable device picker: type a name or IP, arrows + Enter to pick; anything typed that is not in the list
 * (an IP address outside the inventory, say) is traced as typed. */
function Combo({ label, value, set, options, loading }: { label: string; value: string; set: (v: string) => void; options: Opt[]; loading: boolean }) {
  const [open, setOpen] = useState(false);
  const [act, setAct] = useState(0);
  const list = useRef<HTMLUListElement>(null);
  const lid = useId();
  const picked = options.find((o) => o.label === value.trim());
  const qq = picked ? '' : value.trim().toLowerCase();
  const hits = useMemo(() => (qq ? options.filter((o) => `${o.name} ${o.ip ?? ''} ${o.kind}`.toLowerCase().includes(qq)) : options).slice(0, 100), [options, qq]);
  const pick = (o: Opt) => { set(o.label); setOpen(false); };
  const move = (d: number) => {
    const n = Math.max(0, Math.min(hits.length - 1, act + d));
    setAct(n); setOpen(true);
    list.current?.children[n]?.scrollIntoView({ block: 'nearest' });
  };
  return (
    <div className="relative flex min-w-[240px] flex-1 flex-col gap-1 md:max-w-[360px]">
      <label htmlFor={`${lid}-in`} className="text-[12px] font-medium text-[#334155]">{label}</label>
      <div className="relative flex items-center">
        <Search size={14} className="pointer-events-none absolute left-2.5 text-[#94A3B8]" aria-hidden />
        <input id={`${lid}-in`} role="combobox" aria-expanded={open} aria-controls={`${lid}-list`} aria-autocomplete="list" autoComplete="off"
          aria-activedescendant={open && hits[act] ? `${lid}-${act}` : undefined}
          value={value} placeholder="Device name or IP address"
          onChange={(e) => { set(e.target.value); setAct(0); setOpen(true); }}
          onFocus={() => setOpen(true)} onClick={() => setOpen(true)} onBlur={() => setOpen(false)}
          onKeyDown={(e) => {
            if (e.key === 'ArrowDown') { e.preventDefault(); move(open ? 1 : 0); }
            else if (e.key === 'ArrowUp') { e.preventDefault(); move(-1); }
            else if (e.key === 'Enter' && open && hits[act] && !picked) { e.preventDefault(); pick(hits[act]); }
            else if (e.key === 'Escape') setOpen(false);
          }}
          className="h-9 w-full rounded-[10px] border border-[#D7DCE3] bg-white pl-8 pr-14 text-[12.5px] outline-none focus:border-[#28578F] focus:ring-2 focus:ring-[#28578F]/15" />
        {value && <button type="button" tabIndex={-1} aria-label={`Clear ${label}`} onMouseDown={(e) => e.preventDefault()} onClick={() => { set(''); setOpen(true); }}
          className="absolute right-7 grid h-6 w-6 place-items-center rounded-[6px] text-[#94A3B8] hover:text-[#334155]"><X size={13} /></button>}
        <ChevronDown size={14} className="pointer-events-none absolute right-2.5 text-[#94A3B8]" aria-hidden />
      </div>
      {open && (
        <div className="absolute left-0 right-0 top-full z-30 mt-1 overflow-hidden rounded-[12px] border border-[#E2E8F0] bg-white shadow-[0_12px_32px_rgba(15,23,42,0.14)]"
          onMouseDown={(e) => e.preventDefault()}>
          {loading ? <p className="m-0 px-3 py-2.5 text-[12px] text-[#64748B]">Loading devices…</p>
            : !hits.length ? <p className="m-0 px-3 py-2.5 text-[12px] text-[#64748B]">{qq ? <>No device matches. Press <b>Trace path</b> to trace <b className="text-[#0F172A]">{value.trim()}</b> as typed.</> : 'No devices on the network map yet.'}</p>
            : <ul ref={list} id={`${lid}-list`} role="listbox" aria-label={`${label} device`} className="m-0 max-h-[280px] list-none overflow-y-auto p-1">
                {hits.map((o, i) => (
                  <li key={o.id} id={`${lid}-${i}`} role="option" aria-selected={picked?.id === o.id} onMouseEnter={() => setAct(i)} onClick={() => pick(o)}
                    className={`flex cursor-pointer items-center gap-2 rounded-[8px] px-2.5 py-1.5 text-[12.5px] ${i === act ? 'bg-[#EEF4FB]' : ''}`}>
                    <span className="min-w-0 flex-1 truncate font-medium text-[#0F172A]" title={o.name}>{o.name}</span>
                    {o.ip && <span className="shrink-0 font-mono text-[11.5px] text-[#64748B]">{o.ip}</span>}
                    <span className="w-[64px] shrink-0 text-right text-[11px] capitalize text-[#94A3B8]">{o.kind}</span>
                    {picked?.id === o.id ? <Check size={13} className="shrink-0 text-[#28578F]" aria-hidden /> : <span className="w-[13px] shrink-0" />}
                  </li>))}
              </ul>}
          {hits.length === 100 && <p className="m-0 border-t border-[#EEF1F5] px-3 py-1.5 text-[11px] text-[#94A3B8]">Showing the first 100. Type more to narrow down.</p>}
        </div>)}
    </div>);
}

function Result({ t }: { t: Trace }) {
  const tone = t.broken ? { c: '#DC2626', bg: '#FEF2F2', ink: '#991B1B', icon: Unplug, text: 'The path is broken: a link on it is down.' }
    : t.hops.some((h) => h.alarms.length) || t.links.some((l) => (l.load?.util ?? 0) >= 80)
      ? { c: '#D97706', bg: '#FEF7E6', ink: '#92400E', icon: AlertTriangle, text: 'The path works, but something on it needs attention.' }
      : { c: '#16A34A', bg: '#EAF7EE', ink: '#166534', icon: CircleCheck, text: 'The path is up and no device on it has an alarm.' };
  const Icon = tone.icon;
  return (
    <section className={`rounded-[14px] bg-white p-4 ${CARD_SHADOW}`} aria-label="Path">
      <p className="m-0 flex items-center gap-2 rounded-[10px] px-3 py-2 text-[12.5px] font-semibold" style={{ background: tone.bg, color: tone.ink }}>
        <Icon size={15} aria-hidden />{tone.text}<span className="ml-auto font-normal">{t.hops.length} device{t.hops.length === 1 ? '' : 's'} · {t.links.length} link{t.links.length === 1 ? '' : 's'}</span></p>
      {t.inferred && <p className="m-0 mt-2 rounded-[10px] bg-[#EEF4FB] px-3 py-2 text-[12px] text-[#1E3A5F]"><b>Part of this path is a guess.</b> Dashed links were worked out from IP addresses, not read from the devices, so the real cabling may differ.</p>}
      <ol className="m-0 mt-3 flex list-none flex-col p-0">
        {t.hops.map((h, i) => {
          const l = t.links[i];
          return (
            <li key={h.id} className="relative pl-7">
              <span className="absolute left-[7px] top-[6px] h-3 w-3 rounded-full border-2 bg-white" style={{ borderColor: h.alarms.length ? '#EA580C' : '#28578F' }} aria-hidden />
              {l && <span className="absolute bottom-0 left-[12px] top-[20px] w-0.5" aria-hidden
                style={{ background: l.down ? '#DC2626' : l.kind === 'measured' ? '#28578F' : 'repeating-linear-gradient(#A3AEBE 0 4px, transparent 4px 8px)' }} />}
              <div className="flex flex-wrap items-baseline gap-x-2">
                {h.asset_id ? <Link href={`/assets/${h.asset_id}`} className="text-[13px] font-semibold text-[#0F172A] hover:text-[#28578F] hover:underline">{h.name}</Link>
                  : <b className="text-[13px] text-[#0F172A]">{h.name}</b>}
                <span className="text-[11.5px] capitalize text-[#64748B]">{h.kind}{h.ip ? ` · ${h.ip}` : ''}</span>
                {(h.in_port || h.out_port) && <span className="text-[11.5px] text-[#475569]">{h.in_port && <>in <b>{h.in_port}</b></>}{h.in_port && h.out_port && ' · '}{h.out_port && <>out <b>{h.out_port}</b></>}</span>}
              </div>
              {h.alarms.map((a) => <p key={a.id} className="m-0 mt-1 flex items-center gap-2 text-[12px] text-[#334155]"><SevPill s={a.severity as 'critical'} />{a.title}</p>)}
              {l ? <p className="m-0 mb-1 mt-1.5 pb-3 text-[11.5px] text-[#64748B]">
                {l.down ? <b className="text-[#991B1B]">Link down</b> : l.load?.util != null ? <><b className={l.load.util >= 80 ? 'text-[#991B1B]' : l.load.util >= 50 ? 'text-[#92400E]' : 'text-[#166534]'}>{Math.round(l.load.util)}% busy</b> · in {fmtBps(l.load.in_bps)} · out {fmtBps(l.load.out_bps)}</> : 'No recent load reading for this link'}
                {' · '}{EVIDENCE[l.kind] ?? l.kind}</p> : null}
            </li>);
        })}
      </ol>
      {t.notes.length > 0 && <ul className="m-0 mt-1 flex list-disc flex-col gap-1 pl-5 text-[12px] text-[#475569]">{t.notes.map((n) => <li key={n}>{n}</li>)}</ul>}
    </section>);
}
