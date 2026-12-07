'use client';

/** Traffic: "Who is using the network?" from NetFlow / IPFIX / sFlow sent by routers, switches and firewalls.
 * Summary + chart first, the top-10 lists below, filters and settings tucked away. */
import { useMemo, useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { ArrowDown, ArrowUp, Bot, ChevronDown, Globe, RefreshCw, Sparkles, Waypoints, X } from 'lucide-react';
import { fmtBytes, netflowApi, type FlowFilters, type FlowHost, type FlowSummary } from '@/lib/netflowApi';
import { networkMapApi } from '@/lib/networkMapApi';
import { fmtBps } from '@/lib/netmonApi';
import { CARD_SHADOW, Empty, Loading } from '../../dashboard/_components/kit';
import { ago } from './Alarms';

const WINDOWS = [{ h: 1, label: 'Last hour' }, { h: 6, label: '6 hours' }, { h: 24, label: '24 hours' }, { h: 168, label: '7 days' },
  { h: 720, label: '30 days' }, { h: 8760, label: '1 year' }];
const STEP_S = { raw: 300, hour: 3600, day: 86400 } as const;   // one chart point: a 5-minute bucket, an hour or a day
const errText = (e: unknown) => { const d = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail; return typeof d === 'string' ? d : 'Something went wrong. Try again.'; };
const pct = (n: number, d: number) => (d > 0 ? `${Math.round((n / d) * 100)}%` : '—');
// short axis labels that never wrap (non-breaking space): "300 Mbps", "1.5 Gbps", "0"
const axisBps = (v: number) => {
  if (!v) return '0';
  const [d, u] = v >= 1e9 ? [1e9, 'Gbps'] : v >= 1e6 ? [1e6, 'Mbps'] : v >= 1e3 ? [1e3, 'kbps'] : [1, 'bps'];
  const n = v / d;
  return `${n >= 10 ? Math.round(n) : +n.toFixed(1)} ${u}`;
};
// round axis values: 0, 100, 200, 300, 400 Mbps rather than 0, 95, 190, 285
const niceTicks = (max: number) => {
  if (!(max > 0)) return [0];
  const raw = max / 4, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((x) => x >= raw)!;
  return Array.from({ length: Math.ceil(max / step) + 1 }, (_, i) => i * step);
};
// time ticks on whole hours / days, never 11:55 PM or 03:50 AM
const timeTicks = (from: number, to: number) => {
  const span = to - from, H = 3_600_000;
  const step = span <= 2 * H ? H / 6 : span <= 8 * H ? H : span <= 26 * H ? 3 * H : 24 * H;
  const start = new Date(from);
  if (step >= 24 * H) start.setHours(0, 0, 0, 0); else start.setMinutes(0, 0, 0);
  const out: number[] = [];
  for (let t = start.getTime(); t <= to; t += step) if (t >= from) out.push(t);
  return out;
};

export default function Traffic() {
  const [f, setF] = useState<FlowFilters>({ hours: 24 });
  const [more, setMore] = useState(false);
  const [limit, setLimit] = useState(10);
  const status = useQuery({ queryKey: ['netflow', 'status'], queryFn: () => netflowApi.status().then((r) => r.data) });
  const sum = useQuery({ queryKey: ['netflow', 'summary', f, limit], queryFn: () => netflowApi.summary({ ...f, limit }).then((r) => r.data), refetchInterval: 5 * 60_000 });
  const map = useQuery({ queryKey: ['network-map'], queryFn: () => networkMapApi.get().then((r) => r.data), staleTime: 60_000 });
  const assets = useMemo(() => (map.data?.nodes ?? []).filter((n) => n.asset_id).sort((a, b) => a.name.localeCompare(b.name)), [map.data]);
  const s = sum.data;
  const noData = status.data && !status.data.last_bucket;
  const filtered = !!(f.exporter_id || f.asset_id || f.subnet);

  return (
    <div className="flex flex-col gap-3">
      <header className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="m-0 !text-[15px] font-semibold text-[#0F172A]">Who is using the network?</h2>
          <p className="m-0 mt-0.5 max-w-[760px] text-[12.5px] text-[#64748B]">Traffic reported by your routers, switches and firewalls (NetFlow, IPFIX or sFlow), matched to the devices in your inventory.
            {status.data?.last_bucket && <> Last data {ago(status.data.last_bucket)}.</>}</p>
        </div>
        <button type="button" onClick={() => { void sum.refetch(); void status.refetch(); }} disabled={sum.isFetching}
          className="inline-flex h-9 items-center gap-1.5 rounded-[10px] border border-[#D7DCE3] bg-white px-3 text-[12.5px] font-medium text-[#334155] hover:bg-[#F8FAFC] disabled:opacity-60">
          <RefreshCw size={14} className={sum.isFetching ? 'animate-spin' : ''} aria-hidden />Refresh</button>
      </header>

      {noData ? <SetupHelp ports={status.data!.ports} /> : (<>
        <section className={`flex flex-wrap items-center gap-2 rounded-[14px] bg-white px-4 py-3 ${CARD_SHADOW}`} aria-label="Filters">
          <div className="inline-flex rounded-[10px] bg-[#F1F5F9] p-0.5" role="tablist" aria-label="Time window">
            {WINDOWS.map((w) => <button key={w.h} type="button" role="tab" aria-selected={f.hours === w.h} onClick={() => setF({ ...f, hours: w.h })}
              className={`h-8 rounded-[8px] px-3 text-[12px] font-medium ${f.hours === w.h ? 'bg-white text-[#0F172A] shadow-sm' : 'text-[#64748B]'}`}>{w.label}</button>)}
          </div>
          <button type="button" onClick={() => setMore(!more)} aria-expanded={more} className="inline-flex h-8 items-center gap-1 rounded-[8px] px-2 text-[12px] font-medium text-[#28578F] hover:bg-[#F1F5F9]">
            More filters{filtered ? ' (on)' : ''}<ChevronDown size={14} className={more ? 'rotate-180' : ''} aria-hidden /></button>
          {filtered && <button type="button" onClick={() => setF({ hours: f.hours })} className="text-[12px] text-[#64748B] underline">Clear filters</button>}
          {more && <div className="flex w-full flex-wrap gap-3 pt-1">
            <Pick label="Reported by device" value={f.exporter_id} onChange={(v) => setF({ ...f, exporter_id: v })}
              options={(status.data?.exporters ?? []).filter((x) => x.asset_id).map((x) => ({ id: x.asset_id!, name: x.name ?? x.ip ?? '' }))} />
            <Pick label="Only traffic of" value={f.asset_id} onChange={(v) => setF({ ...f, asset_id: v })} options={assets.map((a) => ({ id: a.asset_id!, name: `${a.name}${a.ip ? ` (${a.ip})` : ''}` }))} />
            <label className="flex flex-col gap-1 text-[12px] font-medium text-[#334155]">Subnet
              <input defaultValue={f.subnet} placeholder="e.g. 10.1.2.0/24" onBlur={(e) => setF({ ...f, subnet: e.target.value.trim() || undefined })}
                onKeyDown={(e) => { if (e.key === 'Enter') setF({ ...f, subnet: (e.target as HTMLInputElement).value.trim() || undefined }); }}
                className="h-9 w-44 rounded-[9px] border border-[#D7DCE3] px-2.5 text-[12.5px] font-normal" /></label>
          </div>}
        </section>

        {sum.isLoading ? <div className={`rounded-[14px] bg-white p-6 ${CARD_SHADOW}`}><Loading rows={6} note="Adding up the traffic…" /></div>
          : sum.isError ? <p role="alert" className="m-0 rounded-[12px] bg-[#FEF2F2] px-4 py-3 text-[13px] text-[#991B1B]">{errText(sum.error)}</p>
          : s && s.totals.bytes === 0 ? <div className={`rounded-[14px] bg-white p-6 ${CARD_SHADOW}`}>
              <Empty icon={<Waypoints size={18} />} title="No traffic in this window" body={filtered ? 'Nothing matches these filters. Widen the time window or clear the filters.' : 'Your devices sent no flow data in this time window. Pick a longer window, or check that they still export to CAIVA.'} /></div>
          : s && <Report s={s} limit={limit} setLimit={setLimit} />}
      </>)}
      <Advanced ports={status.data?.ports} days={status.data?.retention_days} proxies={status.data?.proxy_sources ?? []}
        assets={assets.map((a) => ({ id: a.asset_id!, name: `${a.name}${a.ip ? ` (${a.ip})` : ''}` }))} />
    </div>
  );
}

function Report({ s, limit, setLimit }: { s: FlowSummary; limit: number; setLimit: (n: number) => void }) {
  const t = s.totals;
  const secs = STEP_S[s.resolution ?? 'raw'];
  const chart = s.series.map((p) => ({ t: new Date(p.ts).getTime(), total: (p.bytes * 8) / secs, internet: (p.internet * 8) / secs }));
  const yTicks = niceTicks(Math.max(0, ...chart.map((p) => p.total)));
  const xTicks = chart.length ? timeTicks(chart[0].t, chart[chart.length - 1].t) : [];
  const short = chart.length > 1 && chart[chart.length - 1].t - chart[0].t < s.hours * 3_600_000 * 0.8;   // picked 30 days, have 1
  const multiDay = chart.length > 1 && chart[chart.length - 1].t - chart[0].t > 26 * 3_600_000;   // labels follow the data, not the window picked
  const [tab, setTab] = useState<'source' | 'destination' | 'conversation' | 'protocol' | 'device' | 'interface'>('source');
  return (<>
    <section className="grid grid-cols-2 gap-3 lg:grid-cols-4" aria-label="Summary">
      <Kpi label="All traffic" value={fmtBytes(t.bytes)} sub={`${Math.round(t.flows).toLocaleString()} connections`} />
      <Kpi label="Downloaded from the Internet" icon={<ArrowDown size={13} aria-hidden />} value={fmtBytes(t.inbound)} sub={`${pct(t.inbound, t.bytes)} of all traffic`} />
      <Kpi label="Uploaded to the Internet" icon={<ArrowUp size={13} aria-hidden />} value={fmtBytes(t.outbound)} sub={`${pct(t.outbound, t.bytes)} of all traffic`} />
      <Kpi label="Inside your network" value={fmtBytes(t.internal)} sub={`${pct(t.internal, t.bytes)} device to device`} />
    </section>

    <section className={`rounded-[14px] bg-white p-4 ${CARD_SHADOW}`}>
      <h3 className="m-0 !text-[13.5px] font-semibold text-[#0F172A]">Traffic over time</h3>
      <p className="m-0 mb-2 text-[11.5px] text-[#64748B]">{s.resolution === 'day' ? 'Daily averages' : s.resolution === 'hour' ? 'Hourly averages' : 'Average speed per 5 minutes'}: all traffic and the part going to or from the Internet.{s.resolution && s.resolution !== 'raw' ? ' Longer windows use averages so years of history stay fast; the last hour may not be in yet.' : ''}
        {short && <> History starts {new Date(chart[0].t).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })}: CAIVA has only collected traffic since then.</>}</p>
      <div className="h-[220px]" role="img" aria-label="Traffic over time chart">
        <ResponsiveContainer width="100%" height="100%">
          <AreaChart data={chart} margin={{ top: 10, right: 16, bottom: 0, left: 4 }}>
            <CartesianGrid stroke="#EEF1F5" vertical={false} />
            <XAxis dataKey="t" type="number" scale="time" domain={['dataMin', 'dataMax']} tick={{ fontSize: 11, fill: '#64748B' }} tickLine={false}
              axisLine={{ stroke: '#E2E8F0' }} ticks={xTicks} interval="preserveStartEnd" minTickGap={24} tickMargin={6}
              tickFormatter={(v: number) => new Date(v).toLocaleString(undefined, multiDay ? { day: 'numeric', month: 'short' } : { hour: 'numeric', minute: '2-digit' })} />
            <YAxis tick={{ fontSize: 11, fill: '#64748B' }} width={68} ticks={yTicks} domain={[0, yTicks[yTicks.length - 1]]} tickLine={false} axisLine={false} tickFormatter={axisBps} />
            <Tooltip formatter={(v, n) => [fmtBps(Number(v)), n === 'total' ? 'All traffic' : 'Internet']} labelFormatter={(v) => new Date(Number(v)).toLocaleString()} />
            <Area type="monotone" dataKey="total" stroke="#28578F" fill="#28578F" fillOpacity={0.12} strokeWidth={2} name="total" />
            <Area type="monotone" dataKey="internet" stroke="#0EA5E9" fill="#0EA5E9" fillOpacity={0.12} strokeWidth={2} name="internet" />
          </AreaChart>
        </ResponsiveContainer>
      </div>
      <p className="m-0 mt-1 flex gap-4 text-[11.5px] text-[#475569]"><span className="inline-flex items-center gap-1.5"><i className="h-2 w-3 rounded-sm bg-[#28578F]" />All traffic</span>
        <span className="inline-flex items-center gap-1.5"><i className="h-2 w-3 rounded-sm bg-[#0EA5E9]" />Internet</span></p>
    </section>

    <div className="grid gap-3 xl:grid-cols-2">
      <Card title="Top users of your Internet link" sub="Your devices that send and receive the most to and from the Internet.">
        <Table rows={s.internet_talkers.map((r) => ({ name: r.asset?.name ?? r.ips[0], sub: r.ips.join(', '), href: r.asset ? `/assets/${r.asset.id}` : undefined, bytes: r.bytes }))}
          total={t.inbound + t.outbound} empty="No device talked to the Internet in this window." />
      </Card>
      <Card title="Busiest applications" sub="By the service port (for example HTTPS = 443).">
        <Table rows={s.by_application.map((r) => ({ name: r.name, bytes: r.bytes }))} total={t.bytes} empty="No application traffic." />
      </Card>
    </div>

    <section className={`overflow-hidden rounded-[14px] bg-white ${CARD_SHADOW}`}>
      <div className="flex flex-wrap items-center gap-2 border-b border-[#EEF1F5] px-4 py-3">
        <h3 className="m-0 mr-2 !text-[13.5px] font-semibold text-[#0F172A]">Top talkers</h3>
        <div className="inline-flex flex-wrap rounded-[10px] bg-[#F1F5F9] p-0.5" role="tablist" aria-label="Group traffic by">
          {([['source', 'Senders'], ['destination', 'Receivers'], ['conversation', 'Conversations'], ['protocol', 'Protocols'], ['device', 'Reporting devices'], ['interface', 'Ports']] as const).map(([k, l]) => (
            <button key={k} type="button" role="tab" aria-selected={tab === k} onClick={() => setTab(k)}
              className={`h-8 rounded-[8px] px-3 text-[12px] font-medium ${tab === k ? 'bg-white text-[#0F172A] shadow-sm' : 'text-[#64748B]'}`}>{l}</button>))}
        </div>
        <button type="button" onClick={() => setLimit(limit === 10 ? 50 : 10)} className="ml-auto text-[12px] font-semibold text-[#28578F] underline">{limit === 10 ? 'Show top 50' : 'Show top 10'}</button>
      </div>
      <div className="p-4">
        {tab === 'source' ? <Table rows={s.by_source.map(hostRow)} total={t.bytes} />
          : tab === 'destination' ? <Table rows={s.by_destination.map(hostRow)} total={t.bytes} />
          : tab === 'conversation' ? <Table rows={s.by_conversation.map((r) => ({ name: `${label(r.src)} → ${label(r.dst)}`, sub: `${r.src.ip} → ${r.dst.ip}`, bytes: r.bytes, internet: r.src.internet || r.dst.internet }))} total={t.bytes} />
          : tab === 'protocol' ? <Table rows={s.by_protocol.map((r) => ({ name: r.name, bytes: r.bytes }))} total={t.bytes} />
          : tab === 'device' ? <Table rows={s.by_device.map((r) => ({ name: r.name ?? r.ip ?? '?', sub: r.ip ?? undefined, href: r.asset_id ? `/assets/${r.asset_id}` : undefined, bytes: r.bytes }))} total={t.bytes} />
          : <Table rows={s.by_interface.map((r) => ({ name: `${r.device ?? 'Device'} · ${r.if_name ?? `ifIndex ${r.if_index}`}`, sub: r.direction === 'in' ? 'traffic coming in on this port' : 'traffic going out of this port', bytes: r.bytes }))} total={t.bytes} />}
        <p className="m-0 mt-2 text-[11.5px] text-[#64748B]">Devices only report their busiest conversations in detail; the rest is counted in the totals.</p>
      </div>
    </section>
    <NewDestinations hours={s.hours} />
    <AiServices hours={s.hours} />
  </>);
}

const label = (h: FlowHost) => h.asset?.name ?? h.ip ?? '?';
const hostRow = (r: FlowHost & { bytes: number }) => ({ name: label(r), sub: r.asset ? r.ip ?? undefined : r.internet ? 'Internet address' : 'Not in your inventory', href: r.asset ? `/assets/${r.asset.id}` : undefined, bytes: r.bytes, internet: r.internet });

type Row = { name: string; sub?: string; href?: string; bytes: number; internet?: boolean };

function Table({ rows, total, empty = 'Nothing to show.' }: { rows: Row[]; total: number; empty?: string }) {
  const [asc, setAsc] = useState(false);
  const [by, setBy] = useState<'bytes' | 'name'>('bytes');
  if (!rows.length) return <p className="m-0 rounded-[10px] bg-[#F8FAFC] px-3 py-2 text-[12px] text-[#64748B]">{empty}</p>;
  const sorted = [...rows].sort((a, b) => (by === 'bytes' ? a.bytes - b.bytes : a.name.localeCompare(b.name)) * (asc ? 1 : -1));
  const max = Math.max(...rows.map((r) => r.bytes), 1);
  const sortBtn = (k: 'bytes' | 'name', l: string) => (
    <button type="button" onClick={() => { if (by === k) setAsc(!asc); else { setBy(k); setAsc(k === 'name'); } }} className="font-semibold"
      aria-label={`Sort by ${l}`}>{l}{by === k ? (asc ? ' ▲' : ' ▼') : ''}</button>);
  return (
    <table className="w-full table-fixed border-collapse text-[12.5px]">
      <thead><tr className="text-left text-[11.5px] text-[#64748B]">
        <th className="pb-1.5 font-normal" aria-sort={by === 'name' ? (asc ? 'ascending' : 'descending') : 'none'}>{sortBtn('name', 'Name')}</th>
        <th className="w-[38%] pb-1.5 text-right font-normal" aria-sort={by === 'bytes' ? (asc ? 'ascending' : 'descending') : 'none'}>{sortBtn('bytes', 'Data')}</th></tr></thead>
      <tbody>{sorted.map((r, i) => (
        <tr key={`${r.name}-${i}`} className="border-t border-[#F1F5F9]">
          <td className="py-1.5 pr-2"><span className="flex min-w-0 items-center gap-1.5">
            {r.internet && <Globe size={13} className="shrink-0 text-[#0EA5E9]" aria-label="Internet" />}
            {r.href ? <Link href={r.href} className="truncate font-medium text-[#0F172A] hover:text-[#28578F] hover:underline" title={r.name}>{r.name}</Link>
              : <span className="truncate font-medium text-[#0F172A]" title={r.name}>{r.name}</span>}</span>
            {r.sub && <span className="block truncate text-[11px] text-[#64748B]" title={r.sub}>{r.sub}</span>}</td>
          <td className="py-1.5"><span className="flex items-center justify-end gap-2">
            <span className="hidden h-1.5 flex-1 overflow-hidden rounded-full bg-[#EEF2F7] sm:block" aria-hidden><span className="block h-full rounded-full bg-[#28578F]" style={{ width: `${(r.bytes / max) * 100}%` }} /></span>
            <span className="w-[70px] text-right tabular-nums text-[#0F172A]">{fmtBytes(r.bytes)}</span>
            <span className="w-[38px] text-right tabular-nums text-[11px] text-[#64748B]">{pct(r.bytes, total)}</span></span></td>
        </tr>))}</tbody>
    </table>);
}

function NewDestinations({ hours }: { hours: number }) {
  const q = useQuery({ queryKey: ['netflow', 'new', hours], queryFn: () => netflowApi.newDestinations(Math.min(Math.max(hours, 24), 720)).then((r) => r.data.items) });
  const items = (q.data ?? []).filter((x) => !x.learning);
  const learning = (q.data ?? []).length - items.length;
  return (
    <Card title="New Internet destinations" sub="Addresses on the Internet that one of your devices talked to for the first time. Usually harmless (a new update server), sometimes worth a look.">
      {q.isLoading ? <Loading rows={2} /> : !items.length
        ? <p className="m-0 rounded-[10px] bg-[#F8FAFC] px-3 py-2 text-[12px] text-[#64748B]">No new destinations.{learning ? ` CAIVA is still learning the normal traffic of some devices (first day); ${learning} address${learning === 1 ? '' : 'es'} recorded quietly.` : ''}</p>
        : <ul className="m-0 flex list-none flex-col gap-1.5 p-0">{items.slice(0, 20).map((x) => (
          <li key={`${x.src_ip}-${x.dst_ip}`} className="flex flex-wrap items-center gap-2 rounded-[10px] border border-[#EEF1F5] px-3 py-2 text-[12.5px]">
            <Sparkles size={14} className="text-[#28578F]" aria-hidden />
            <b className="text-[#0F172A]">{x.asset?.name ?? x.src_ip}</b><span className="text-[#64748B]">→</span><span className="font-mono text-[12px]">{x.dst_ip}</span>
            <span className="ml-auto text-[11.5px] text-[#64748B]">{fmtBytes(x.bytes)} · first seen {ago(x.first_seen)}</span></li>))}</ul>}
    </Card>);
}

function AiServices({ hours }: { hours: number }) {
  const q = useQuery({ queryKey: ['netflow', 'ai', hours], queryFn: () => netflowApi.ai(Math.min(Math.max(hours, 24), 2160)).then((r) => r.data) });
  if (q.data && !q.data.enabled) return null;
  const rows = q.data?.services ?? [];
  const total = rows.reduce((n, r) => n + r.bytes, 0);
  return (
    <Card title="AI services" sub="Cloud AI services your devices talked to, matched by the addresses those services use. Shared cloud addresses make each match likely, not certain; a web-proxy log confirms it. Approve or reject them in AI inventory.">
      {q.isLoading ? <Loading rows={2} /> : q.isError ? <p role="alert" className="m-0 text-[12px] text-[#991B1B]">{errText(q.error)}</p>
        : <Table rows={rows.map((r) => {
          const names = r.devices.map((d) => d.asset?.name ?? d.ip);
          return { name: `${r.name ?? r.key}${r.provider ? ` · ${r.provider}` : ''}`, href: '/assets?tab=ai', bytes: r.bytes,
            sub: `${r.devices.length} device${r.devices.length === 1 ? '' : 's'}: ${names.slice(0, 3).join(', ')}${names.length > 3 ? ` and ${names.length - 3} more` : ''}${r.last_seen ? ` · last ${ago(r.last_seen)}` : ''}` };
        })} total={total} empty="No device talked to a known cloud AI service in this window." />}
    </Card>);
}

function SetupHelp({ ports }: { ports: { netflow: number; sflow: number } }) {
  return (
    <section className={`rounded-[14px] bg-white p-6 ${CARD_SHADOW}`}>
      <Empty icon={<Waypoints size={18} />} title="No traffic data yet"
        body="Routers, switches and firewalls can report who talks to whom: that report is called NetFlow (Cisco and most routers), IPFIX (the standard version) or sFlow (most switches). Turn it on and point it at CAIVA." />
      <ol className="mx-auto mt-3 flex max-w-[720px] flex-col gap-2 pl-5 text-[12.5px] text-[#334155]">
        <li>Make sure the device is in your inventory with its IP address (CAIVA only accepts reports from known devices).</li>
        <li>On the device, send flows to the CAIVA server: NetFlow / IPFIX to UDP port <b>{ports.netflow}</b>, sFlow to UDP port <b>{ports.sflow}</b>. Cisco IOS example:
          <pre className="mt-1 overflow-x-auto rounded-[8px] bg-[#0F172A] p-3 text-[11.5px] leading-5" style={{ color: '#E2E8F0' }}>{`flow exporter CAIVA
 destination <CAIVA server IP>
 transport udp ${ports.netflow}
flow monitor CAIVA-MON
 exporter CAIVA
 record netflow ipv4 original-input
interface GigabitEthernet0/0
 ip flow monitor CAIVA-MON input`}</pre></li>
        <li>Your CAIVA administrator starts the flow collector once on the server: <code className="rounded bg-[#F1F5F9] px-1">python -m grc.modules.netflow.receiver</code>.</li>
        <li>Data appears here within 5 to 10 minutes.</li>
      </ol>
    </section>);
}

function Advanced({ ports, days, proxies, assets }: { ports?: { netflow: number; sflow: number }; days?: number;
  proxies: { asset_id: number; name: string | null }[]; assets: { id: number; name: string }[] }) {
  const qc = useQueryClient();
  const [v, setV] = useState<number | null>(null);
  const save = useMutation({ mutationFn: (d: number) => netflowApi.saveRetention(d), onSuccess: () => qc.invalidateQueries({ queryKey: ['netflow'] }) });
  const saveProxies = useMutation({ mutationFn: (ids: number[]) => netflowApi.saveProxySources(ids), onSuccess: () => qc.invalidateQueries({ queryKey: ['netflow'] }) });
  const ids = proxies.map((p) => p.asset_id);
  return (
    <details className={`rounded-[14px] bg-white px-4 py-3 ${CARD_SHADOW}`}>
      <summary className="cursor-pointer text-[12.5px] font-semibold text-[#334155]">Settings and how to send traffic data</summary>
      <div className="mt-3 flex flex-wrap items-end gap-3 text-[12.5px]">
        <label className="flex flex-col gap-1 font-medium text-[#334155]">Keep traffic history for
          <span className="flex items-center gap-1.5"><input type="number" min={1} max={90} value={v ?? days ?? 7} onChange={(e) => setV(Number(e.target.value))}
            className="h-9 w-20 rounded-[9px] border border-[#D7DCE3] px-2.5 font-normal" /><span className="font-normal text-[#64748B]">days (1 to 90)</span></span></label>
        <button type="button" disabled={save.isPending || v == null} onClick={() => v != null && save.mutate(v)} style={{ color: '#fff' }}
          className="h-9 rounded-[10px] bg-[#28578F] px-3.5 text-[12.5px] font-semibold hover:bg-[#1F4673] disabled:opacity-60">{save.isPending ? 'Saving…' : 'Save'}</button>
        {save.isSuccess && <span role="status" className="text-[#166534]">Saved.</span>}
        {save.isError && <span role="alert" className="text-[#991B1B]">{errText(save.error)}</span>}
      </div>
      <div className="mt-3 flex flex-col gap-1.5 text-[12.5px]">
        <span className="flex items-center gap-1.5 font-medium text-[#334155]"><Bot size={14} aria-hidden />Web proxies that send their access log (syslog)</span>
        <span className="text-[12px] text-[#64748B]">Zscaler, Netskope (CEF) or Squid. CAIVA keeps only visits to cloud AI services, as a daily count per person and service; every other line is dropped and no web address is stored.</span>
        <div className="flex flex-wrap items-end gap-2">
          {proxies.map((p) => (
            <span key={p.asset_id} className="inline-flex h-8 items-center gap-1 rounded-full bg-[#F1F5F9] pl-3 pr-1 text-[12px] text-[#0F172A]">{p.name ?? `#${p.asset_id}`}
              <button type="button" aria-label={`Stop reading ${p.name ?? 'this device'} as a proxy`} disabled={saveProxies.isPending}
                onClick={() => saveProxies.mutate(ids.filter((i) => i !== p.asset_id))} className="rounded-full p-1 text-[#64748B] hover:bg-white"><X size={12} aria-hidden /></button></span>))}
          <select value="" aria-label="Add a web proxy" disabled={saveProxies.isPending}
            onChange={(e) => { const id = Number(e.target.value); if (id && !ids.includes(id)) saveProxies.mutate([...ids, id]); }}
            className="h-8 max-w-[260px] rounded-[9px] border border-[#D7DCE3] bg-white px-2 text-[12.5px]">
            <option value="">Add a proxy…</option>{assets.filter((a) => !ids.includes(a.id)).map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</select>
        </div>
        {saveProxies.isError && <span role="alert" className="text-[#991B1B]">{errText(saveProxies.error)}</span>}
      </div>
      {ports && <p className="m-0 mt-2 text-[12px] text-[#64748B]">Devices send NetFlow v5 / v9 and IPFIX to UDP {ports.netflow} and sFlow v5 to UDP {ports.sflow} on the CAIVA server.
        Devices at a branch can send to the CAIVA agent there instead (Sites tab).</p>}
    </details>);
}

function Card({ title, sub, children }: { title: string; sub: string; children: React.ReactNode }) {
  return (<section className={`rounded-[14px] bg-white p-4 ${CARD_SHADOW}`}>
    <h3 className="m-0 !text-[13.5px] font-semibold text-[#0F172A]">{title}</h3>
    <p className="m-0 mb-3 text-[11.5px] text-[#64748B]">{sub}</p>{children}</section>);
}

function Kpi({ label, value, sub, icon }: { label: string; value: string; sub: string; icon?: React.ReactNode }) {
  return (<div className={`rounded-[14px] bg-white px-4 py-3 ${CARD_SHADOW}`}>
    <span className="flex items-center gap-1 text-[12px] font-semibold text-[#334155]">{icon}{label}</span>
    <b className="mt-1 block text-[22px] leading-none tabular-nums text-[#0F172A]">{value}</b>
    <span className="text-[11.5px] text-[#64748B]">{sub}</span></div>);
}

function Pick({ label, value, onChange, options }: { label: string; value?: number; onChange: (v?: number) => void; options: { id: number; name: string }[] }) {
  return (<label className="flex flex-col gap-1 text-[12px] font-medium text-[#334155]">{label}
    <select value={value ?? ''} onChange={(e) => onChange(e.target.value ? Number(e.target.value) : undefined)}
      className="h-9 max-w-[260px] rounded-[9px] border border-[#D7DCE3] bg-white px-2 text-[12.5px] font-normal">
      <option value="">All</option>{options.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}</select></label>);
}
