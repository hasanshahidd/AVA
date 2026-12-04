'use client';

/** Performance tab of the drawer (DBA Dash "Performance" / PerformanceMonitor style): stacked charts for one
 * login over 1h/6h/24h/7d with an optional 15 s "Live" sampler. Chart components are exported for Custom views.
 * Data: GET /db-health/connections/{id}/perf, POST .../perf/sample (backend: router_perf). */
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { RefreshCw } from 'lucide-react';
import {
  Area, AreaChart, Bar, BarChart, CartesianGrid, ComposedChart, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts';
import { dbHealthApi, type PerfMetric, type PerfPoint, type PerfRange, type PerfSeries } from '@/lib/dbHealthApi';
import { Empty, Skel, utc } from '../dashboard/_components/kit';

export const PERF_RANGES: PerfRange[] = ['1h', '6h', '24h', '7d'];
export const PERF_METRICS: { key: PerfMetric; label: string }[] = [
  { key: 'cpu', label: 'CPU' }, { key: 'memory', label: 'Memory' }, { key: 'sessions', label: 'Sessions' },
  { key: 'waits', label: 'Waits' }, { key: 'io_mb', label: 'I/O throughput and latency' }, { key: 'io_latency', label: 'I/O latency' },
  { key: 'blocking', label: 'Blocking' }, { key: 'query_ms', label: 'Query time' },
  { key: 'exec', label: 'Execution time' }, { key: 'deadlocks', label: 'Deadlocks' }, { key: 'cache', label: 'Buffer cache' },
];
/** Drawer-only panel kinds on top of the saved-view metrics. */
export type PanelKind = PerfMetric | 'iops';
const HOST_HINT = 'CPU and host memory are not exposed over SQL by this engine. Save a Linux (SSH) or Windows (WinRM) login for the same host in Asset Discovery and they appear here from the next sample.';

/** API error text; FastAPI 422 bodies carry a list of {msg}. */
export const errText = (e: unknown): string => {
  const d = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) return d.map((x) => (x as { msg?: string })?.msg ?? String(x)).join('; ');
  return (e as { message?: string })?.message || 'Request failed';
};
export const httpStatus = (e: unknown) => (e as { response?: { status?: number } })?.response?.status;
export const chip = (on: boolean) => `rounded-full border px-2.5 py-0.5 text-[11.5px] ${on ? 'border-[#28578F] bg-[#EAF1F9] font-semibold' : 'border-[#D7DCE3]'}`;
export const num = (v: number | null | undefined, d = 1) => (v == null || Number.isNaN(v) ? '—'
  : (Math.abs(v) < 0.5 * 10 ** -d ? 0 : v).toLocaleString(undefined, { maximumFractionDigits: d }));

const C = { blue: '#28578F', sky: '#0EA5E9', grey: '#94A3B8', green: '#16A34A', amber: '#D97706', red: '#DC2626', violet: '#7C3AED' };
const WAIT_COLORS = ['#28578F', '#0EA5E9', '#16A34A', '#D97706', '#7C3AED', '#DC2626', '#0D9488', '#DB2777'];
const GRID = <CartesianGrid stroke="#F1F3F7" vertical={false} />;
const tickStyle = { fontSize: 10, fill: '#64748B' };
const fmtTick = (range: PerfRange) => (t: string) => {
  const d = utc(t); if (!d) return '';
  return range === '7d' ? d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' }) : d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
};
const fmtFull = (t: unknown) => utc(String(t))?.toLocaleString() ?? String(t);
const xAxis = (range: PerfRange) => <XAxis dataKey="t" tickFormatter={fmtTick(range)} tick={tickStyle} minTickGap={56} axisLine={false} tickLine={false} />;
const yAxis = (unit?: string, extra: Record<string, unknown> = {}) =>
  <YAxis tick={tickStyle} width={44} axisLine={false} tickLine={false} tickFormatter={(v: number) => num(v)} unit={unit} {...extra} />;
const tip = <Tooltip labelFormatter={fmtFull} formatter={(v) => num(typeof v === 'number' ? v : Number(v), 2)} contentStyle={{ fontSize: 11.5, borderRadius: 8, borderColor: '#E2E8F0' }} />;
const legend = <Legend wrapperStyle={{ fontSize: 11 }} iconSize={9} />;

/** "latest 12, min 3, max 40" for aria labels and captions. */
function stats(vals: (number | null | undefined)[]) {
  const v = vals.filter((x): x is number => typeof x === 'number');
  if (!v.length) return null;
  return { latest: v[v.length - 1], min: Math.min(...v), max: Math.max(...v), avg: v.reduce((a, b) => a + b, 0) / v.length };
}
const summary = (name: string, vals: (number | null | undefined)[], unit: string, range: PerfRange) => {
  const s = stats(vals);
  return s ? `${name} over ${range}: latest ${num(s.latest)} ${unit}, min ${num(s.min)}, max ${num(s.max)}` : `${name}: no data in ${range}`;
};

export function ChartFrame({ title, caption, note, label, height = 180, children }: {
  title: string; caption?: ReactNode; note?: string | null; label: string; height?: number; children: ReactNode;
}) {
  return (
    <figure className="m-0 flex min-w-0 flex-col rounded-[12px] border border-[#E6E9EF] bg-white px-4 pb-3 pt-3.5 shadow-[0_1px_2px_rgba(16,24,40,.04)]">
      <figcaption className="mb-2 min-w-0">
        <h4 className="m-0 truncate !text-[13px] font-semibold text-[#0F172A]">{title}</h4>
        <p className="m-0 mt-0.5 min-h-[16px] truncate text-[11.5px] text-[#64748B]" title={typeof caption === 'string' ? caption : undefined}>{note ? '' : caption}</p>
      </figcaption>
      {note ? <div className="grid place-items-center rounded-[10px] border border-dashed border-[#E2E8F0] bg-[#FAFBFC] px-6 text-center text-[12px] leading-5 text-[#64748B]" style={{ height }}>{note}</div>
        : <div role="img" aria-label={label} style={{ height }}><ResponsiveContainer width="100%" height="100%">{children as React.ReactElement}</ResponsiveContainer></div>}
    </figure>
  );
}

const hasAny = (rows: object[], keys: string[]) => rows.some((r) => keys.some((k) => typeof (r as Record<string, unknown>)[k] === 'number'));

/** One chart of a perf series. `title` overrides the default (custom view panels). */
export function PerfChart({ kind, data, engine, title, height, onPick }: { kind: PanelKind; data: PerfSeries; engine?: string; title?: string | null; height?: number; onPick?: (t: string) => void }) {
  // a click anywhere on a time chart opens what ran at that moment (Performance tab)
  // recharts 3 reports the clicked point as activeIndex (activeLabel kept as a fallback)
  const clk = (rows: { t: string }[]) => (onPick ? {
    onClick: (st: { activeIndex?: number | string | null; activeTooltipIndex?: number | string | null; activeLabel?: string | number } | null) => {
      const raw = st?.activeTooltipIndex ?? st?.activeIndex;
      const i = raw == null || raw === '' ? NaN : Number(raw);       // Number(null) would be 0: the first point
      const t = st?.activeLabel != null && st.activeLabel !== '' ? st.activeLabel : Number.isInteger(i) && rows[i] ? rows[i].t : null;
      if (t != null) onPick(String(t));
    }, style: { cursor: 'pointer' } } : {});
  const { points: P, supported: S, range: R } = data;
  const noData = 'No samples in this range.';
  const pick = (k: keyof PerfPoint) => P.map((p) => p[k] as number | null);
  switch (kind) {
    case 'cpu': {
      if (!S.cpu) {
        const s = stats(pick('cpu_host'));
        return (
          <ChartFrame title={title || 'CPU % (host)'} caption={s ? `avg ${num(s.avg)}%, peak ${num(s.max)}%${data.host_source ? ` · from ${data.host_source}` : ''}` : undefined}
            note={hasAny(P, ['cpu_host']) ? null : HOST_HINT} label={summary('Host CPU', pick('cpu_host'), '%', R)} height={height}>
            <AreaChart data={P} {...clk(P)}>{GRID}{xAxis(R)}{yAxis('%', { domain: [0, 100] })}{tip}
              <Area type="monotone" dataKey="cpu_host" name="Host CPU (all processes)" stroke={C.red} fill={C.red} fillOpacity={0.25} connectNulls isAnimationActive={false} /></AreaChart>
          </ChartFrame>);
      }
      const tot = P.map((p) => (p.cpu_sql ?? 0) + (p.cpu_other ?? 0));
      const s = stats(pick('cpu_sql'));
      return (
        <ChartFrame title={title || 'CPU %'} caption={s ? `SQL avg ${num(s.avg)}%, peak ${num(s.max)}%` : undefined}
          note={hasAny(P, ['cpu_sql', 'cpu_other']) ? null : noData} label={summary('Total CPU', tot, '%', R)} height={height}>
          <AreaChart data={P} {...clk(P)}>{GRID}{xAxis(R)}{yAxis('%', { domain: [0, 100] })}{tip}{legend}
            <Area type="monotone" stackId="cpu" dataKey="cpu_sql" name="SQL" stroke={C.blue} fill={C.blue} fillOpacity={0.35} connectNulls isAnimationActive={false} />
            <Area type="monotone" stackId="cpu" dataKey="cpu_other" name="Other processes" stroke={C.grey} fill={C.grey} fillOpacity={0.3} connectNulls isAnimationActive={false} /></AreaChart>
        </ChartFrame>);
    }
    case 'memory': {
      const pct = hasAny(P, ['mem_used_pct']);
      const last = [...P].reverse().find((p) => p.mem_used_mb != null);
      return (
        <ChartFrame title={title || (pct ? 'Memory used %' : 'Memory used (MB)')}
          caption={last ? `${num((last.mem_used_mb ?? 0) / 1024)} GB used${last.mem_total_mb ? ` of ${num(last.mem_total_mb / 1024)} GB` : ''}` : undefined}
          note={hasAny(P, ['mem_used_pct', 'mem_used_mb']) ? null : !S.cpu ? HOST_HINT : !S.memory ? 'Memory is not exposed by this engine.' : noData}
          label={summary('Memory used', pick(pct ? 'mem_used_pct' : 'mem_used_mb'), pct ? '%' : 'MB', R)} height={height}>
          <AreaChart data={P} {...clk(P)}>{GRID}{xAxis(R)}{yAxis(pct ? '%' : undefined, pct ? { domain: [0, 100] } : {})}{tip}
            <Area type="monotone" dataKey={pct ? 'mem_used_pct' : 'mem_used_mb'} name="Used" stroke={C.violet} fill={C.violet} fillOpacity={0.18} connectNulls isAnimationActive={false} /></AreaChart>
        </ChartFrame>);
    }
    case 'sessions':
      return (
        <ChartFrame title={title || 'Sessions'} note={!S.sessions ? 'Sessions are not collected for this engine.' : hasAny(P, ['active_sessions', 'total_sessions']) ? null : noData}
          label={summary('Active sessions', pick('active_sessions'), 'sessions', R)} height={height}>
          <LineChart data={P} {...clk(P)}>{GRID}{xAxis(R)}{yAxis(undefined, { allowDecimals: false })}{tip}{legend}
            <Line type="monotone" dataKey="active_sessions" name="Active" stroke={C.blue} dot={false} strokeWidth={2} connectNulls isAnimationActive={false} />
            <Line type="monotone" dataKey="total_sessions" name="Total" stroke={C.grey} dot={false} strokeWidth={1.5} connectNulls isAnimationActive={false} /></LineChart>
        </ChartFrame>);
    case 'waits': {
      const W = data.waits;
      const units = ({ ms_per_s: 'ms per second', sessions: 'sessions waiting' } as Record<string, string>)[W.units ?? ''] || W.units || (engine === 'postgres_sql' ? 'sessions waiting' : 'ms per second');
      const totals = W.types.map((ty) => ({ ty, n: W.points.reduce((a, p) => a + (Number(p[ty]) || 0), 0) }))
        .filter((x) => x.ty !== 'Other' && x.n > 0).sort((a, b) => b.n - a.n).slice(0, 3).map((x) => x.ty);
      return (
        <ChartFrame title={title || `Waits (${units})`} caption={totals.length ? `Top waits: ${totals.join(', ')}` : undefined}
          note={!S.waits ? 'Wait statistics are not collected for this engine.' : W.points.length && W.types.length ? null
            : P.length ? 'No session was waiting in this range: nothing is queuing on locks, I/O or CPU.' : noData}
          label={`Waits by type over ${R} in ${units}. ${totals.length ? `Top: ${totals.join(', ')}` : 'No waits recorded'}`} height={height ?? 200}>
          <BarChart data={W.points} {...clk(W.points)}>{GRID}{xAxis(R)}{yAxis()}{tip}{legend}
            {W.types.map((ty, i) => <Bar key={ty} dataKey={ty} name={ty} stackId="w" fill={ty === 'Other' ? C.grey : WAIT_COLORS[i % WAIT_COLORS.length]} isAnimationActive={false} />)}
          </BarChart>
        </ChartFrame>);
    }
    case 'io_mb':
      return (
        <ChartFrame title={title || 'I/O: MB/s and latency'} caption="Bars: MB/s (left) · lines: latency ms (right)"
          note={!S.io ? 'I/O counters are not collected for this engine.' : hasAny(P, ['read_mb_s', 'write_mb_s', 'read_lat_ms', 'write_lat_ms']) ? null : noData}
          label={`${summary('Read MB/s', pick('read_mb_s'), 'MB/s', R)}. ${summary('Read latency', pick('read_lat_ms'), 'ms', R)}`} height={height ?? 200}>
          <ComposedChart data={P} {...clk(P)}>{GRID}{xAxis(R)}{yAxis(undefined, { yAxisId: 'mb' })}
            {yAxis(' ms', { yAxisId: 'ms', orientation: 'right', width: 52 })}{tip}{legend}
            <Bar yAxisId="mb" dataKey="read_mb_s" name="Read MB/s" stackId="io" fill={C.blue} isAnimationActive={false} />
            <Bar yAxisId="mb" dataKey="write_mb_s" name="Write MB/s" stackId="io" fill={C.sky} isAnimationActive={false} />
            <Line yAxisId="ms" type="monotone" dataKey="read_lat_ms" name="Read latency" stroke={C.amber} dot={false} strokeWidth={2} connectNulls isAnimationActive={false} />
            <Line yAxisId="ms" type="monotone" dataKey="write_lat_ms" name="Write latency" stroke={C.red} dot={false} strokeWidth={1.5} strokeDasharray="4 3" connectNulls isAnimationActive={false} />
          </ComposedChart>
        </ChartFrame>);
    case 'io_latency':
      return (
        <ChartFrame title={title || 'I/O latency (ms)'} note={!S.io ? 'I/O counters are not collected for this engine.' : hasAny(P, ['read_lat_ms', 'write_lat_ms']) ? null : noData}
          label={summary('Read latency', pick('read_lat_ms'), 'ms', R)} height={height}>
          <LineChart data={P} {...clk(P)}>{GRID}{xAxis(R)}{yAxis(' ms')}{tip}{legend}
            <Line type="monotone" dataKey="read_lat_ms" name="Read" stroke={C.amber} dot={false} strokeWidth={2} connectNulls isAnimationActive={false} />
            <Line type="monotone" dataKey="write_lat_ms" name="Write" stroke={C.red} dot={false} strokeWidth={1.5} strokeDasharray="4 3" connectNulls isAnimationActive={false} /></LineChart>
        </ChartFrame>);
    case 'iops':
      return (
        <ChartFrame title={title || 'IOPS and transactions/s'} note={!S.io && !hasAny(P, ['tps']) ? 'I/O counters are not collected for this engine.' : hasAny(P, ['iops', 'tps']) ? null : noData}
          label={`${summary('IOPS', pick('iops'), 'IOPS', R)}. ${summary('Transactions per second', pick('tps'), 'tps', R)}`} height={height}>
          <LineChart data={P} {...clk(P)}>{GRID}{xAxis(R)}{yAxis()}{tip}{legend}
            <Line type="monotone" dataKey="iops" name="IOPS" stroke={C.blue} dot={false} strokeWidth={2} connectNulls isAnimationActive={false} />
            <Line type="monotone" dataKey="tps" name="Transactions/s" stroke={C.green} dot={false} strokeWidth={1.5} connectNulls isAnimationActive={false} /></LineChart>
        </ChartFrame>);
    case 'blocking': {
      if (hasAny(P, ['blocked'])) {
        const sb = stats(pick('blocked'));
        return (
          <ChartFrame title={title || 'Blocking'} caption={sb ? `blocked sessions now ${num(sb.latest, 0)}, peak ${num(sb.max, 0)}` : undefined}
            label={summary('Blocked sessions', pick('blocked'), 'sessions', R)} height={height}>
            <ComposedChart data={P} {...clk(P)}>{GRID}{xAxis(R)}{yAxis(undefined, { yAxisId: 'n', allowDecimals: false })}
              {yAxis(' s', { yAxisId: 's', orientation: 'right', width: 48 })}{tip}{legend}
              <Bar yAxisId="n" dataKey="blocked" name="Blocked sessions" fill={C.red} isAnimationActive={false} />
              <Line yAxisId="s" type="monotone" dataKey="blocked_wait_s" name="Longest wait (s)" stroke={C.amber} dot={false} strokeWidth={1.5} connectNulls isAnimationActive={false} />
            </ComposedChart>
          </ChartFrame>);
      }
      const s = stats(data.blocking.map((p) => p.v));
      return (
        <ChartFrame title={title || 'Blocking'} caption={s ? `peak ${num(s.max)}` : undefined} note={s ? null : 'No blocking samples in this range (comes from the Blocking check on each run).'}
          label={summary('Blocking', data.blocking.map((p) => p.v), '', R)} height={height}>
          <LineChart data={data.blocking} {...clk(data.blocking)}>{GRID}{xAxis(R)}{yAxis(undefined, { allowDecimals: false })}{tip}
            <Line type="stepAfter" dataKey="v" name="Blocking" stroke={C.red} dot={false} strokeWidth={2} connectNulls isAnimationActive={false} /></LineChart>
        </ChartFrame>);
    }
    case 'exec': {
      const s = stats(pick('exec_ms_s'));
      return (
        <ChartFrame title={title || (s ? 'Execution stats: total duration' : 'Transactions per second')}
          caption={s ? `ms of query execution per second · avg ${num(s.avg)}, peak ${num(s.max)}` : engine === 'postgres_sql' ? 'Execution time appears when pg_stat_statements is enabled' : engine === 'mysql_sql' ? 'Execution time appears when performance_schema is on' : 'commits and rollbacks per second'}
          note={hasAny(P, ['exec_ms_s', 'tps']) ? null : 'No execution statistics yet (PostgreSQL needs pg_stat_statements; MySQL needs performance_schema).'}
          label={`${summary('Execution time', pick('exec_ms_s'), 'ms per second', R)}. ${summary('Transactions per second', pick('tps'), 'tps', R)}`} height={height}>
          <ComposedChart data={P} {...clk(P)}>{GRID}{xAxis(R)}{yAxis(undefined, { yAxisId: 'ms' })}{yAxis(undefined, { yAxisId: 'tps', orientation: 'right', width: 48 })}{tip}{legend}
            <Bar yAxisId="ms" dataKey="exec_ms_s" name="Execution ms/s" fill={C.red} isAnimationActive={false} />
            <Line yAxisId="tps" type="monotone" dataKey="tps" name="Transactions/s" stroke={C.blue} dot={false} strokeWidth={1.5} connectNulls isAnimationActive={false} />
          </ComposedChart>
        </ChartFrame>);
    }
    case 'deadlocks': {
      const s = stats(pick('deadlocks_min'));
      return (
        <ChartFrame title={title || 'Deadlocks per minute'} caption={s ? `peak ${num(s.max, 2)}/min` : undefined}
          note={hasAny(P, ['deadlocks_min']) ? null : noData} label={summary('Deadlocks per minute', pick('deadlocks_min'), 'per minute', R)} height={height}>
          <BarChart data={P} {...clk(P)}>{GRID}{xAxis(R)}{yAxis()}{tip}
            <Bar dataKey="deadlocks_min" name="Deadlocks/min" fill={C.violet} isAnimationActive={false} /></BarChart>
        </ChartFrame>);
    }
    case 'cache': {
      const last = [...P].reverse().find((p) => p.bp_mb != null || p.cache_hit_pct != null);
      return (
        <ChartFrame title={title || 'Buffer cache hit %'}
          caption={last ? `${last.bp_mb != null ? `buffer pool ${num(last.bp_mb / 1024, 2)} GB` : ''}${last.bp_mb != null && last.cache_hit_pct != null ? ' · ' : ''}${last.cache_hit_pct != null ? `hit ${num(last.cache_hit_pct, 2)}%` : ''}` : undefined}
          note={hasAny(P, ['cache_hit_pct']) ? null : noData} label={summary('Cache hit', pick('cache_hit_pct'), '%', R)} height={height}>
          <LineChart data={P} {...clk(P)}>{GRID}{xAxis(R)}{yAxis('%', { domain: [(m: number) => Math.max(0, Math.floor(m - 1)), 100], tickFormatter: (v: number) => num(v, 1) })}{tip}
            <Line type="monotone" dataKey="cache_hit_pct" name="Cache hit %" stroke={C.green} dot={false} strokeWidth={2} connectNulls isAnimationActive={false} /></LineChart>
        </ChartFrame>);
    }
    case 'query_ms': {
      const s = stats(data.query_ms.map((p) => p.v));
      return (
        <ChartFrame title={title || 'Query time (ms per interval)'} caption={s ? `total ${num(data.query_ms.reduce((a, p) => a + (p.v ?? 0), 0), 0)} ms` : undefined}
          note={s ? null : 'No query statistics in this range (needs the Slowest queries check).'}
          label={summary('Query time', data.query_ms.map((p) => p.v), 'ms', R)} height={height}>
          <BarChart data={data.query_ms} {...clk(data.query_ms)}>{GRID}{xAxis(R)}{yAxis()}{tip}
            <Bar dataKey="v" name="Query time ms" fill={C.blue} isAnimationActive={false} /></BarChart>
        </ChartFrame>);
    }
  }
}

/** Plain {t, v} line (check metric panels in Custom views). */
export function SeriesChart({ title, points, range, unit = '', height }: { title: string; points: { t: string; v: number | null }[]; range: PerfRange; unit?: string; height?: number }) {
  const s = stats(points.map((p) => p.v));
  return (
    <ChartFrame title={title} caption={s ? `latest ${num(s.latest)} ${unit}` : undefined} note={s ? null : 'No values in this range (one point per run).'}
      label={summary(title, points.map((p) => p.v), unit, range)} height={height}>
      <LineChart data={points}>{GRID}{xAxis(range)}{yAxis()}{tip}
        <Line type="monotone" dataKey="v" name={unit || title} stroke={C.blue} dot={false} strokeWidth={2} connectNulls isAnimationActive={false} /></LineChart>
    </ChartFrame>
  );
}

export const perfQuery =(connId: number, range: PerfRange) => ({
  queryKey: ['db-health', 'perf', connId, range],
  queryFn: () => dbHealthApi.perf(connId, range).then((r) => r.data),
});

export const ChartSkeleton = () => <div className="rounded-[12px] border border-[#E6E9EF] p-4"><Skel h={12} w="40%" /><Skel h={190} className="mt-3" /></div>;

/** Range, Live sampler and the auto sample on open, shared by the Performance tab and the drawer. */
export function usePerf(connId: number, canSample = true) {
  const qc = useQueryClient();
  const [range, setRange] = useState<PerfRange>('1h');
  const [live, setLive] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const q = useQuery(perfQuery(connId, range));
  const sample = useMutation({
    mutationFn: () => dbHealthApi.perfSample(connId).then((r) => r.data),
    onSuccess: () => { setMsg(null); qc.invalidateQueries({ queryKey: ['db-health', 'perf', connId] }); },
    onError: (e) => {
      const s = httpStatus(e);
      if (s === 403) setMsg('Live sampling needs execute permission (compliance:discover:execute).');
      else if (s === 422) setMsg('Live performance sampling is not available for this engine.');
      else setMsg(`${errText(e)} Live was turned off so the server is not contacted again.`);
      setLive(false);
    },
  });
  const { mutate } = sample;
  const pending = useRef(false);
  pending.current = sample.isPending;
  // Sample now and every 15 s while Live is on; skipped while the tab is hidden or a sample is still running,
  // switched off after 30 minutes. The cleanup stops it when Live goes off or the view closes.
  useEffect(() => {
    if (!live) return;
    const tick = () => { if (!document.hidden && !pending.current) mutate(); };
    tick();
    const h = window.setInterval(tick, 15000);
    const stop = window.setTimeout(() => { setLive(false); setMsg('Live turned off after 30 minutes.'); }, 30 * 60 * 1000);
    return () => { window.clearInterval(h); window.clearTimeout(stop); };
  }, [live, mutate]);
  // Opening the charts takes one fresh sample when the newest is older than 2 minutes (rate limited server-side,
  // needs execute permission; a refusal is silent here). Live stays opt-in.
  const d = q.data;
  const auto = useRef(false);
  useEffect(() => {
    if (!d || auto.current || !canSample || (!d.supported.sessions && !d.supported.io)) return;
    const last = d.points.length ? utc(d.points[d.points.length - 1].t)?.getTime() ?? 0 : 0;
    if (Date.now() - last > 120000) {
      auto.current = true;
      dbHealthApi.perfSample(connId).then(() => qc.invalidateQueries({ queryKey: ['db-health', 'perf', connId] })).catch(() => undefined);
    }
  }, [d, connId, canSample, qc]);
  const empty = !!d && !d.points.length && !d.blocking.length && !d.query_ms.length && !d.waits.points.length;
  return { range, setRange, live, setLive: (v: boolean) => { setMsg(null); setLive(v); }, msg, q, sampling: sample.isPending, empty };
}

export type PerfState = ReturnType<typeof usePerf>;

/** Segmented range control + Live switch + refresh. */
export function PerfControls({ p, compact }: { p: PerfState; compact?: boolean }) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span role="group" aria-label="Time range" className="inline-flex rounded-[9px] border border-[#D7DCE3] bg-[#F8FAFC] p-0.5">
        {PERF_RANGES.map((r) => (
          <button key={r} type="button" aria-pressed={p.range === r} onClick={() => p.setRange(r)}
            className={`h-7 rounded-[7px] px-2.5 text-[12px] font-medium ${p.range === r ? 'bg-white text-[#0F172A] shadow-[0_1px_2px_rgba(16,24,40,.12)]' : 'text-[#64748B] hover:text-[#0F172A]'}`}>{r}</button>))}
      </span>
      <label className={`inline-flex h-8 cursor-pointer select-none items-center gap-2 rounded-[9px] border px-2.5 text-[12px] font-medium ${p.live ? 'border-[#86EFAC] bg-[#F0FDF4] text-[#166534]' : 'border-[#D7DCE3] bg-white text-[#334155]'}`}
        title="Take a sample every 15 seconds while this page is open (turns off after 30 minutes)">
        <input type="checkbox" className="sr-only" checked={p.live} onChange={(e) => p.setLive(e.target.checked)} />
        <span aria-hidden className={`relative inline-block h-4 w-7 rounded-full transition-colors ${p.live ? 'bg-[#16A34A]' : 'bg-[#CBD5E1]'}`}>
          <span className={`absolute top-0.5 h-3 w-3 rounded-full bg-white transition-all ${p.live ? 'left-3.5' : 'left-0.5'}`} />
        </span>
        Live{p.live && <i aria-hidden className={`inline-block h-1.5 w-1.5 rounded-full bg-[#16A34A] ${p.sampling ? 'animate-ping' : ''}`} />}
      </label>
      <button type="button" onClick={() => p.q.refetch()} disabled={p.q.isFetching} aria-label="Refresh charts" title="Refresh"
        className="grid h-8 w-8 place-items-center rounded-[9px] border border-[#D7DCE3] bg-white text-[#334155] hover:bg-[#F8FAFC] disabled:opacity-60">
        <RefreshCw size={13} aria-hidden className={p.q.isFetching ? 'animate-spin' : ''} /></button>
      {!compact && p.q.dataUpdatedAt > 0 && <span className="text-[11px] text-[#94A3B8]">Updated {new Date(p.q.dataUpdatedAt).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' })}</span>}
    </div>
  );
}

export const PERF_GRID: PanelKind[] = ['cpu', 'memory', 'waits', 'io_mb', 'blocking', 'exec', 'cache', 'sessions'];

/** The chart grid: same size cards, two per row. */
export function PerfGrid({ p, engine, height = 210, onPick }: { p: PerfState; engine: string; height?: number; onPick?: (t: string) => void }) {
  const d = p.q.data;
  if (p.q.isLoading) return <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">{[0, 1, 2, 3].map((i) => <ChartSkeleton key={i} />)}</div>;
  if (p.q.isError) return <p role="alert" className="m-0 text-[12px] text-[#991B1B]">{httpStatus(p.q.error) === 422 ? 'Performance charts are not available for this engine.' : errText(p.q.error)}</p>;
  if (p.empty || !d) return <Empty compact title="No performance samples yet" body="Turn on Live, or press Run now in Open checks. A sample is also taken at the end of every scheduled run." />;
  return (
    <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
      {PERF_GRID.map((k) => <PerfChart key={k} kind={k} data={d} engine={engine} height={height} onPick={onPick} />)}
    </div>
  );
}

/** Drawer "Performance" section. */
export function PerfSection({ connId, engine, canSample = true }: { connId: number; engine: string; canSample?: boolean }) {
  const p = usePerf(connId, canSample);
  return (
    <section aria-label="Performance" className="flex flex-col gap-3">
      <PerfControls p={p} />
      {p.msg && <p role="alert" className="m-0 rounded-[8px] bg-[#FEF4E4] px-3 py-2 text-[12px] text-[#92400E]">{p.msg}</p>}
      <PerfGrid p={p} engine={engine} height={190} />
    </section>
  );
}
