'use client';

/** History views (PMM / PerformanceMonitor / DBA Dash): metric chart per check, query analytics over
 * time with "today vs yesterday", saved plan snapshots and plan comparison. Data: /db-health (router_data). */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { X } from 'lucide-react';
import { apiClient } from '@/lib/api';
import { dbHealthApi, type PlanCompare, type PlanSnapshot, type QueryRow, type Range } from '@/lib/dbHealthApi';
import { Empty, Loading, nfmt } from '../dashboard/_components/kit';
import { Sparkline } from '../dashboard/_components/charts';

const RANGES: Range[] = ['1h', '6h', '24h', '7d', '30d'];
const errText = (e: unknown) => (e as { response?: { data?: { detail?: string } }; message?: string })?.response?.data?.detail
  || (e as { message?: string })?.message || 'Request failed';
const chip = (on: boolean) => `rounded-full border px-2.5 py-0.5 text-[11.5px] ${on ? 'border-[#28578F] bg-[#EAF1F9] font-semibold' : 'border-[#D7DCE3]'}`;

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4" onClick={onClose}>
      <div role="dialog" aria-label={title} className="max-h-[90vh] w-full max-w-[880px] overflow-y-auto rounded-[14px] bg-white p-5 shadow-xl" onClick={(e) => e.stopPropagation()}>
        <div className="mb-3 flex items-center gap-2"><h2 className="m-0 flex-1 !text-[15px] font-semibold">{title}</h2>
          <button type="button" aria-label="Close" onClick={onClose}><X size={16} /></button></div>
        {children}
      </div>
    </div>
  );
}

/** Line chart with a time axis; points [{t, v}] (v may be null = gap). */
export function LineChart({ points, unit, height = 220 }: { points: { t: string; v: number | null }[]; unit?: string; height?: number }) {
  const vals = points.map((p) => p.v).filter((v): v is number => typeof v === 'number');
  if (vals.length < 2) return <p className="m-0 py-8 text-center text-[12px] text-[#64748B]">Not enough samples in this range yet. Each run adds one point.</p>;
  const W = 820, H = height, L = 52, B = 26, T = 10;
  const t0 = new Date(points[0].t).getTime(), t1 = new Date(points[points.length - 1].t).getTime() || t0 + 1;
  const lo = Math.min(...vals), hi = Math.max(...vals), span = hi - lo || 1;
  const x = (t: string) => L + ((new Date(t).getTime() - t0) / Math.max(1, t1 - t0)) * (W - L - 8);
  const y = (v: number) => T + (1 - (v - lo) / span) * (H - T - B);
  const segs: string[] = []; let cur = '';
  points.forEach((p) => { if (typeof p.v === 'number') cur += `${cur ? 'L' : 'M'}${x(p.t).toFixed(1)},${y(p.v).toFixed(1)} `; else if (cur) { segs.push(cur); cur = ''; } });
  if (cur) segs.push(cur);
  const fmt = (t: number) => { const d = new Date(t); return (t1 - t0) > 2 * 86400000 ? d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' }) : d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' }); };
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img" aria-label={`Chart from ${fmt(t0)} to ${fmt(t1)}, min ${nfmt(lo)}, max ${nfmt(hi)} ${unit ?? ''}`}>
      {[0, 0.5, 1].map((f) => { const v = lo + f * span; return (
        <g key={f}><line x1={L} x2={W - 8} y1={y(v)} y2={y(v)} stroke="#EEF1F5" /><text x={L - 6} y={y(v) + 4} fontSize={10.5} textAnchor="end" fill="#64748B">{nfmt(Math.round(v * 100) / 100)}</text></g>); })}
      {[t0, (t0 + t1) / 2, t1].map((t, i) => <text key={i} x={L + (i / 2) * (W - L - 8)} y={H - 6} fontSize={10.5} textAnchor={i === 0 ? 'start' : i === 2 ? 'end' : 'middle'} fill="#64748B">{fmt(t)}</text>)}
      {segs.map((d, i) => <path key={i} d={d} fill="none" stroke="#28578F" strokeWidth={2} strokeLinejoin="round" />)}
    </svg>
  );
}

export function MetricModal({ connId, checkKey, label, unit, onClose }: { connId: number; checkKey: string; label: string; unit: string; onClose: () => void }) {
  const [range, setRange] = useState<Range>('24h');
  const q = useQuery({ queryKey: ['db-health', 'metrics', connId, checkKey, range], queryFn: () => dbHealthApi.metrics(connId, checkKey, range).then((r) => r.data) });
  return (
    <Modal title={`${label} (${unit})`} onClose={onClose}>
      <div className="mb-2 flex gap-1" role="group" aria-label="Range">{RANGES.map((r) => <button key={r} type="button" aria-pressed={range === r} className={chip(range === r)} onClick={() => setRange(r)}>{r}</button>)}</div>
      {q.isLoading ? <Loading rows={4} /> : q.isError ? <p role="alert" className="m-0 text-[12px] text-[#991B1B]">{errText(q.error)}</p>
        : <LineChart points={q.data?.points ?? []} unit={unit} />}
      <p className="m-0 mt-1 text-[11.5px] text-[#64748B]">One point per run; set a faster schedule (e.g. <code>* * * * *</code>) for per-minute resolution. Kept 30 days.</p>
    </Modal>
  );
}

type OrderBy = 'time' | 'io' | 'reads';
const ORDERS: { id: OrderBy; label: string }[] = [{ id: 'time', label: 'Time' }, { id: 'io', label: 'I/O' }, { id: 'reads', label: 'Reads' }];
/** Query row with the optional I/O columns (null when the engine has no figure; absent on older backends). */
type QRow = QueryRow & { io_ms?: number | null; reads?: number | null };

/** Numeric cell with a light bar proportional to the column maximum (result-grid "data bar"). */
function BarCell({ v, max, text }: { v: number | null | undefined; max: number; text?: string }) {
  const w = v != null && max > 0 ? Math.max(2, Math.round((v / max) * 100)) : 0;
  return (
    <td className="relative px-1 text-right tabular-nums">
      {w > 0 && <span aria-hidden className="absolute inset-y-[3px] left-0 rounded-[3px] bg-[#DCE8F5]" style={{ width: `${w}%` }} />}
      <span className="relative">{text ?? (v == null ? '—' : nfmt(Math.round(v * 10) / 10))}</span>
    </td>
  );
}

export function QueryAnalytics({ connId, onPlan }: { connId: number; onPlan: (queryId: string) => void }) {
  const [range, setRange] = useState<Range>('24h');
  const [order, setOrder] = useState<OrderBy>('time');
  const [open, setOpen] = useState<string | null>(null);
  // Older backends ignore "order"; the client sort below keeps the selector meaningful either way.
  const q = useQuery({ queryKey: ['db-health', 'queries', connId, range, order],
    queryFn: () => apiClient.get<{ total_ms: number; items: QRow[] }>(`/db-health/connections/${connId}/queries`, { params: { range, order } }).then((r) => r.data) });
  const raw = q.data?.items ?? [];
  const key = (r: QRow) => (order === 'io' ? r.io_ms : order === 'reads' ? r.reads : r.total_ms) ?? -1;
  const items = order === 'time' ? raw : [...raw].sort((x, y) => key(y) - key(x));
  const hasIo = items.some((r) => r.io_ms != null), hasReads = items.some((r) => r.reads != null);
  const max = (f: (r: QRow) => number | null | undefined) => Math.max(0, ...items.map((r) => f(r) ?? 0));
  const mx = { total: max((r) => r.total_ms), calls: max((r) => r.calls), mean: max((r) => r.mean_ms), io: max((r) => r.io_ms), reads: max((r) => r.reads) };
  const missing = (order === 'io' && !hasIo) || (order === 'reads' && !hasReads);
  return (
    <details className="group mt-3 rounded-[12px] border border-[#E6E9EF] bg-white px-4 py-3 open:pb-4" data-export-hide>
      <summary className="flex cursor-pointer list-none items-center gap-2 text-[13px] font-semibold text-[#0F172A] [&::-webkit-details-marker]:hidden"><span aria-hidden className="text-[#94A3B8] transition-transform group-open:rotate-90">›</span>Query analytics over time</summary>
      <div className="my-2 flex flex-wrap items-center gap-3">
        <span className="flex gap-1" role="group" aria-label="Range">{RANGES.filter((r) => r !== '1h').map((r) => <button key={r} type="button" aria-pressed={range === r} className={chip(range === r)} onClick={() => setRange(r)}>{r}</button>)}</span>
        <span className="flex items-center gap-1" role="group" aria-label="Order by"><span className="text-[11.5px] text-[#64748B]">Order by:</span>
          {ORDERS.map((o) => <button key={o.id} type="button" aria-pressed={order === o.id} className={chip(order === o.id)} onClick={() => setOrder(o.id)}>{o.label}</button>)}</span>
      </div>
      {missing && items.length > 0 && <p className="m-0 mb-1 text-[11.5px] text-[#64748B]">This engine reports no {order === 'io' ? 'I/O time' : 'reads'} per statement; showing the statements by time.</p>}
      {q.isLoading ? <Loading rows={3} /> : q.isError ? <p role="alert" className="m-0 text-[12px] text-[#991B1B]">{errText(q.error)}</p> : !items.length ? (
        <Empty compact title="No query history yet" body="Needs the Slowest queries check (pg_stat_statements / Query Store / performance_schema) and at least two runs." />
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[640px] text-[12px]">
            <thead><tr className="text-left text-[#64748B]"><th className="py-1">Statement</th><th className="px-1 text-right">Total ms</th><th className="px-1 text-right">Share</th>
              <th className="px-1 text-right">Calls</th><th className="px-1 text-right">Mean ms</th>
              {hasIo && <th className="px-1 text-right">I/O ms</th>}{hasReads && <th className="px-1 text-right">Reads</th>}<th className="pl-2">Trend</th></tr></thead>
            <tbody>{items.map((r) => (
              <tr key={r.query_id} tabIndex={0} aria-label={`Open history of ${r.query_id}`} className="cursor-pointer border-t border-[#F1F3F7] align-top hover:bg-[#F8FAFC] focus:bg-[#F8FAFC] focus:outline-none"
                onClick={() => setOpen(r.query_id)} onKeyDown={(e) => { if (e.key === 'Enter') setOpen(r.query_id); }}>
                <td className="max-w-[340px] py-1 pr-2 font-mono text-[11px] text-[#334155] break-all">{r.query ?? r.query_id}</td>
                <BarCell v={r.total_ms} max={mx.total} /><td className="px-1 text-right tabular-nums text-[#64748B]">{r.share_pct}%</td>
                <BarCell v={r.calls} max={mx.calls} /><BarCell v={r.mean_ms} max={mx.mean} />
                {hasIo && <BarCell v={r.io_ms} max={mx.io} />}{hasReads && <BarCell v={r.reads} max={mx.reads} />}
                <td className="pl-2">{r.points.filter((p) => p.v != null).length > 1 ? <Sparkline points={r.points.map((p) => p.v ?? 0)} label="time per bucket" width={100} height={24} /> : '—'}</td>
              </tr>))}</tbody>
          </table>
        </div>
      )}
      {open && <QueryDetailModal connId={connId} queryId={open} onClose={() => setOpen(null)} onPlan={onPlan} />}
    </details>
  );
}

function QueryDetailModal({ connId, queryId, onClose, onPlan }: { connId: number; queryId: string; onClose: () => void; onPlan: (q: string) => void }) {
  const [range, setRange] = useState<Range>('7d');
  const q = useQuery({ queryKey: ['db-health', 'query', connId, queryId, range], queryFn: () => dbHealthApi.query(connId, queryId, range).then((r) => r.data) });
  const d = q.data;
  const pct = (v: number | null) => v == null ? '—' : `${v > 0 ? '+' : ''}${v}%`;
  return (
    <Modal title="Statement history" onClose={onClose}>
      {q.isLoading ? <Loading rows={4} /> : q.isError ? <p role="alert" className="m-0 text-[12px] text-[#991B1B]">{errText(q.error)}</p> : d && (<>
        <p className="m-0 mb-2 rounded-[8px] bg-[#F8FAFC] p-2 font-mono text-[11.5px] text-[#334155] break-all">{d.query}</p>
        <div className="mb-2 flex flex-wrap items-center gap-2">
          <span role="group" aria-label="Range" className="flex gap-1">{RANGES.filter((r) => r !== '1h').map((r) => <button key={r} type="button" aria-pressed={range === r} className={chip(range === r)} onClick={() => setRange(r)}>{r}</button>)}</span>
          <span className="text-[12px] text-[#334155]">vs same window a day earlier: mean <b>{pct(d.compare.mean_ms_change_pct)}</b>, calls <b>{pct(d.compare.calls_change_pct)}</b></span>
          <button type="button" className="ml-auto rounded-[7px] border border-[#D7DCE3] px-2 py-0.5 text-[11.5px]" onClick={() => onPlan(queryId)}>View plan</button>
        </div>
        <h3 className="m-0 !text-[12.5px] font-semibold">Mean duration (ms)</h3>
        <LineChart points={d.points.map((p) => ({ t: p.t, v: p.mean_ms }))} unit="ms" height={180} />
        <h3 className="m-0 mt-2 !text-[12.5px] font-semibold">Calls</h3>
        <LineChart points={d.points.map((p) => ({ t: p.t, v: p.calls }))} unit="calls" height={140} />
      </>)}
    </Modal>
  );
}

export function SavePlanButton({ connId, queryId, query }: { connId: number; queryId?: string; query?: string }) {
  const qc = useQueryClient();
  const save = useMutation({
    mutationFn: (label: string) => dbHealthApi.savePlan(connId, { label, query_id: queryId, query }).then((r) => r.data),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['db-health', 'plans', connId] }),
  });
  return (
    <span className="inline-flex items-center gap-2">
      <button type="button" disabled={save.isPending} className="rounded-[7px] border border-[#D7DCE3] px-2 py-0.5 text-[11.5px] disabled:opacity-60"
        onClick={() => { const l = window.prompt('Name this plan snapshot (e.g. "before index", "release 4.2")'); if (l) save.mutate(l); }}>
        {save.isPending ? 'Saving…' : 'Save snapshot'}</button>
      {save.isSuccess && <span role="status" className="text-[11.5px] text-[#166534]">Saved</span>}
      {save.isError && <span role="alert" className="text-[11.5px] text-[#991B1B]">{errText(save.error)}</span>}
    </span>
  );
}

export function PlanSnapshots({ connId }: { connId: number }) {
  const q = useQuery({ queryKey: ['db-health', 'plans', connId], queryFn: () => dbHealthApi.plans(connId).then((r) => r.data.items) });
  const [pick, setPick] = useState<number[]>([]);
  const [cmp, setCmp] = useState<[number, number] | null>(null);
  const items = q.data ?? [];
  if (!items.length) return null;
  const toggle = (id: number) => setPick((p) => p.includes(id) ? p.filter((x) => x !== id) : [...p.slice(-1), id]);
  return (
    <details className="group mt-3 rounded-[12px] border border-[#E6E9EF] bg-white px-4 py-3 open:pb-4" data-export-hide>
      <summary className="flex cursor-pointer list-none items-center gap-2 text-[13px] font-semibold text-[#0F172A] [&::-webkit-details-marker]:hidden"><span aria-hidden className="text-[#94A3B8] transition-transform group-open:rotate-90">›</span>Saved query plans ({items.length})</summary>
      <p className="m-0 my-1 text-[11.5px] text-[#64748B]">Tick two snapshots (older first) and compare, e.g. before and after a release.</p>
      <ul className="m-0 list-none p-0 text-[12px]">{items.map((p: PlanSnapshot) => (
        <li key={p.id} className="flex items-center gap-2 border-t border-[#F1F3F7] py-1">
          <input type="checkbox" checked={pick.includes(p.id)} onChange={() => toggle(p.id)} aria-label={`Select ${p.label}`} />
          <b className="font-medium">{p.label}</b><span className="text-[#64748B]">{new Date(p.created_at).toLocaleString()} · cost {p.total_cost == null ? '—' : nfmt(Math.round(p.total_cost))} · {p.nodes} operators</span>
        </li>))}</ul>
      <button type="button" disabled={pick.length !== 2} onClick={() => setCmp([Math.min(...pick), Math.max(...pick)])}
        className="mt-2 h-8 rounded-[8px] bg-[#28578F] px-3 text-[12px] font-semibold text-white disabled:opacity-50">Compare</button>
      {cmp && <PlanCompareModal a={cmp[0]} b={cmp[1]} onClose={() => setCmp(null)} />}
    </details>
  );
}

type CompareMetric = { name: string; a: number | string | boolean | null; b: number | string | boolean | null; change_pct: number | null; better: 'a' | 'b' | null };
/** Compare payload with the Phase 5 metrics table and key differences (absent on older backends). */
type PlanCompareX = PlanCompare & { metrics?: CompareMetric[]; differences?: string[] };
const mval = (v: CompareMetric['a']) => (v == null ? '—' : typeof v === 'boolean' ? (v ? 'Yes' : 'No') : typeof v === 'number' ? nfmt(Math.round(v * 100) / 100) : v);

function PlanCompareModal({ a, b, onClose }: { a: number; b: number; onClose: () => void }) {
  const q = useQuery({ queryKey: ['db-health', 'plan-compare', a, b], queryFn: () => dbHealthApi.comparePlans(a, b).then((r) => r.data as PlanCompareX) });
  const d = q.data;
  const tone = d?.verdict === 'regressed' ? 'text-[#DC2626]' : d?.verdict === 'improved' ? 'text-[#16A34A]' : 'text-[#334155]';
  const better = (m: CompareMetric) => (m.better === 'b' ? 'text-[#16A34A]' : m.better === 'a' ? 'text-[#DC2626]' : 'text-[#334155]');
  return (
    <Modal title="Plan comparison" onClose={onClose}>
      {q.isLoading ? <Loading rows={4} /> : q.isError ? <p role="alert" className="m-0 text-[12px] text-[#991B1B]">{errText(q.error)}</p> : d && (<>
        <p className="m-0 mb-2 text-[13px]"><b>{d.a.label}</b> → <b>{d.b.label}</b>: <b className={tone}>{d.verdict}</b>
          {d.cost_change_pct != null && <> (total cost {d.cost_change_pct > 0 ? '+' : ''}{d.cost_change_pct}%)</>}</p>
        {!!d.metrics?.length && (
          <div className="mb-3 overflow-x-auto">
            <table className="w-full min-w-[480px] text-[12px]" aria-label="Plan metrics before and after">
              <thead><tr className="text-left text-[#64748B]"><th className="py-1">Metric</th><th className="text-right">Before ({d.a.label})</th><th className="text-right">After ({d.b.label})</th><th className="text-right">Change</th></tr></thead>
              <tbody>{d.metrics.map((m) => (
                <tr key={m.name} className="border-t border-[#F1F3F7]">
                  <td className="py-1 pr-2 text-[#334155]">{m.name}</td>
                  <td className="max-w-[220px] truncate text-right tabular-nums" title={String(m.a ?? '')}>{mval(m.a)}</td>
                  <td className={`max-w-[220px] truncate text-right tabular-nums ${m.better === 'b' ? 'font-semibold text-[#16A34A]' : m.better === 'a' ? 'font-semibold text-[#DC2626]' : ''}`} title={String(m.b ?? '')}>{mval(m.b)}</td>
                  <td className={`text-right tabular-nums ${better(m)}`}>
                    {m.change_pct != null ? `${m.change_pct > 0 ? '+' : ''}${m.change_pct}%` : m.a !== m.b ? 'changed' : '—'}
                    {m.better && <span className="sr-only">{m.better === 'b' ? ' (better)' : ' (worse)'}</span>}</td>
                </tr>))}</tbody>
            </table>
          </div>)}
        {!!d.differences?.length && (<>
          <h3 className="m-0 mb-1 !text-[13px] font-semibold">Key differences</h3>
          <ul className="m-0 mb-3 pl-4 text-[12px] text-[#334155]">{d.differences.map((x, i) => (
            <li key={i} className={/^Warning added|regressed|^Added/.test(x) ? 'text-[#DC2626]' : /^Warning removed|improved|^Removed/.test(x) ? 'text-[#16A34A]' : ''}>{x}</li>))}</ul>
        </>)}
        {!d.differences && (d.insights.added.length > 0 || d.insights.removed.length > 0) && (
          <ul className="m-0 mb-2 pl-4 text-[12px]">
            {d.insights.added.map((x, i) => <li key={`a${i}`} className="text-[#B91C1C]">New: {x}</li>)}
            {d.insights.removed.map((x, i) => <li key={`r${i}`} className="text-[#166534]">Gone: {x}</li>)}
          </ul>)}
        <details open={!d.metrics}>
          <summary className="cursor-pointer text-[12.5px] font-semibold">Operator by operator</summary>
          <table className="mt-1 w-full text-[11.5px]">
            <thead><tr className="text-left text-[#64748B]"><th>Operator</th><th className="text-right">Cost A</th><th className="text-right">Cost B</th><th className="text-right">Δ cost</th><th className="text-right">Rows A</th><th className="text-right">Rows B</th></tr></thead>
            <tbody>
              {d.matched.map((m, i) => (
                <tr key={i} className="border-t border-[#F1F3F7]"><td className="py-1 pr-2">{m.op}{m.object ? ` [${m.object}]` : ''}</td>
                  <td className="text-right tabular-nums">{nfmt(m.cost_a)}</td><td className="text-right tabular-nums">{nfmt(m.cost_b)}</td>
                  <td className={`text-right tabular-nums ${(m.cost_delta ?? 0) > 0 ? 'text-[#B91C1C]' : (m.cost_delta ?? 0) < 0 ? 'text-[#166534]' : ''}`}>{m.cost_delta == null ? '—' : nfmt(m.cost_delta)}</td>
                  <td className="text-right tabular-nums">{nfmt(m.rows_a)}</td><td className="text-right tabular-nums">{nfmt(m.rows_b)}</td></tr>))}
              {d.only_in_a.map((m, i) => <tr key={`oa${i}`} className="border-t border-[#F1F3F7] text-[#166534]"><td className="py-1" colSpan={6}>Only in A (removed): {m.op}{m.object ? ` [${m.object}]` : ''}</td></tr>)}
              {d.only_in_b.map((m, i) => <tr key={`ob${i}`} className="border-t border-[#F1F3F7] text-[#B91C1C]"><td className="py-1" colSpan={6}>Only in B (new): {m.op}{m.object ? ` [${m.object}]` : ''}</td></tr>)}
            </tbody>
          </table>
        </details>
      </>)}
    </Modal>
  );
}
