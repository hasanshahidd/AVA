'use client';
import Link from 'next/link';

/*
 * Telemetry card kit for the asset Overview toggle pages (_overview-design.tsx):
 * atoms (Card / Row / Pill / Bar), the generic section-card renderer every
 * uncurated collector section falls back to, and the curated host cards
 * (Hardware / Software / Security). Curated cards always end with <Rest>, which
 * renders any field of the section they did not place explicitly — so a collector
 * adding a field can never make it silently disappear.
 */

import React, { useContext, useEffect, useMemo, useState } from 'react';
import { toItems, blocksFor, isLinux } from './_overview-map';
import { CardSlot, ListBar, ListEmpty, SortBtn, useListSearch, type ListDef } from '@/lib/interactive/cardSearch';
import { useUrlFilters } from '@/lib/interactive/useUrlFilters';
import { useUrlSmartSearch } from '@/components/interactive/SmartSearch';
import { Mark, matches } from '@/lib/interactive/mark';
import { AiBadge } from '../_ai/AiAssetPanel';
import { AnimatedModal } from '@/components/ui/AnimatedModal';
import { windowsPatchRows, updateHistoryRows, isFullPatchList, linuxPendingRows, catalogUrl } from './_patches-model';
import { PatchDetail, PatchName } from './_patch-detail';
import { isObj, has, sec, dataOf, list, MEM_TYPE, nicStatus, nicName, isWanMiniport, isRunning, serviceRows, telemetryRows, distinctFindings, mentionCounts, swCatLabel, swCategoryOf, jumpInAsset, LISTS, Hl, Spec, AssetQ, type SpecRef } from './_card-defs';

export { isObj, sec, dataOf };

/* eslint-disable @typescript-eslint/no-explicit-any */

const LAYOUT: Record<string, 'half' | 'full'> = { 'Network Adapters': 'full', 'Local Users': 'full', 'Local Groups': 'full', Services: 'full', Shares: 'full' };

export const MONO = "font-['IBM_Plex_Mono',ui-monospace,monospace]";
const SHADOW = 'shadow-[0_1px_2px_rgba(16,24,40,0.04)]';
export const CARD = `bg-white border border-[#e8ecee] rounded-xl overflow-hidden ${SHADOW}`;
export const TONE: Record<string, string> = { ok: '#014A81', warn: '#9a6410', bad: '#b23a3a', muted: '#8a95a1' };
const TH = 'text-left sticky top-0 bg-[#fafbfc] text-[#3a4653] font-bold text-[10px] tracking-[0.04em] uppercase px-3 py-2 border-b border-[#e8ecee]';
const TD = 'px-3 py-2 border-b border-[#f0f3f5] align-top';

const num = (v: any) => (typeof v === 'number' ? v.toLocaleString() : v);
const day = (s: any) => (s ? String(s).slice(0, 10) : '—');
const stamp = (s: any) => (s ? String(s).replace('T', ' ').slice(0, 16) : '—');
const words = (s: any) => String(s ?? '').replace(/([a-z])([A-Z])/g, '$1 $2');
const omit = (o: any, keys: string[]) => Object.fromEntries(Object.entries(o || {}).filter(([k]) => !keys.includes(k)));

/* ── atoms ─────────────────────────────────────────────────────────────── */

/** Ring + scroll-into-view when the asset-wide search (or a spec menu) last jumped to this list. */
export function useCardFocus(key?: string) {
  const a = useUrlFilters('a');
  const on = !!key && a.text('card') === key;
  useEffect(() => { if (on) document.querySelector(`[data-card="${key}"]`)?.scrollIntoView({ block: 'center', behavior: 'smooth' }); }, [on, key]);
  return on ? ' ring-2 ring-[#005B96]/45' : '';
}

export function Card({ title, meta, warn, span, children, className = '', card }: { title: React.ReactNode; meta?: React.ReactNode; warn?: boolean; span?: 2 | 3; children: React.ReactNode; className?: string; /** list key (LISTS) this card holds */ card?: string }) {
  const cls = (warn ? 'bg-[#fffaf0] border border-[#f0d9a8] rounded-xl overflow-hidden ' + SHADOW : CARD) + useCardFocus(card);
  const [slot, setSlot] = useState<HTMLElement | null>(null);   // the card's list bar folds to an icon here
  return (
    <section data-card={card} className={cls + (span === 2 ? ' lg:col-span-2' : span === 3 ? ' lg:col-span-3' : '') + ' flex flex-col ' + className}>
      <div className="flex items-center justify-between gap-3 px-3.5 pt-2.5 pb-1.5">
        <h4 className="text-[13px] font-bold text-[#0f1f2b] m-0">{title}</h4>
        <span className="flex items-center gap-1.5 min-w-0">
          {meta != null && <span className={'text-[10.5px] whitespace-nowrap ' + (warn ? 'font-semibold text-[#b45309]' : 'text-[#8a95a1]')}>{meta}</span>}
          <span ref={setSlot} className="flex items-center empty:hidden" />
        </span>
      </div>
      <div className="px-3.5 pb-3 flex-1 min-w-0"><CardSlot.Provider value={slot}>{children}</CardSlot.Provider></div>
    </section>
  );
}

export function Row({ label, value, mono, tone, title, emptyText = 'not collected', spec }: { label: React.ReactNode; value: any; mono?: boolean; tone?: string; title?: string; emptyText?: string; /** makes the value a control: relate it to other assets and findings */ spec?: SpecRef }) {
  const empty = !has(value) || value === '—';
  const long = typeof value === 'string' && value.length > 30;   // long values wrap across both columns, never clipped
  // while the asset / telemetry-page search has text, rows that match are highlighted and the others step back
  const aq = useContext(AssetQ).trim();
  const text = typeof value === 'string' || typeof value === 'number';
  const hit = !!aq && !empty && matches(aq, text ? value : spec?.value, typeof label === 'string' ? label : '');
  return (
    <div data-hit={hit || undefined} className={'flex items-baseline justify-between gap-3 py-[3px] min-w-0' + (long ? ' sm:col-span-2' : '') + (aq && !hit ? ' opacity-40' : '')}>
      <span className="text-[11.5px] text-[#6b7787] whitespace-nowrap">{label}</span>
      <span title={title || (typeof value === 'string' ? value : undefined)}
        className={(mono && !empty ? MONO + ' text-[11.5px]' : 'text-[12px]') + ' text-right min-w-0 ' + (long ? 'break-words' : 'truncate')}
        style={{ color: empty ? '#aeb8c2' : TONE[tone || ''] || '#0f1f2b', fontStyle: empty ? 'italic' : undefined }}>
        {empty ? emptyText : spec ? <Spec spec={spec}><Hl>{value}</Hl></Spec> : <Hl>{value}</Hl>}
      </span>
    </div>
  );
}

function Pill({ on, children, warn }: { on: boolean; children: React.ReactNode; warn?: boolean }) {
  const c = on ? 'text-[#1f7a54] bg-[#e7f5ee] border-[#bfe3cf]' : warn ? 'text-[#9a6410] bg-[#fbf2df] border-[#f0d9a8]' : 'text-[#6b7787] bg-[#f1f4f6] border-[#e1e6ea]';
  return <span className={'inline-block text-[10.5px] font-semibold rounded-md px-1.5 py-[1px] border whitespace-nowrap ' + c}>{children}</span>;
}

/** A count that opens its full list ("See all" / "Hide list"); a plain count when there is no list. */
function SeeAll({ n, open, onToggle }: { n: React.ReactNode; open: boolean; onToggle?: () => void }) {
  return (
    <span className="inline-flex items-center gap-2">
      {onToggle
        ? <button type="button" onClick={onToggle} title={open ? 'Hide the list' : 'Show every one'} className={MONO + ' text-[11.5px] text-[#005B96] font-semibold underline decoration-dotted underline-offset-2 hover:decoration-solid'}>{n}</button>
        : <span className={MONO + ' text-[11.5px]'}>{n}</span>}
      {onToggle && <button type="button" onClick={onToggle} className="text-[11px] text-[#005B96] font-semibold hover:underline">{open ? 'Hide list' : 'See all'}</button>}
    </span>
  );
}

function Bar({ pct }: { pct: number }) {
  return <div className="h-[6px] flex-1 rounded-full bg-[#eef1f3] overflow-hidden"><div className="h-full rounded-full bg-[#005B96]" style={{ width: Math.max(2, Math.min(100, pct)) + '%' }} /></div>;
}

export const Muted = ({ children }: { children: React.ReactNode }) => <div className="text-[11.5px] text-[#aeb8c2] italic py-1">{children}</div>;
export const Sub = ({ children }: { children: React.ReactNode }) => <div className="text-[10px] font-bold tracking-[0.05em] uppercase text-[#8a95a1] mt-2 mb-0.5">{children}</div>;

/** Leftover fields of a curated section — scalars as rows, nested data as generic blocks. */
function Rest({ data, used }: { data: any; used: string[] }) {
  if (!isObj(data)) return null;
  const left = omit(data, used);
  const scalars = toItems(left);
  const nested = Object.fromEntries(Object.entries(left).filter(([, v]) => isObj(v) || (Array.isArray(v) && v.some((x) => x && typeof x === 'object'))));
  if (!scalars.length && !Object.keys(nested).length) return null;
  return (
    <>
      {scalars.map((it: any, i: number) => <Row key={i} label={it.label} value={it.value} mono={it.mono} tone={it.tone} />)}
      {Object.keys(nested).length > 0 && <div className="mt-1.5 flex flex-col gap-2 sm:col-span-2">{blocksFor('details', nested).map((b: any, i: number) => <Block key={i} b={b} />)}</div>}
    </>
  );
}

/* ── generic section rendering (unchanged block grammar, now as cards) ── */

function Cell({ label, value, tone, mono }: any) {
  const empty = value === '—' || value === '' || value == null;
  const v = empty ? 'Not set' : value;
  const wide = !empty && typeof v === 'string' && v.length > 24;
  const color = empty ? '#8a95a1' : TONE[tone] || '#0f1f2b';
  return (
    <div className={'min-w-0' + (wide ? ' sm:col-span-2' : '')}>
      <div className="text-[10px] font-bold tracking-[0.05em] uppercase text-[#8a95a1] mb-0.5">{label}</div>
      <div className={(mono ? MONO + ' text-[12px]' : 'text-[13px]') + ' break-words leading-snug'} style={{ color, fontStyle: empty ? 'italic' : undefined }}><Hl>{v}</Hl></div>
    </div>
  );
}

// Field list in the mock's label-left / value-right rows; two columns when long.
function KV({ items }: { items: any[] }) {
  return (
    <div className={items.length > 5 ? 'grid sm:grid-cols-2 gap-x-6' : ''}>
      {items.map((it, i) => <Row key={i} label={it.label} value={it.value === '—' ? null : it.value} mono={it.mono} tone={it.tone} />)}
    </div>
  );
}

function ObjList({ label, objects }: { label?: string; objects: any[] }) {
  return (
    <div>
      {label && <Sub>{label}</Sub>}
      <div className="grid grid-cols-[repeat(auto-fit,minmax(220px,1fr))] gap-2">
        {objects.map((o, i) => (
          <div key={i} className="border border-[#f0f3f5] bg-[#fafbfc] rounded-lg px-3 py-2.5">
            <div className="grid grid-cols-[repeat(auto-fit,minmax(110px,1fr))] gap-x-3.5 gap-y-2">{o.map((it: any, j: number) => <Cell key={j} {...it} />)}</div>
          </div>
        ))}
      </div>
    </div>
  );
}

function SmallTable({ head, children, max = 'max-h-[300px]' }: { head: React.ReactNode; children: React.ReactNode; max?: string }) {
  return (
    <div className="border border-[#f0f3f5] rounded-lg overflow-hidden">
      <div className={max + ' overflow-auto'}>
        <table className="w-full border-collapse text-[12px]"><thead>{head}</thead><tbody>{children}</tbody></table>
      </div>
    </div>
  );
}

function UsersTable({ rows }: { rows: any[] }) {
  return (
    <SmallTable max="max-h-[200px]" head={<tr><th className={TH}>Account</th><th className={TH}>SID</th><th className={TH}>Lockout</th><th className={TH + ' text-center'}>Status</th></tr>}>
      {rows.map((r, i) => (
        <tr key={i}>
          <td className={TD}><div className="font-semibold text-[#0f1f2b]">{r[1]}</div>{r[0] && r[0] !== '—' && <div className="text-[#8a95a1] text-[11px]">{r[0]}</div>}</td>
          <td className={TD + ' text-[#8a95a1] text-[10.5px] break-all ' + MONO}>{r[2]}</td>
          <td className={TD + ' text-[#3a4653]'}>{r[3] === '✓' ? 'Locked' : '—'}</td>
          <td className={TD + ' text-center'}><Pill on={r[4] !== '✓'}>{r[4] === '✓' ? 'Disabled' : 'Enabled'}</Pill></td>
        </tr>
      ))}
    </SmallTable>
  );
}

const slug = (s: string) => String(s).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');

/** Any collector table. With a `name` (and more than a few rows) it gets its own search, sort and export. */
function GenericTable({ headers, rows, name, max }: { headers: string[]; rows: any[]; name?: string; max?: string }) {
  const cols = headers.join('|');
  const def = useMemo<ListDef<any[]>>(() => ({
    key: 't-' + slug(name || cols), scope: `${(name || 'rows').toLowerCase()} of this asset`,
    fields: cols.split('|').map((h, j) => ({ key: 'c' + j, label: h, get: (r: any[]) => (r[j] && typeof r[j] === 'object' ? '' : r[j]) })),
  }), [name, cols]);
  const t = useListSearch(def, rows);
  const assetQ = useContext(AssetQ);
  const searchable = !!name && rows.length > 5;
  return (
    <div>
      {searchable && <ListBar def={def} list={t} className="mb-1.5" />}
      <div ref={t.box}>
        <SmallTable max={max} head={<tr>{headers.map((h, i) => <th key={i} className={TH}>{searchable ? <SortBtn list={t} k={'c' + i}>{h}</SortBtn> : h}</th>)}</tr>}>
          {(searchable ? t.rows : rows).map((r, i) => <tr key={i}>{r.map((c: any, j: number) => <td key={j} className={TD + (j === 0 ? ' font-semibold text-[#0f1f2b]' : ' text-[#3a4653]')}>{c && typeof c === 'object' ? c : <Mark text={c} q={t.q || assetQ} />}</td>)}</tr>)}
        </SmallTable>
        {searchable && <ListEmpty def={def} list={t} />}
      </div>
    </div>
  );
}

function Block({ b, title }: { b: any; title?: string }) {
  if (b.type === 'note') return <div className="text-[12px] text-[#8a95a1] italic leading-snug">{b.text}</div>;
  if (b.type === 'kv') return <KV items={b.items} />;
  if (b.type === 'sub') return <div><Sub>{b.label}</Sub><KV items={b.items} /></div>;
  if (b.type === 'objlist') return <ObjList label={b.label} objects={b.objects} />;
  if (b.type === 'stat') return <div className="flex gap-2">{b.items.map((it: any, i: number) => <Tile key={i} n={it.value} label={it.label} />)}</div>;
  if (b.type === 'table' && b.variant === 'users') return <UsersTable rows={b.rows} />;
  if (b.type === 'table' && b.variant === 'groups') return <GenericTable headers={['Group', 'Description']} rows={b.rows} name="Local groups" />;
  if (b.type === 'table') return <div>{b.label && <Sub>{b.label}</Sub>}<GenericTable headers={b.headers} rows={b.rows} name={b.label || title} /></div>;
  return null;
}

function secSummary(s: any): string {
  if (s.rows) return `${s.rows.length} rows`;
  let n = 0;
  for (const b of (s.blocks || [])) {
    if (b.type === 'table') return `${(b.rows || []).length} rows`;
    if (b.type === 'objlist') n += (b.objects || []).length;
    else if (b.items) n += b.items.length;
  }
  return n ? `${n} field${n === 1 ? '' : 's'}` : (s.status || '');
}

const spanOf = (s: any): 'half' | 'full' => {
  const blocks = s.blocks || [];
  const wide = s.variant === 'services' || blocks.some((b: any) => b.type === 'table') || blocks.some((b: any) => b.type === 'objlist' && (b.objects || []).length >= 3);
  return LAYOUT[s.title] || (wide ? 'full' : 'half');
};

export function SectionCards({ secs }: { secs: any[] }) {
  if (!secs.length) return null;
  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 grid-flow-row-dense gap-2.5 mt-2.5">
      {secs.map((s: any, i: number) => (
        <Card key={i} title={s.title} meta={secSummary(s)} span={spanOf(s) === 'full' ? 2 : undefined}>
          {s.variant === 'services'
            ? <GenericTable name={s.title} headers={['Name', 'Display name', 'State', 'Start', 'Account', 'Path']} rows={s.rows.map((r: any) => [r[1], r[5], r[4], r[3], r[0], r[2]])} />
            : <div className="flex flex-col gap-3">{(s.blocks || []).map((b: any, j: number) => <Block key={j} b={b} title={s.title} />)}</div>}
        </Card>
      ))}
    </div>
  );
}

function Tile({ n, label, sub, on, onClick }: { n: any; label: string; sub?: React.ReactNode; on?: boolean; onClick?: () => void }) {
  return (
    <button type="button" onClick={onClick} disabled={!onClick}
      className={'flex-1 min-w-0 text-left rounded-xl border px-3 py-2 ' + (on ? 'bg-[#EFF5FA] border-[#9cc0dd] ring-1 ring-[#005B96]/30' : 'bg-[#f6f8f9] border-[#eef1f3]') + (onClick ? ' cursor-pointer hover:border-[#9cc0dd]' : ' cursor-default')}>
      <div className={'text-[20px] font-bold leading-none text-[#0f1f2b] ' + MONO}>{num(n) ?? '—'}</div>
      <div className="text-[11.5px] font-semibold text-[#3a4653] mt-1">{label}</div>
      {sub && <div className="text-[10.5px] text-[#8a95a1] truncate">{sub}</div>}
    </button>
  );
}

export function ProvenanceCard({ card, wide }: { card: any; wide?: boolean }) {
  const setCount = card.fields.filter((f: any) => f.value !== '—' && f.value !== '' && f.value != null).length;
  return (
    <Card span={wide ? 2 : undefined} title={card.title} meta={<span className="inline-flex items-center gap-2"><span className="text-[#c79a3a] font-semibold">{setCount} of {card.fields.length} set</span>{card.onEdit && <a onClick={card.onEdit} className="text-[11.5px] font-semibold text-[#005B96] cursor-pointer">Edit</a>}</span>}>
      <div className="h-1 bg-[#f4f6f7] rounded-full overflow-hidden mb-2.5"><div className="h-full bg-[#e2b33c]" style={{ width: Math.round((setCount / card.fields.length) * 100) + '%' }} /></div>
      <div className={'grid grid-flow-row-dense gap-x-6 sm:grid-cols-2 ' + (wide ? 'lg:grid-cols-4' : '')}>
        {card.fields.map((f: any, i: number) => <Row key={i} label={f.label} value={f.value === '—' ? null : f.value} mono={f.mono} tone={f.tone} emptyText="Not set" />)}
      </div>
    </Card>
  );
}

/* ── curated host cards ─────────────────────────────────────────────────── */

const maskBits = (m: any) => (/^\d+\.\d+\.\d+\.\d+$/.test(String(m || '')) ? String(m).split('.').reduce((n, o) => n + (+o).toString(2).split('1').length - 1, 0) : null);
const speed = (bps: any) => (typeof bps !== 'number' || bps <= 0 || bps >= 9e18 ? null : bps >= 1e9 ? `${+(bps / 1e9).toFixed(1)} Gbps` : `${Math.round(bps / 1e6)} Mbps`);

export function HardwareCards({ A }: { A: any }) {
  const { pp, asset } = A.raw;
  const idn = dataOf(pp, 'identity') || {};
  const cpu = dataOf(pp, 'cpu');
  const mem = dataOf(pp, 'memory');
  const sto = dataOf(pp, 'storage');
  const fw = dataOf(pp, 'firmware');
  const gpuD = dataOf(pp, 'gpu');
  const gpus = Array.isArray(gpuD) ? gpuD : isObj(gpuD) ? [gpuD] : [];
  const net = dataOf(pp, 'network');
  const aq = useContext(AssetQ);
  const T = useMemo(() => telemetryRows(A), [A]);
  const nics = T.nics;
  const dimms = T.dimms;
  const [showFolded, setShowFolded] = useState(false);
  const folded = useMemo(() => nics.filter(isWanMiniport), [nics]);
  // a search or filter on the adapters looks at every adapter, folded WAN miniports included
  const [nicS] = useUrlSmartSearch('c.nics');
  const nicAll = showFolded || !!nicS.q.trim() || Object.keys(nicS.filters).length > 0;
  const nicBase = useMemo(() => (nicAll ? nics : nics.filter((n) => !isWanMiniport(n))), [nics, nicAll]);
  const nicL = useListSearch(LISTS.nics, nicBase);
  const dimmL = useListSearch(LISTS.dimms, dimms);
  const stoL = useListSearch(LISTS.storage, T.storage);
  const disks: any[] = stoL.rows.filter((r) => r.kind === 'Disk').map((r) => r.raw);
  const vols: any[] = stoL.rows.filter((r) => r.kind === 'Volume').map((r) => r.raw);
  const diskCount = T.storage.filter((r) => r.kind === 'Disk').length;
  const NARROW = ' [&_[data-smart-search]>div:first-child]:flex-wrap';

  return (
    <div className="grid grid-cols-1 lg:grid-cols-3 gap-2.5">
      <Card title="System" span={2} meta={`${Object.keys(idn).length} fields`}>
        <div className="grid sm:grid-cols-2 grid-flow-row-dense gap-x-6">
        <Row label="Make" value={idn.manufacturer || asset?.manufacturer} spec={{ kind: 'vendor', value: idn.manufacturer || asset?.manufacturer }} />
        <Row label="Model" value={idn.model || asset?.model} mono spec={{ kind: 'model', value: idn.model || asset?.model }} />
        <Row label="Product" value={fw?.motherboard?.product} mono />
        <Row label="Serial" value={idn.serial || asset?.serial_number} mono spec={{ kind: 'serial', value: idn.serial || asset?.serial_number }} />
        <Row label="FQDN" value={idn.fqdn || asset?.fqdn} mono />
        <Row label="Hostname" value={idn.hostname || asset?.host_name} mono />
        {has(idn.domain || idn.workgroup) && <Row label={idn.part_of_domain ? 'Domain' : 'Workgroup'} value={idn.part_of_domain ? idn.domain : (idn.workgroup || idn.domain)} />}
        <Rest data={idn} used={['manufacturer', 'model', 'serial', 'fqdn', 'hostname', 'domain', 'workgroup', 'part_of_domain', ...(idn.bios_serial === idn.serial ? ['bios_serial'] : []), ...(sec(pp, 'os') ? [] : ['distribution', 'distro_id', 'distro_version', 'kernel'])]} />
        </div>
      </Card>

      <Card title="Memory" card="dimms" meta={dimms.length ? `${dimms.length} DIMM${dimms.length > 1 ? 's' : ''}` : undefined}>
        {isObj(mem) ? (
          <>
            <div className="flex items-baseline gap-2 mb-1.5">
              <span className={'text-[22px] font-bold text-[#0f1f2b] ' + MONO}>{has(mem.total_gb) ? <Spec spec={{ kind: 'ram', value: mem.total_gb }}><Hl>{`${mem.total_gb} GB`}</Hl></Spec> : '—'}</span>
              {dimms.length > 0 && <span className="text-[11.5px] text-[#6b7787]">{dimms.length} module{dimms.length > 1 ? 's' : ''} installed</span>}
            </div>
            {dimms.length > 0 && <ListBar def={LISTS.dimms} list={dimmL} className={'mb-1.5' + NARROW} sortMenu />}
            <div ref={dimmL.box} className="flex flex-col gap-1.5">
              <ListEmpty def={LISTS.dimms} list={dimmL} />
              {dimmL.rows.map((d, i) => (
                <div key={i} className="rounded-lg border border-[#e8ecee] bg-[#fafbfc] px-2.5 py-1.5" title={`Part ${d.part_number || '—'} · Serial ${d.serial || '—'}`}>
                  <div className="flex justify-between gap-2 text-[11.5px]"><span className="text-[#3a4653] truncate"><Mark text={d.slot || `DIMM ${i}`} q={dimmL.q || aq} /></span><span className={MONO + ' text-[#0f1f2b] whitespace-nowrap'}>{d.capacity_gb != null ? `${d.capacity_gb} GB` : '—'} {MEM_TYPE[String(d.type)] || d.type || ''}{d.speed_mhz ? `-${d.speed_mhz}` : ''}</span></div>
                  <div className={'text-[10px] text-[#8a95a1] truncate ' + MONO}><Mark text={[d.manufacturer, d.part_number, d.serial && `S/N ${d.serial}`].filter(Boolean).join(' · ')} q={dimmL.q || aq} /></div>
                  <Rest data={d} used={['slot', 'capacity_gb', 'type', 'speed_mhz', 'manufacturer', 'part_number', 'serial']} />
                </div>
              ))}
            </div>
            <Rest data={mem} used={['total_gb', 'dimms']} />
          </>
        ) : <Muted>Memory not collected</Muted>}
      </Card>

      <Card title="CPU" meta={isObj(cpu) ? `${Object.keys(cpu).length} fields` : undefined}>
        {isObj(cpu) ? (
          <>
            <div className="text-[13px] font-semibold text-[#0f1f2b] mb-1 truncate" title={cpu.model}><Spec spec={{ kind: 'cpu', value: cpu.model }}><Hl>{String(cpu.model || '—').replace(/\(R\)|\(TM\)/g, '')}</Hl></Spec></div>
            {has(cpu.physical_cores) && <Row label="Cores / threads" value={`${cpu.physical_cores} / ${cpu.logical_processors ?? '—'}`} mono />}
            {has(cpu.clock_mhz) && <Row label="Base clock" value={`${(cpu.clock_mhz / 1000).toFixed(2)} GHz`} mono />}
            <Row label="Architecture" value={cpu.architecture} mono />
            <Row label="Manufacturer" value={cpu.manufacturer || cpu.vendor} spec={{ kind: 'cpu', value: cpu.manufacturer || cpu.vendor }} />
            <Rest data={cpu} used={['model', 'physical_cores', 'logical_processors', 'clock_mhz', 'architecture', 'manufacturer', 'vendor']} />
          </>
        ) : <Muted>CPU not collected</Muted>}
      </Card>

      <Card title="Firmware & GPU" span={2} meta={gpus.length ? `${gpus.length} GPU${gpus.length > 1 ? 's' : ''}` : undefined}>
        <div className="grid sm:grid-cols-2 gap-x-6">
          <div>
            {isObj(fw) ? (
              <>
                <Row label="BIOS" value={[fw.bios?.vendor, fw.bios?.version].filter(Boolean).join(' ') || null} mono spec={{ kind: 'bios', value: fw.bios?.version }} />
                <Row label="BIOS date" value={fw.bios?.date ? day(String(fw.bios.date).replace(/^(\d\d)\/(\d\d)\/(\d{4}).*/, '$3-$1-$2')) : null} mono />
                <Row label="Boot mode" value={fw.bios?.mode} mono />
                <Row label="Board" value={[fw.motherboard?.manufacturer, fw.motherboard?.product].filter(Boolean).join(' ') || null} mono />
                <Row label="Board serial" value={fw.motherboard?.serial} mono />
                <Rest data={fw.bios} used={['vendor', 'version', 'date', 'mode']} />
                <Rest data={fw.motherboard} used={['manufacturer', 'product', 'serial']} />
                <Rest data={fw} used={['bios', 'motherboard']} />
              </>
            ) : <Muted>Firmware not collected</Muted>}
          </div>
          <div>
            {gpus.length ? gpus.map((g, i) => (
              <div key={i}>
                <Row label="GPU" value={String(g.model || g.description || '—').replace(/\(R\)/g, '')} mono spec={{ kind: 'gpu', value: g.model || g.description }} />
                {has(g.vendor) && <Row label="Vendor" value={g.vendor} />}
                {has(g.vram_mb) && <Row label="VRAM" value={`${num(g.vram_mb)} MB`} mono />}
                {has(g.driver_version) && <Row label="Driver" value={`${g.driver_version}${g.driver_date ? ' · ' + String(g.driver_date).slice(0, 10) : ''}`} mono />}
                <Rest data={g} used={['model', 'description', 'vendor', 'vram_mb', 'driver_version', 'driver_date']} />
              </div>
            )) : <Muted>GPU not collected</Muted>}
          </div>
        </div>
      </Card>

      <Card title="Storage" card="storage" span={3} meta={diskCount ? `${diskCount} disk${diskCount > 1 ? 's' : ''}` : undefined}>
        {isObj(sto) ? (
          <>
            {T.storage.length > 0 && <ListBar def={LISTS.storage} list={stoL} className="mb-2" sortMenu />}
            <ListEmpty def={LISTS.storage} list={stoL} />
            <div ref={stoL.box} className="grid lg:grid-cols-2 gap-x-6">
            <div>
            {disks.map((d, i) => (
              <div key={i} className="mb-1.5">
                <div className="text-[12px] text-[#0f1f2b]"><Spec spec={{ kind: 'model', value: d.model }}><Mark text={d.model || d.name || 'Disk'} q={stoL.q || aq} /></Spec> <span className={MONO + ' text-[#6b7787]'}>{d.size_gb != null ? `${d.size_gb} GB` : d.size || ''}</span></div>
                <div className={'text-[10px] text-[#8a95a1] break-all ' + MONO}><Mark text={[d.media_type, d.bus_type || d.interface, d.model && d.name, d.serial && `S/N ${d.serial}`].filter(Boolean).join(' · ')} q={stoL.q || aq} /></div>
                <Rest data={d} used={['model', 'name', 'size_gb', 'size', 'media_type', 'bus_type', 'interface', 'serial']} />
              </div>
            ))}
            </div>
            <div className="flex flex-col gap-1.5 mt-1 lg:mt-0">
              {vols.map((v, i) => {
                const cap = v.capacity_gb, free = v.free_gb;
                const used = typeof cap === 'number' && typeof free === 'number' ? cap - free : null;
                const pct = used != null && cap ? (used / cap) * 100 : parseFloat(String(v.use_pct || '').replace('%', '')) || 0;
                const label = `${v.drive_letter || v.mount_point || v.mount || '—'} ${v.type || v.filesystem || ''}`.trim();
                return (
                  <div key={i} title={v.mount ? `${v.filesystem || ''} · ${v.available || ''} available` : undefined}>
                    <div className="flex items-center gap-2.5">
                      <span className="text-[11.5px] text-[#3a4653] w-[92px] truncate" title={label}><Mark text={label} q={stoL.q || aq} /></span>
                      <Bar pct={pct} />
                      <span className={MONO + ' text-[11px] text-[#3a4653] whitespace-nowrap'}>{used != null ? `${used} of ${cap} GB` : `${v.used || '—'} of ${v.size || '—'}`}</span>
                    </div>
                    {(v.mount || free != null) && <div className={'text-[10px] text-[#8a95a1] pl-[102px] truncate ' + MONO}>{v.mount ? [v.filesystem, v.available && `${v.available} free`, v.use_pct].filter(Boolean).join(' · ') : `${free} GB free`}</div>}
                    <Rest data={v} used={['capacity_gb', 'free_gb', 'drive_letter', 'mount_point', 'mount', 'type', 'filesystem', 'used', 'size', 'use_pct', 'available']} />
                  </div>
                );
              })}
            </div>
            </div>
            <Rest data={sto} used={['physical_disks', 'volumes', 'mounts']} />
          </>
        ) : <Muted>Storage not collected</Muted>}
      </Card>

      <Card title="Network adapters" card="nics" span={3} meta={nics.length ? <span>{nics.length} adapters{folded.length ? <> · {folded.length} WAN miniports {showFolded ? 'shown' : 'folded'} <a className="text-[#005B96] font-semibold cursor-pointer ml-1" onClick={() => setShowFolded((v) => !v)}>{showFolded ? 'fold' : 'show'}</a></> : null}</span> : undefined}>
        {nics.length ? (
          <>
          <ListBar def={LISTS.nics} list={nicL} className="mb-2" />
          <div ref={nicL.box}>
          <SmallTable max="max-h-[220px]" head={<tr><th className={TH}><SortBtn list={nicL} k="name">Adapter</SortBtn></th><th className={TH}><SortBtn list={nicL} k="ipv4">IPv4 / prefix</SortBtn></th><th className={TH}><SortBtn list={nicL} k="gateway">Addressing</SortBtn></th><th className={TH}><SortBtn list={nicL} k="mac">MAC</SortBtn></th><th className={TH}>Speed</th><th className={TH + ' text-right'}><SortBtn list={nicL} k="status">Status</SortBtn></th></tr>}>
            {nicL.rows.map((n, i) => {
              const q = nicL.q || aq;
              const v4 = list(n.ipv4); const v6 = list(n.ipv6); const gw = list(n.gateway); const dns = list(n.dns);
              const bits = maskBits(list(n.subnet)[0]);
              const v6bits = list(n.subnet).find((x: any) => /^\d{1,3}$/.test(String(x)));
              const st = nicStatus(n);
              return (
                <tr key={i}>
                  <td className={TD}><div className="font-semibold text-[#0f1f2b]"><Mark text={nicName(n)} q={q} /></div>{n.description && n.name && <div className="text-[10.5px] text-[#8a95a1]"><Mark text={n.name} q={q} /></div>}</td>
                  <td className={TD + ' ' + MONO + ' text-[11.5px]'}>{v4.length ? v4.map((ip: string, j: number) => <div key={j}><Spec spec={{ kind: 'ip', value: ip }}><Mark text={ip} q={q} /></Spec>{bits != null && j === 0 ? <span className="text-[#8a95a1]"> /{bits}</span> : ''}</div>) : <span className="text-[#aeb8c2]">—</span>}{v6.map((ip: string, j: number) => <div key={'6' + j} className="text-[10px] text-[#8a95a1]"><Mark text={ip} q={q} />{v6bits && j === 0 ? ` /${v6bits}` : ''}</div>)}</td>
                  <td className={TD + ' text-[11.5px] text-[#3a4653]'}>{n.dhcp_enabled != null ? (n.dhcp_enabled ? 'DHCP' : 'Static') : ''}{gw.length ? <span className={MONO}>{n.dhcp_enabled != null ? ' · ' : ''}gw <Mark text={gw.join(', ')} q={q} /></span> : ''}{dns.length ? <div className={'text-[10px] text-[#8a95a1] ' + MONO}>dns <Mark text={dns.join(', ')} q={q} /></div> : null}{!gw.length && !dns.length && n.dhcp_enabled == null && <span className="text-[#aeb8c2]">—</span>}</td>
                  <td className={TD + ' ' + MONO + ' text-[11.5px] text-[#3a4653]'}>{n.mac ? <Spec spec={{ kind: 'mac', value: n.mac }}><Mark text={n.mac} q={q} /></Spec> : '—'}</td>
                  <td className={TD + ' ' + MONO + ' text-[11px] text-[#6b7787] whitespace-nowrap'}>{speed(n.speed_bps) || '—'}</td>
                  <td className={TD + ' text-right'}>{st ? <Pill on={st === 'Up'}>{st}</Pill> : <span className="text-[10.5px] text-[#aeb8c2]" title="Status not reported by the adapter">not reported</span>}</td>
                </tr>
              );
            })}
          </SmallTable>
          <ListEmpty def={LISTS.nics} list={nicL} />
          </div>
          </>
        ) : <Muted>Network adapters not collected</Muted>}
        {isObj(net) && <div className="mt-1.5"><Rest data={net} used={['interfaces']} /></div>}
      </Card>
    </div>
  );
}

export function SoftwareCards({ A }: { A: any }) {
  const { pp, asset } = A.raw;
  const os = dataOf(pp, 'os');
  const idn = dataOf(pp, 'identity') || {};
  const pkg = dataOf(pp, 'packages') || dataOf(pp, 'pkg');
  const svcD = dataOf(pp, 'services');
  const svcs = serviceRows(svcD);
  const tasks = dataOf(pp, 'scheduled_tasks');
  const shares = dataOf(pp, 'shares');
  const sw: any[] = A.security.software || [];
  const sources = Array.from(new Set(sw.map((p) => p.source).filter((s) => s && s !== '—')));
  const virtKeys = ['virtualization', 'virt', 'docker', 'podman'].filter((k) => sec(pp, k));
  const [panel, setPanel] = useState<'packages' | 'services' | 'shares' | 'tasks'>(sw.length ? 'packages' : 'services');
  const aq = useContext(AssetQ);
  const running = svcs.filter(isRunning).length;
  // "N findings mention it": the findings of this asset whose title / CVE / component contains the package
  // name. A text match, not a scanner link (the data has none) — labelled as such wherever it shows.
  const findings = useMemo(() => distinctFindings(asset?.linked_vulnerabilities), [asset?.linked_vulnerabilities]);
  const mentions = useMemo(() => mentionCounts(sw.map((p) => p.name), findings), [sw, findings]);
  const catOf = useMemo(() => swCategoryOf(A.raw.posture), [A.raw.posture]);
  const pkgDef = useMemo(() => ({ ...LISTS.packages, facets: [...LISTS.packages.facets,
    ...(catOf.size ? [{ key: 'category', label: 'Category', type: 'enum' as const, get: (p: any) => catOf.get(String(p.name ?? '')) }] : []),
    { key: 'mentioned', label: 'Mentioned by a finding on this asset (name match)', type: 'bool' as const, trueLabel: 'Packages a finding on this asset mentions (name match)', falseLabel: 'Packages no finding mentions (name match)', get: (p: any) => (mentions.get(p.name) ?? 0) > 0 }] }), [mentions, catOf]);
  const pkgL = useListSearch(pkgDef, sw);
  const svcL = useListSearch(LISTS.services, svcs);
  const pkgRows = pkgL.rows;
  const svcRows = svcL.rows;
  const svcRun = svcL.s.filters.running;
  // the asset-wide search (or a spec menu) jumped to one of these lists: show its panel
  const jumped = useUrlFilters('a').text('card');
  useEffect(() => { if (jumped === 'packages' || jumped === 'services') setPanel(jumped); }, [jumped]);
  const panelRing = useCardFocus(panel === 'packages' || panel === 'services' ? panel : undefined);
  const pkgCount = pkg?.installed_count ?? pkg?.count ?? sw.length;
  const shareList: any[] = Array.isArray(shares) ? shares : [];

  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-2.5">
      <Card title="Operating system" meta={isObj(os) ? `${Object.keys(os).length} fields` : undefined}>
        <Row label="Family" value={asset?.os_family ? asset.os_family.charAt(0).toUpperCase() + asset.os_family.slice(1) : null} />
        {isObj(os) ? (
          <div className="grid sm:grid-cols-2 gap-x-6">
            <Row label="Edition" value={String(os.edition || '').replace(/^Microsoft /, '') || asset?.os_edition} spec={{ kind: 'os', value: String(os.edition || '').replace(/^Microsoft /, '') || asset?.os_edition }} />
            <Row label="Version" value={os.version} mono />
            <Row label="Build" value={os.build || asset?.os_build} mono spec={{ kind: 'build', value: os.build || asset?.os_build }} />
            <Row label="Architecture" value={os.architecture} mono />
            <Row label="Installed" value={os.install_date} mono />
            <Row label="Last boot" value={os.last_boot} mono />
            <Row label="Uptime" value={os.uptime_hours != null ? `${os.uptime_hours} h` : null} mono />
            <Row label="Timezone" value={os.timezone} />
            <Row label={os.part_of_domain ? 'Domain' : 'Workgroup'} value={os.domain} />
            <Rest data={os} used={['edition', 'version', 'build', 'architecture', 'install_date', 'last_boot', 'uptime_hours', 'timezone', 'domain', 'part_of_domain']} />
          </div>
        ) : (
          <>
            <Row label="Distribution" value={idn.distribution || asset?.os_version} spec={{ kind: 'os', value: idn.distribution || asset?.os_version }} />
            <Row label="Version" value={idn.distro_version} mono />
            <Row label="Kernel" value={idn.kernel} mono spec={{ kind: 'kernel', value: idn.kernel }} />
            <Row label="Build" value={asset?.os_build} mono />
          </>
        )}
        <Row label="Normalised OS key" value={asset?.os_normalized} mono />
      </Card>

      <Card title="Packages & agent">
        <Row label="Package manager" value={pkg?.package_manager || pkg?.manager || (sources.length ? sources.map((x) => (x === 'registry' ? 'Windows registry' : x)).join(' + ') : null)} mono />
        <Row label="Installed packages" value={pkgCount != null ? <a href="?a.ov=software" title="Open the installed software list" className="text-inherit underline-offset-2 hover:underline">{num(pkgCount)}</a> : null} mono />
        <Row label="CAIVA agent" value={asset?.agent_version || (asset?.last_seen_source ? `none · ${asset.last_seen_source} scan` : null)} mono />
        <Row label="Last report" value={stamp(asset?.last_seen_at)} mono />
        <Row label="First seen" value={day(asset?.first_seen_at || asset?.created_at)} mono />
        <Row label="Record source" value={asset?.source_system} />
        <Rest data={pkg} used={['package_manager', 'manager', 'installed_count', 'count']} />
      </Card>

      <div className="lg:col-span-2 flex gap-2.5">
        <Tile n={svcs.length || (sec(pp, 'services') ? 0 : '—')} label="Services" sub={svcs.length ? `${running} running${isObj(svcD) && svcD.init_system ? ' · ' + svcD.init_system : ''}` : 'not collected'} on={panel === 'services'} onClick={svcs.length ? () => setPanel('services') : undefined} />
        <Tile n={isObj(tasks) ? (tasks.total ?? '—') : '—'} label="Scheduled tasks" sub={isObj(tasks) ? (tasks.enabled != null ? `${num(tasks.enabled)} enabled` : '') : 'not collected'} on={panel === 'tasks'} onClick={isObj(tasks) ? () => setPanel('tasks') : undefined} />
        <Tile n={Array.isArray(shares) ? shares.length : '—'} label="Shares" sub={shareList.length ? shareList.map((s) => s.name).join(' · ') : Array.isArray(shares) ? 'none' : 'not collected'} on={panel === 'shares'} onClick={shareList.length ? () => setPanel('shares') : undefined} />
        <Tile n={sw.length || pkgCount || '—'} label="Installed packages" sub={sw.length ? 'with versions' : 'not collected'} on={panel === 'packages'} onClick={sw.length ? () => setPanel('packages') : undefined} />
      </div>

      <section data-card={panel} className={CARD + ' lg:col-span-2' + panelRing}>
        <div className="flex flex-wrap items-center gap-2 px-3.5 pt-2.5 pb-2">
          <h4 className="text-[13px] font-bold text-[#0f1f2b] m-0 mr-auto">{panel === 'packages' ? 'Installed packages' : panel === 'services' ? 'Services' : panel === 'shares' ? 'Shares' : 'Scheduled tasks'}</h4>
          {panel === 'services' && ([['', `All ${svcs.length}`], ['1', `Running ${running}`], ['0', `Stopped ${svcs.length - running}`]] as const).map(([v, label]) => (
            <button key={v} type="button" aria-pressed={(svcRun ?? '') === v} title={v ? `Filter the services below to ${v === '1' ? 'running' : 'stopped'} ones` : 'Show every service'}
              onClick={() => (v ? svcL.toggle('running', v) : svcRun && svcL.toggle('running', svcRun))}
              className={'text-[11px] font-semibold px-2 py-[4px] rounded-md border ' + ((svcRun ?? '') === v ? 'bg-[#005B96] text-white border-[#005B96]' : 'bg-white text-[#3a4653] border-[#e8ecee]')}>
              {label}
            </button>
          ))}
        </div>
        <div className="px-3.5 pb-2.5">
          {panel === 'packages' && (
            <>
              <ListBar def={pkgDef} list={pkgL} className="mb-2" views="asset.packages" />
              <div ref={pkgL.box}>
              <SmallTable max="max-h-[260px]" head={<tr><th className={TH}><SortBtn list={pkgL} k="name">Package</SortBtn></th><th className={TH}><SortBtn list={pkgL} k="version">Version</SortBtn></th><th className={TH}><SortBtn list={pkgL} k="source">Source</SortBtn></th><th className={TH} title="Findings on this asset whose title, CVE or component contains the package name (a text match, not a scanner link)">Findings that mention it</th><th className={TH}>Tracked as asset</th></tr>}>
                {pkgRows.map((p, i) => {
                  const n = mentions.get(p.name) ?? 0;
                  return (
                  <tr key={i} className="hover:bg-[#fafbfc]">
                    <td className={TD + ' font-semibold text-[#0f1f2b]'}><Spec spec={{ kind: 'pkg', value: p.name, version: p.version && p.version !== '—' ? p.version : undefined }}><Mark text={p.name} q={pkgL.q || aq} /></Spec>{p.ai_key && <AiBadge />}</td>
                    <td className={TD + ' text-[#3a4653] text-[11.5px] ' + MONO}><Mark text={p.version} q={pkgL.q || aq} /></td>
                    <td className={TD + ' text-[#6b7787]'}><Mark text={p.source === 'registry' ? 'Registry' : p.source} q={pkgL.q || aq} /></td>
                    <td className={TD}>{n > 0
                      ? <button type="button" data-pkg-mentions={n} onClick={(e) => { e.stopPropagation(); jumpInAsset({ tab: 'vulnerabilities', list: 'vulns', q: p.name }); }}
                          title={`${n} finding${n === 1 ? '' : 's'} on this asset mention “${p.name}” in the title, CVE or component (text match). Click to open them in the Vulnerabilities tab.`}
                          className="cursor-pointer rounded-md border border-[#f0d9a8] bg-[#fbf2df] px-1.5 py-[1px] text-[10.5px] font-semibold text-[#9a6410] hover:border-[#9a6410]">≈ {n} finding{n === 1 ? '' : 's'}</button>
                      : <span className="text-[#aeb8c2]">—</span>}</td>
                    <td className={TD}>{p.tracked_id
                      ? <Link href={`/assets/${p.tracked_id}`} data-track-asset={p.tracked_id} className="inline-flex items-center rounded-md bg-[#E7F5EE] px-2 py-[2px] text-[11px] font-semibold text-[#1F7A54] whitespace-nowrap hover:underline">Asset #{p.tracked_id}</Link>
                      : p.onClick
                        ? <button type="button" data-track-software={p.name} onClick={(e) => { e.stopPropagation(); p.onClick(); }} title={`Track ${p.name} as its own asset`}
                            className="inline-flex cursor-pointer items-center gap-1 whitespace-nowrap rounded-[7px] border border-[#005B96] bg-white px-2 py-[2px] text-[11px] font-semibold text-[#005B96] hover:bg-[#EFF5FA]">+ Track as asset</button>
                        : <span className="text-[#aeb8c2]">—</span>}</td>
                  </tr>
                  );
                })}
              </SmallTable>
              <ListEmpty def={pkgDef} list={pkgL} />
              </div>
              <div className="text-[10.5px] text-[#8a95a1] mt-1.5">The full list feeds licensing and vulnerability matching · SBOM export lives in the Software tab</div>
            </>
          )}
          {panel === 'services' && (
            <>
              <ListBar def={LISTS.services} list={svcL} className="mb-2" views="asset.services" />
              <div ref={svcL.box}>
              <SmallTable max="max-h-[260px]" head={<tr><th className={TH}><SortBtn list={svcL} k="name">Service</SortBtn></th><th className={TH}><SortBtn list={svcL} k="state">State</SortBtn></th><th className={TH}><SortBtn list={svcL} k="start_mode">Start</SortBtn></th><th className={TH}><SortBtn list={svcL} k="account">Account</SortBtn></th><th className={TH}><SortBtn list={svcL} k="path">Path</SortBtn></th></tr>}>
                {svcRows.map((s, i) => (
                  <tr key={i}>
                    <td className={TD}><div className={'font-semibold text-[#0f1f2b] text-[11.5px] ' + MONO}><Spec spec={{ kind: 'service', value: s.name }}><Mark text={s.name} q={svcL.q || aq} /></Spec></div>{s.display_name && <div className="text-[#8a95a1] text-[11px]"><Mark text={s.display_name} q={svcL.q || aq} /></div>}</td>
                    <td className={TD}><Pill on={isRunning(s)}>{s.state}</Pill></td>
                    <td className={TD + ' text-[#3a4653]'}>{s.start_mode || '—'}</td>
                    <td className={TD + ' text-[#3a4653] text-[11px]'}>{s.account ? <Mark text={s.account} q={svcL.q || aq} /> : '—'}</td>
                    <td className={TD + ' text-[#8a95a1] text-[10.5px] break-all ' + MONO}>{s.path ? <Mark text={s.path} q={svcL.q || aq} /> : '—'}</td>
                  </tr>
                ))}
              </SmallTable>
              <ListEmpty def={LISTS.services} list={svcL} />
              </div>
            </>
          )}
          {panel === 'shares' && <GenericTable name="Shares" headers={['Share', 'Path', 'Description', 'Type']} rows={shareList.map((s) => [s.name || '—', s.path || '—', s.description || '—', s.type || '—'])} />}
          {panel === 'tasks' && (isObj(tasks) ? <div className="max-w-sm"><Rest data={tasks} used={[]} /></div> : <Muted>Scheduled tasks not collected</Muted>)}
        </div>
      </section>

      <Card title="Virtualization & containers" span={2}>
        {virtKeys.length ? (
          <div className="grid sm:grid-cols-2 gap-x-6 gap-y-2">
            {virtKeys.map((k) => <div key={k}><Sub>{k}</Sub>{blocksFor(k, dataOf(pp, k)).map((b: any, i: number) => <Block key={i} b={b} />)}</div>)}
          </div>
        ) : <Muted>Hypervisor and container runtime not collected by this scan</Muted>}
      </Card>
    </div>
  );
}

/** Security review items — every one derived from a collected value. */
export function securityReview(pp: any) {
  const out: Record<string, string[]> = { av: [], defender: [], firewall: [], disk: [], update: [] };
  const sp = dataOf(pp, 'security_products');
  if (isObj(sp)) {
    (sp.edr_xdr || []).forEach((e: any) => { if (e && e.running === false) out.av.push(`${e.service || e.product} service ${String(e.status || 'stopped').toLowerCase()}`); });
    (sp.antivirus || []).forEach((a: any) => { if (a?.enabled === false) out.av.push(`${a.name} disabled`); else if (a?.up_to_date === false) out.av.push(`${a.name} out of date`); });
  }
  const df = dataOf(pp, 'defender');
  if (isObj(df)) {
    if (df.realtime_protection === false) out.defender.push('Real-time protection off');
    if (df.tamper_protected === false) out.defender.push('Tamper protection off');
    if (typeof df.signature_age_days === 'number' && df.signature_age_days > 7) out.defender.push(`Signatures ${df.signature_age_days} days old`);
  }
  const fwl = dataOf(pp, 'firewall');
  if (Array.isArray(fwl)) fwl.forEach((p: any) => { if (p?.enabled === false) out.firewall.push(`${p.profile} profile off`); });
  else if (isObj(fwl) && fwl.status && !/^(active|running)/i.test(String(fwl.status))) out.firewall.push(`${fwl.tool || 'Firewall'} ${String(fwl.status).toLowerCase()}`);   // Linux: ufw/firewalld
  const bl = dataOf(pp, 'bitlocker');
  (Array.isArray(bl) ? bl : isObj(bl) ? [bl] : []).forEach((v: any) => {
    if (v?.volume_status && v.volume_status !== 'FullyEncrypted') out.disk.push(`${v.mount_point || 'Volume'} ${words(v.volume_status).toLowerCase()}`);
    if (/^off$/i.test(String(v?.protection_status || ''))) out.disk.push(`${v.mount_point || 'Volume'} protection suspended`);
  });
  return out;
}

const onOff = (v: any, warnOff = false) => (v == null ? <span className="text-[#aeb8c2] italic text-[12px]">not collected</span> : <Pill on={!!v} warn={warnOff && !v}>{v ? 'On' : 'Off'}</Pill>);

function WhatRunsHere({ posture, className }: { posture: any; className?: string }) {
  const cats = isObj(posture?.categories) ? Object.entries(posture.categories).filter(([, n]) => (n as number) > 0) : [];
  return (
    <Card title="What runs here" className={className} meta={cats.length ? 'from installed packages' : undefined}>
      {cats.length ? (
        <div className="flex flex-wrap gap-1.5">
          {cats.map(([k, n]) => <a key={k} href={posture?.category_items ? `?a.ov=software&a.card=packages&c.packages.category=${encodeURIComponent(swCatLabel(k))}` : '?a.ov=software'} title={`Open the ${swCatLabel(k)} packages of this host`} className="text-[11.5px] font-semibold rounded-md border border-[#9cc0dd] bg-[#EFF5FA] text-[#014A81] px-2 py-[2px] no-underline hover:border-[#005B96]">{swCatLabel(k)} <span className={MONO + ' font-normal text-[#5f7a91]'}>{n as number}</span></a>)}
        </div>
      ) : <Muted>No package categories yet</Muted>}
      {Array.isArray(posture?.security_tools) && posture.security_tools.length > 0 && <div className="text-[10.5px] text-[#8a95a1] mt-2">Security tools: {posture.security_tools.join(', ')}</div>}
    </Card>
  );
}

// Linux hosts: the SSH collector's sections (ufw/firewalld, AppArmor / SELinux,
// sshd -T, sudoers.d, pending security updates, /etc/passwd users). No Defender,
// BitLocker or firewall-profile cards — those are Windows shapes.
function LinuxSecurityCards({ A, review }: { A: any; review: Record<string, string[]> }) {
  const { pp, posture } = A.raw;
  const fw = dataOf(pp, 'firewall');
  const aa = dataOf(pp, 'apparmor');
  const se = dataOf(pp, 'selinux');
  const ssh = dataOf(pp, 'ssh_config') || dataOf(pp, 'sshd');
  const sudo = dataOf(pp, 'sudoers');
  const su = dataOf(pp, 'security_updates') || dataOf(pp, 'sec_updates');
  const users = dataOf(pp, 'users');
  const sp = dataOf(pp, 'security_products');
  const hasAv = isObj(sp) || !!posture?.has_antivirus || !!posture?.has_edr;
  const aq = useContext(AssetQ);
  const userL = useListSearch(LISTS.users, Array.isArray(users) ? users : []);
  const aaText = typeof aa === 'string' ? aa : null;
  const aaLoaded = !!aaText && /module is loaded/i.test(aaText);
  const aaDenied = !!aaText && /privilege|permission/i.test(aaText);
  const fwActive = isObj(fw) && fw.status != null ? /^(active|running)/i.test(String(fw.status)) : null;
  const seMode = isObj(se) ? se.mode : typeof se === 'string' ? se : null;
  const sudoCount = isObj(sudo) ? (sudo.sudoers_d_files ?? sudo.count) : typeof sudo === 'number' ? sudo : null;
  const pending = isObj(su) ? (su.pending_security_updates ?? su.count) : null;
  const manager = isObj(su) ? (su.update_manager || su.manager) : null;
  const pendRows = linuxPendingRows(su);
  const [showPending, setShowPending] = useState(false);
  const RL = ({ k }: { k: string }) => (review[k].length ? <div className="flex flex-wrap gap-1 mt-2">{review[k].map((t, i) => <Pill key={i} on={false} warn>{t}</Pill>)}</div> : null);

  return (
    <div className="flex flex-col gap-2.5">
    <div className="grid grid-cols-1 lg:grid-cols-3 gap-2.5">
      <div className="flex flex-col gap-2.5">
        <Card title="Firewall" warn={review.firewall.length > 0} meta={isObj(fw) ? fw.tool : undefined}>
          {isObj(fw) ? (
            <>
              <Row label="Tool" value={fw.tool} mono />
              <Row label="Status" value={fwActive != null ? <Pill on={fwActive} warn={!fwActive}>{words(fw.status)}</Pill> : null} emptyText="not readable without root" />
              <Rest data={fw} used={['tool', 'status']} />
            </>
          ) : <Muted>No firewall tool detected</Muted>}
          <RL k="firewall" />
        </Card>
        <Card title="AppArmor / SELinux" className="flex-1" meta={aaLoaded ? 'AppArmor loaded' : seMode ? `SELinux ${seMode}` : undefined}>
          <Row label="AppArmor" value={aaText != null ? <Pill on={aaLoaded} warn={!aaLoaded}>{aaLoaded ? 'Module loaded' : 'Not loaded'}</Pill> : null} emptyText="not present" />
          {aaDenied && <div className="text-[10.5px] text-[#9a6410] mt-1 leading-snug">{aaText}</div>}
          <Row label="SELinux" value={seMode} emptyText="not present" />
        </Card>
        {hasAv && (
          <Card title="Antivirus & EDR" warn={review.av.length > 0} meta={review.av.length ? `${review.av.length} to review` : undefined}>
            <Row label="Antivirus" value={posture?.has_antivirus ? (posture.antivirus_products || []).join(', ') : null} />
            <Row label="EDR" value={posture?.has_edr ? (posture.edr_products || []).join(', ') : null} />
            {isObj(sp) && <Rest data={sp} used={[]} />}
            <RL k="av" />
          </Card>
        )}
      </div>
      <div className="flex flex-col gap-2.5">
        {isObj(ssh) && (
          <Card title="SSH configuration" meta={`${Object.keys(ssh).length} directives`}>
            <Row label="Port" value={ssh.port} mono />
            <Row label="Root login" value={ssh.permitrootlogin != null ? <Pill on={/^no$/i.test(ssh.permitrootlogin)} warn={!/^no$/i.test(ssh.permitrootlogin)}>{ssh.permitrootlogin}</Pill> : null} />
            <Row label="Password auth" value={ssh.passwordauthentication != null ? <Pill on={/^no$/i.test(ssh.passwordauthentication)} warn={!/^no$/i.test(ssh.passwordauthentication)}>{ssh.passwordauthentication}</Pill> : null} />
            <Row label="Public-key auth" value={ssh.pubkeyauthentication} />
            <Row label="X11 forwarding" value={ssh.x11forwarding} />
            <Row label="Max auth tries" value={ssh.maxauthtries} mono />
          </Card>
        )}
        <Card title="Sudoers">
          <Row label="sudoers.d files" value={sudoCount} mono emptyText="not readable without root" />
        </Card>
        <Card title="Pending security updates" className="flex-1" warn={typeof pending === 'number' && pending > 0} meta={manager || undefined}>
          <Row label="Package manager" value={manager} mono />
          <Row label="Pending" value={has(pending) ? <SeeAll n={pending} open={showPending} onToggle={pendRows.length ? () => setShowPending((v) => !v) : undefined} /> : null} tone={typeof pending === 'number' && pending > 0 ? 'warn' : undefined} />
          {isObj(su) && <Rest data={su} used={['update_manager', 'manager', 'pending_security_updates', 'count', 'pending_packages']} />}
        </Card>
      </div>
      <div className="flex flex-col gap-2.5">
        <Card title="Local users" card="users" meta={Array.isArray(users) ? `${users.length} users` : undefined}>
          {Array.isArray(users) && users.length ? (
            <>
            <ListBar def={LISTS.users} list={userL} className="mb-2 [&_[data-smart-search]>div:first-child]:flex-wrap" />
            <div ref={userL.box}>
            <SmallTable max="max-h-[260px]" head={<tr><th className={TH}><SortBtn list={userL} k="name">Name</SortBtn></th><th className={TH}><SortBtn list={userL} k="sid">UID</SortBtn></th><th className={TH}><SortBtn list={userL} k="shell">Shell</SortBtn></th></tr>}>
              {userL.rows.map((u: any, i: number) => (
                <tr key={i}>
                  <td className={TD + ' font-semibold text-[#0f1f2b]'}><Spec spec={{ kind: 'user', value: u.name }}><Mark text={u.name} q={userL.q || aq} /></Spec></td>
                  <td className={TD + ' text-[#3a4653] ' + MONO}><Mark text={u.uid} q={userL.q || aq} /></td>
                  <td className={TD + ' text-[#3a4653] ' + MONO}><Mark text={u.shell} q={userL.q || aq} /></td>
                </tr>
              ))}
            </SmallTable>
            <ListEmpty def={LISTS.users} list={userL} />
            </div>
            </>
          ) : <Muted>Local accounts not collected</Muted>}
        </Card>
        <WhatRunsHere posture={posture} className="flex-1" />
      </div>
    </div>
      {pendRows.length > 0 && (
        <AnimatedModal isOpen={showPending} onClose={() => setShowPending(false)} size="2xl" title="Pending security updates"
          subtitle={`${A.raw.asset?.name || 'This asset'} · ${pending ?? pendRows.length} waiting to install${manager ? ` · ${manager}` : ''}`}>
          <div className="px-5 py-4">
          {pendRows.some((r) => r.available)
            ? <GenericTable name="Pending security updates" max="max-h-[60vh]" headers={['Package', 'Installed', 'Available', 'From']} rows={pendRows.map((r) => [r.name, r.installed || '—', r.available || '—', r.from || '—'])} />
            : <GenericTable name="Pending security updates" max="max-h-[60vh]" headers={['Package', 'Advisory', 'Severity']} rows={pendRows.map((r) => [r.name, r.from || '—', r.severity || '—'])} />}
          {typeof pending === 'number' && pending > pendRows.length && <div className="text-[11px] text-[#8a95a1] mt-1.5">The scan named the first {pendRows.length} of {pending}.</div>}
          </div>
        </AnimatedModal>
      )}
    </div>
  );
}

export function SecurityCards({ A, review }: { A: any; review: Record<string, string[]> }) {
  const { pp, posture } = A.raw;
  const sp = dataOf(pp, 'security_products');
  const df = dataOf(pp, 'defender');
  const fwl = dataOf(pp, 'firewall');
  const blD = dataOf(pp, 'bitlocker');
  const bl = Array.isArray(blD) ? blD : isObj(blD) ? [blD] : [];
  const users = dataOf(pp, 'local_users');
  const groups = dataOf(pp, 'local_groups');
  const wu = dataOf(pp, 'windows_update');
  const su = dataOf(pp, 'security_updates') || dataOf(pp, 'sec_updates');
  const [showAccounts, setShowAccounts] = useState(false);
  const [showPatches, setShowPatches] = useState(false);
  const [patchView, setPatchView] = useState<'installed' | 'history'>('installed');
  const [openKb, setOpenKb] = useState<string | null>(null);
  const uh = dataOf(pp, 'update_history');   // Windows' own update history (same deep-probe section on agent + agentless)
  const patchRows = useMemo(() => windowsPatchRows(wu, pp?.recon?.windows?.hotfixes, uh), [wu, pp, uh]);
  const histRows = useMemo(() => updateHistoryRows(uh), [uh]);
  const histFailed = histRows.reduce((n, h) => n + (h.ok || h.result === 'Removed' ? 0 : h.times), 0);   // failed attempts, not rows
  const openPatches = (view: 'installed' | 'history') => { setPatchView(view); setOpenKb(null); setShowPatches(true); };
  const aq = useContext(AssetQ);
  const userL = useListSearch(LISTS.users, Array.isArray(users) ? users : []);
  if (isLinux(A.raw.asset)) return <LinuxSecurityCards A={A} review={review} />;   // after the hook, so hook order is stable
  const RL = ({ k }: { k: string }) => (review[k].length ? <div className="flex flex-wrap gap-1 mt-2">{review[k].map((t, i) => <Pill key={i} on={false} warn>{t}</Pill>)}</div> : null);
  const meta = (k: string, fallback?: string) => (review[k].length ? `${review[k].length} to review` : fallback);

  // Three balanced stacks (last card in each grows) so no card is left half-empty.
  return (
    <div className="flex flex-col gap-2.5">
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-2.5">
        <div className="flex flex-col gap-2.5">
          <Card title="Antivirus & EDR" warn={review.av.length > 0} meta={meta('av')}>
            {isObj(sp) ? (
              <>
                {(sp.antivirus || []).map((a: any, i: number) => <Row key={'a' + i} label={i === 0 ? 'Antivirus' : 'Also present'} value={<span className="inline-flex items-center gap-1.5"><span className={MONO + ' text-[11.5px]'}>{a.name}</span>{a.up_to_date != null && <span className="text-[10px] text-[#8a95a1]">{a.up_to_date ? 'up to date' : 'out of date'}</span>}</span>} title={a.state_hex ? `state ${a.state_hex}` : undefined} />)}
                {(sp.edr_xdr || []).map((e: any, i: number) => (
                  <React.Fragment key={'e' + i}>
                    <Row label={e.type || 'EDR'} value={e.product} mono />
                    <Row label="EDR service" value={<Pill on={!!e.running} warn={!e.running}>{e.service ? `${e.service} · ` : ''}{e.status || (e.running ? 'Running' : 'Stopped')}</Pill>} />
                  </React.Fragment>
                ))}
                {!(sp.edr_xdr || []).length && <Row label="EDR" value={sp.edr_present === false ? 'None detected' : null} />}
                {(sp.antivirus || []).some((a: any) => a.state_hex) && <Row label="AV state" value={(sp.antivirus || []).map((a: any) => a.state_hex).filter(Boolean).join(', ')} mono />}
                <Rest data={sp} used={['antivirus', 'edr_xdr', 'edr_present']} />
              </>
            ) : (
              <>
                <Row label="Antivirus" value={posture?.has_antivirus ? (posture.antivirus_products || []).join(', ') : null} />
                <Row label="EDR" value={posture?.has_edr ? (posture.edr_products || []).join(', ') : null} />
              </>
            )}
            <RL k="av" />
          </Card>

          <Card title="Disk encryption" warn={review.disk.length > 0} meta={meta('disk', bl.length ? `BitLocker · ${bl.length} volume${bl.length > 1 ? 's' : ''}` : undefined)}>
            {bl.length ? bl.map((v: any, i: number) => (
              <div key={i}>
                <Row label={`Volume ${v.mount_point || ''}`} value={words(v.volume_status)} mono />
                <Row label="Protection" value={v.protection_status != null ? <Pill on={/^on$/i.test(v.protection_status)} warn={/^off$/i.test(v.protection_status)}>{v.protection_status}</Pill> : null} />
                <Row label="Method" value={v.encryption_method ? String(v.encryption_method).replace(/^XtsAes(\d+)/i, 'XTS-AES $1').replace(/^Aes(\d+)/i, 'AES $1') : null} mono />
                <Row label="Encrypted" value={v.encryption_percentage != null ? `${v.encryption_percentage}%` : null} mono />
                <Rest data={v} used={['mount_point', 'volume_status', 'protection_status', 'encryption_method', 'encryption_percentage']} />
              </div>
            )) : <Muted>Disk encryption not collected</Muted>}
            <RL k="disk" />
          </Card>

          <WhatRunsHere posture={posture} className="flex-1" />
        </div>
        <div className="flex flex-col gap-2.5">
          <Card title="Defender" warn={review.defender.length > 0} meta={meta('defender', isObj(df) ? `${Object.keys(df).length} fields` : undefined)}>
            {isObj(df) ? (
              <>
                <Row label="Real-time protection" value={onOff(df.realtime_protection, true)} />
                <Row label="Antivirus engine" value={onOff(df.antivirus_enabled, true)} />
                <Row label="Antispyware" value={onOff(df.antispyware_enabled, true)} />
                <Row label="Signature age" value={df.signature_age_days != null ? `${df.signature_age_days} day${df.signature_age_days === 1 ? '' : 's'}` : null} mono />
                <Row label="Signatures" value={df.signature_version} mono />
                <Row label="Engine" value={df.engine_version} mono />
                <Row label="Tamper protection" value={onOff(df.tamper_protected, true)} />
                <Rest data={df} used={['realtime_protection', 'antivirus_enabled', 'antispyware_enabled', 'signature_age_days', 'signature_version', 'engine_version', 'tamper_protected']} />
              </>
            ) : <Muted>Defender status not collected</Muted>}
            <RL k="defender" />
          </Card>

          <Card title="Host firewall" className="flex-1" warn={review.firewall.length > 0} meta={meta('firewall', Array.isArray(fwl) ? `${fwl.length} profiles` : undefined)}>
            {Array.isArray(fwl) ? (
              <div className="flex flex-col gap-1.5">
                {fwl.map((p: any, i: number) => (
                  <div key={i} className="flex items-center justify-between rounded-lg border border-[#e8ecee] bg-[#fafbfc] px-2.5 py-1.5">
                    <div><div className="text-[12px] font-semibold text-[#0f1f2b]">{p.profile}</div><div className="text-[10px] text-[#8a95a1]">in {words(p.default_inbound || '—')} · out {words(p.default_outbound || '—')}</div></div>
                    {onOff(p.enabled, true)}
                  </div>
                ))}
              </div>
            ) : <Muted>Firewall profiles not collected</Muted>}
          </Card>
        </div>
        <div className="flex flex-col gap-2.5">
          <Card title="Update state" meta={wu ? 'Windows Update' : isObj(su) ? su.update_manager || 'Security updates' : undefined}>
            {isObj(wu) ? (
              <>
                <Row label="Last installed" value={wu.last_installed ? String(wu.last_installed).replace(/^(\d\d)\/(\d\d)\/(\d{4}).*/, '$3-$1-$2') : null} mono />
                <Row label="Days since patch" value={wu.days_since_last_patch} mono tone={typeof wu.days_since_last_patch === 'number' && wu.days_since_last_patch > 30 ? 'warn' : undefined} />
                <Row label="Hotfixes installed" value={has(wu.hotfix_count) || patchRows.length ? <SeeAll n={wu.hotfix_count ?? patchRows.length} open={showPatches && patchView === 'installed'} onToggle={patchRows.length ? () => (showPatches ? setShowPatches(false) : openPatches('installed')) : undefined} /> : null} />
                {histRows.length > 0 && <Row label="Update history" value={<SeeAll n={histRows.length} open={showPatches && patchView === 'history'} onToggle={() => (showPatches ? setShowPatches(false) : openPatches('history'))} />} />}
                {histFailed > 0 && <Row label="Failed install attempts" value={histFailed} mono tone="warn" />}
                <Row label="Last hotfix" value={wu.last_hotfix} mono />
                {Array.isArray(wu.recent_hotfixes) && wu.recent_hotfixes.length > 0 && (
                  <div className="mt-1.5 border-t border-[#f0f3f5] pt-1">
                    {wu.recent_hotfixes.map((h: any, i: number) => <div key={i} className={'flex justify-between gap-2 text-[10.5px] text-[#6b7787] ' + MONO}><span>{h.id}</span><span className="truncate">{h.type}</span><span>{String(h.installed || '').replace(/^(\d\d)\/(\d\d)\/(\d{4}).*/, '$3-$1-$2')}</span></div>)}
                  </div>
                )}
                <Rest data={wu} used={['last_installed', 'days_since_last_patch', 'hotfix_count', 'last_hotfix', 'recent_hotfixes', 'installed_hotfixes']} />
              </>
            ) : patchRows.length ? (
              <Row label="Hotfixes installed" value={<SeeAll n={patchRows.length} open={showPatches} onToggle={() => setShowPatches((v) => !v)} />} />
            ) : isObj(su) ? <Rest data={su} used={[]} /> : <Muted>Patch state not collected</Muted>}
          </Card>

          <Card title="Local users" card="users" className="flex-1" meta={<span>{Array.isArray(users) ? `${users.length} users` : ''}{Array.isArray(groups) ? ` · ${groups.length} groups` : ''}{(Array.isArray(users) || Array.isArray(groups)) && <a className="text-[#005B96] font-semibold cursor-pointer ml-2" onClick={() => setShowAccounts((v) => !v)}>{showAccounts ? 'Hide table' : 'Full table'}</a>}</span>}>
            {Array.isArray(users) ? (
              <>
                {users.length > 0 && <ListBar def={LISTS.users} list={userL} className="mb-2 [&_[data-smart-search]>div:first-child]:flex-wrap" sortMenu />}
                <ListEmpty def={LISTS.users} list={userL} />
                <div ref={userL.box} className="flex flex-wrap content-start gap-1.5">
                  {userL.rows.map((u: any, i: number) => (
                    <span key={i} title={[u.full_name, u.sid].filter(Boolean).join(' · ')} className={'text-[11.5px] rounded-md border px-2 py-[2px] ' + (u.disabled ? 'border-[#e8ecee] bg-[#fafbfc] text-[#6b7787]' : 'border-[#cfe0f0] bg-[#EFF5FA] text-[#0f1f2b] font-semibold')}>
                      <Spec spec={{ kind: 'user', value: u.name }}><Mark text={u.name} q={userL.q || aq} /></Spec>{u.disabled ? <span className="font-normal text-[#aeb8c2]"> disabled</span> : ''}{u.lockout ? <span className="font-semibold text-[#9a6410]"> locked</span> : ''}
                    </span>
                  ))}
                </div>
                <div className="text-[10.5px] text-[#8a95a1] mt-2">Administrators group membership is not collected by this scan.</div>
              </>
            ) : <Muted>Local accounts not collected</Muted>}
          </Card>
        </div>
      </div>
      {(patchRows.length > 0 || histRows.length > 0) && (
        <AnimatedModal isOpen={showPatches} onClose={() => { setShowPatches(false); setOpenKb(null); }} size="2xl" title={patchView === 'history' ? 'Windows update history' : 'Installed patches'}
          subtitle={`${A.raw.asset?.name || 'This asset'} · ${wu?.hotfix_count ?? patchRows.length} installed${wu?.last_installed ? ` · last on ${String(wu.last_installed).replace(/^(\d\d)\/(\d\d)\/(\d{4}).*/, '$3-$1-$2')}` : ''}${histRows.length ? ` · ${histRows.length} in Windows' update history` : ''}`}>
          {openKb && A.raw.asset?.id ? (() => {
            const row = patchRows.find((r) => r.id === openKb);
            return <PatchDetail assetId={A.raw.asset.id} kb={openKb} installed={row?.installed} kind={row?.kind || row?.type} windowsName={row?.name} failed={row?.failed} osBuild={A.raw.asset?.os_build || pp?.recon?.windows?.os_build} onBack={() => setOpenKb(null)} />;
          })() : (
            <div className="px-5 py-4">
              {histRows.length > 0 && (
                <div role="tablist" className="mb-3 inline-flex rounded-lg border border-[#e8ecee] bg-[#fafbfc] p-0.5 text-[11.5px] font-semibold">
                  {([['installed', `Installed patches · ${patchRows.length}`], ['history', `Update history · ${histRows.length}${histFailed ? ` · ${histFailed} failed attempt${histFailed === 1 ? "" : "s"}` : ''}`]] as const).map(([v, label]) => (
                    <button key={v} type="button" role="tab" aria-selected={patchView === v} data-patch-view={v} onClick={() => setPatchView(v)}
                      className={'rounded-md px-3 py-1 ' + (patchView === v ? 'bg-white text-[#0f1f2b] shadow-sm' : 'text-[#6b7787]')}>{label}</button>
                  ))}
                </div>
              )}
              {patchView === 'history' && histRows.length > 0 ? (
                <>
                  <div className="text-[11px] text-[#8a95a1] mb-1.5">Everything Windows Update recorded on this PC, newest first: Windows, .NET, Defender, drivers and Store apps, including installs that failed.</div>
                  <GenericTable name="Update history" max="max-h-[60vh]" headers={['Date', 'Update', 'Kind', 'Result']}
                    rows={histRows.map((h) => [<span key={h.title + h.date + 'd'} className="whitespace-nowrap">{h.date || '—'}</span>, h.times > 1 ? `${h.title} (×${h.times})` : h.title, h.kind || '—',
                      <span key={h.title + h.date + h.result} className={'font-semibold ' + (h.ok ? 'text-[#1a7f4b]' : h.result === 'Removed' ? 'text-[#6b7787]' : 'text-[#b42318]')}>{h.result}</span>])} />
                </>
              ) : (
                <>
                  {!isFullPatchList(wu, patchRows) && <div className="text-[11px] text-[#9a6410] mb-1.5">This device's last scan{A.raw.asset?.last_seen_at ? ` (${String(A.raw.asset.last_seen_at).slice(0, 10)})` : ''} kept only the latest {patchRows.length} of {wu?.hotfix_count} patches. The next credentialed scan stores the full list.</div>}
                  <div className="text-[11px] text-[#8a95a1] mb-1.5">KB = the number Microsoft gives each update. The name comes from this PC's own Windows Update history. Click a patch to see what it is, why Microsoft released it, what it fixed, and what it fixed on this device.</div>
                  <GenericTable name="Installed patches" max="max-h-[60vh]" headers={['KB', 'Name', 'Kind', 'Installed', 'Details']}
                    rows={patchRows.map((r) => [r.id, <span key={r.id + 'n'}>{A.raw.asset?.id ? <PatchName assetId={A.raw.asset.id} kb={r.id} windowsName={r.name} /> : (r.name || '—')}{r.failed ? <span className="text-[#9a6410]"> · {r.failed} failed attempt{r.failed === 1 ? '' : 's'} before it installed</span> : null}</span>, r.kind || r.type || '—', r.installed || '—',
                      <span key={r.id} className="flex gap-3 whitespace-nowrap"><button type="button" data-kb-open={r.id} onClick={() => setOpenKb(r.id)} className="text-[#005B96] font-semibold">What it fixed →</button><a href={catalogUrl(r.id)} target="_blank" rel="noopener noreferrer" className="text-[#6b7787]">Catalog ↗</a></span>])} />
                </>
              )}
            </div>
          )}
        </AnimatedModal>
      )}
      {showAccounts && (
        <Card title="Local accounts" span={3} meta={<a className="text-[#005B96] font-semibold cursor-pointer" onClick={() => setShowAccounts(false)}>Hide table</a>}>
          <div className="grid lg:grid-cols-2 gap-2">
            {Array.isArray(users) && <UsersTable rows={users.map((u: any) => [u.full_name || '—', u.name || '—', u.sid || '—', u.lockout ? '✓' : '✗', u.disabled ? '✓' : '✗'])} />}
            {Array.isArray(groups) && <GenericTable name="Local groups" headers={['Group', 'Description']} rows={groups.map((g: any) => [g.name || '—', g.description || '—'])} />}
          </div>
        </Card>
      )}
    </div>
  );
}

// Sections each curated host card owns (only when the data has the shape it renders).
export function claimedKeys(pp: any, linux = false): Set<string> {
  const c = new Set<string>();
  const d = (k: string) => dataOf(pp, k);
  // The Linux security cards own these sections (any data shape they render).
  if (linux) ['firewall', 'apparmor', 'selinux', 'ssh_config', 'sshd', 'sudoers', 'users'].forEach((k) => has(d(k)) && c.add(k));
  ['cpu', 'memory', 'storage', 'firmware', 'os', 'scheduled_tasks', 'security_products', 'defender', 'windows_update', 'packages', 'pkg', 'security_updates', 'sec_updates'].forEach((k) => isObj(d(k)) && c.add(k));
  if (isObj(d('gpu')) || Array.isArray(d('gpu'))) c.add('gpu');
  if (Array.isArray(d('network')) || (isObj(d('network')) && Array.isArray(d('network').interfaces))) c.add('network');
  if (serviceRows(d('services')).length) c.add('services');
  ['shares', 'firewall', 'local_users', 'local_groups'].forEach((k) => Array.isArray(d(k)) && c.add(k));
  if (isObj(d('bitlocker')) || Array.isArray(d('bitlocker'))) c.add('bitlocker');
  ['virtualization', 'virt', 'docker', 'podman'].forEach((k) => sec(pp, k) && c.add(k));
  return c;
}

