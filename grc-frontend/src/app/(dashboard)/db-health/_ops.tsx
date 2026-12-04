'use client';

/** Operations views: SLOs with error budget (Coroot), calculated metrics + settings templates (Cicada),
 * bulk import of checks (Cicada). Data: /db-health (router_ops). */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { dbHealthApi, type Calculated, type HealthConnection, type ImportResult } from '@/lib/dbHealthApi';
import { Pill, nfmt } from '../dashboard/_components/kit';
import { STATUS } from './_shared';
import { LineChart } from './_analytics';

const errText = (e: unknown) => (e as { response?: { data?: { detail?: string | { msg?: string }[] } }; message?: string })?.response?.data?.detail
  ?? (e as { message?: string })?.message ?? 'Request failed';
const show = (e: unknown) => { const d = errText(e); return typeof d === 'string' ? d : JSON.stringify(d); };
const inp = 'h-8 rounded-[8px] border border-[#D7DCE3] px-2 text-[12.5px]';
const btn = 'h-8 rounded-[8px] bg-[#28578F] px-3 text-[12px] font-semibold text-white disabled:opacity-50';

/* ─── SLOs ──────────────────────────────────────────────────────────── */

export function SloPanel({ connId, checks }: { connId: number; checks: { key: string; label: string; unit: string }[] }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ['db-health', 'slos', connId], queryFn: () => dbHealthApi.slos(connId).then((r) => r.data.items) });
  const [open, setOpen] = useState<number | null>(null);
  const [f, setF] = useState({ name: '', kind: 'availability', check_key: '', target_pct: '99.9', threshold: '', window_days: '30' });
  const add = useMutation({
    mutationFn: () => dbHealthApi.addSlo({ connection_id: connId, name: f.name, kind: f.kind, target_pct: Number(f.target_pct), window_days: Number(f.window_days),
      ...(f.kind === 'latency' ? { check_key: f.check_key, threshold: Number(f.threshold) } : {}) }),
    onSuccess: () => { setF({ ...f, name: '' }); qc.invalidateQueries({ queryKey: ['db-health', 'slos'] }); },
  });
  const del = useMutation({ mutationFn: (id: number) => dbHealthApi.deleteSlo(id), onSuccess: () => qc.invalidateQueries({ queryKey: ['db-health', 'slos'] }) });
  const numeric = checks.filter((c) => /ms|seconds|%/.test(c.unit));
  return (
    <details className="group mt-3 rounded-[12px] border border-[#E6E9EF] bg-white px-4 py-3 open:pb-4" data-export-hide>
      <summary className="flex cursor-pointer list-none items-center gap-2 text-[13px] font-semibold text-[#0F172A] [&::-webkit-details-marker]:hidden"><span aria-hidden className="text-[#94A3B8] transition-transform group-open:rotate-90">›</span>Service level objectives ({q.data?.length ?? 0})</summary>
      <p className="m-0 my-1 text-[11.5px] text-[#64748B]">E.g. &ldquo;available 99.9% over 30 days&rdquo; or &ldquo;response time under 500 ms 99% of the time&rdquo;. CAIVA tracks the error budget and how fast it burns (Google SRE burn-rate alerts).</p>
      <ul className="m-0 list-none p-0 text-[12px]">{(q.data ?? []).map((s) => (
        <li key={s.id} className="border-t border-[#F1F3F7] py-1.5">
          <div className="flex flex-wrap items-center gap-2">
            <Pill tone={STATUS[s.status]} /><b className="font-medium">{s.name}</b>
            <span className="text-[#64748B]">target {s.target_pct}% · achieved {s.achieved_pct == null ? '—' : `${nfmt(s.achieved_pct)}%`} · budget left {s.budget_remaining_pct == null ? '—' : `${nfmt(s.budget_remaining_pct)}%`} · burn 1h {s.burn_rate['1h'] ?? '—'} / 6h {s.burn_rate['6h'] ?? '—'}</span>
            <button type="button" className="text-[#28578F] hover:underline" onClick={() => setOpen(open === s.id ? null : s.id)}>{open === s.id ? 'Hide' : 'Chart'}</button>
            <button type="button" className="text-[#B42318] hover:underline" onClick={() => { if (window.confirm('Delete this SLO?')) del.mutate(s.id); }}>Delete</button>
          </div>
          {open === s.id && <SloChart id={s.id} />}
        </li>))}</ul>
      <form className="mt-2 flex flex-wrap items-end gap-2 text-[12px]" onSubmit={(e) => { e.preventDefault(); add.mutate(); }}>
        <label className="flex flex-col gap-1">Name<input required value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} className={inp} placeholder="Portal availability" /></label>
        <label className="flex flex-col gap-1">Kind<select value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })} className={inp}><option value="availability">Availability</option><option value="latency">Latency / value</option></select></label>
        {f.kind === 'latency' && <>
          <label className="flex flex-col gap-1">Check<select required value={f.check_key} onChange={(e) => setF({ ...f, check_key: e.target.value })} className={inp}>
            <option value="">Choose…</option>{numeric.map((c) => <option key={c.key} value={c.key}>{c.label}</option>)}</select></label>
          <label className="flex flex-col gap-1">Good when ≤<input required type="number" step="any" value={f.threshold} onChange={(e) => setF({ ...f, threshold: e.target.value })} className={`${inp} w-[90px]`} /></label>
        </>}
        <label className="flex flex-col gap-1">Target %<input required type="number" step="any" min="1" max="99.999" value={f.target_pct} onChange={(e) => setF({ ...f, target_pct: e.target.value })} className={`${inp} w-[80px]`} /></label>
        <label className="flex flex-col gap-1">Window (days)<input required type="number" min="1" max="30" value={f.window_days} onChange={(e) => setF({ ...f, window_days: e.target.value })} className={`${inp} w-[70px]`} /></label>
        <button type="submit" className={btn} disabled={add.isPending}>Add SLO</button>
        {add.isError && <span role="alert" className="w-full text-[#991B1B]">{show(add.error)}</span>}
      </form>
    </details>
  );
}

function SloChart({ id }: { id: number }) {
  const q = useQuery({ queryKey: ['db-health', 'slo', id], queryFn: () => dbHealthApi.slo(id).then((r) => r.data) });
  return q.data?.points?.length ? <LineChart points={q.data.points.map((p) => ({ t: p.t, v: p.achieved_pct }))} unit="% good per day" height={150} /> : null;
}

/* ─── Calculated metrics (used inside the settings form) ─────────────── */

export function CalculatedEditor({ value, onChange, checkKeys }: { value: Calculated[]; onChange: (v: Calculated[]) => void; checkKeys: string[] }) {
  const set = (i: number, patch: Partial<Calculated>) => onChange(value.map((c, j) => (j === i ? { ...c, ...patch } : c)));
  return (
    <fieldset className="flex flex-col gap-2 rounded-[8px] border border-[#EEF1F5] p-2">
      <legend className="px-1 font-semibold">Calculated metrics</legend>
      <span className="text-[11.5px] text-[#64748B]">Combine check values with + − × ÷, min, max, abs, round. Variables: {checkKeys.join(', ')}. Example: <code>connections * 2 + blocking</code>.</span>
      {value.map((c, i) => (
        <div key={i} className="flex flex-wrap items-center gap-2">
          <input value={c.label} onChange={(e) => set(i, { label: e.target.value, key: `calc_${e.target.value.toLowerCase().replace(/[^a-z0-9]+/g, '_').slice(0, 40)}` })} placeholder="Label" aria-label="Calculated metric label" className={`${inp} w-[150px]`} />
          <input value={c.expr} onChange={(e) => set(i, { expr: e.target.value })} placeholder="expression" aria-label="Expression" className={`${inp} min-w-[200px] flex-1 font-mono`} />
          <input value={c.unit ?? ''} onChange={(e) => set(i, { unit: e.target.value })} placeholder="unit" aria-label="Unit" className={`${inp} w-[70px]`} />
          <input type="number" step="any" value={c.warn ?? ''} onChange={(e) => set(i, { warn: e.target.value === '' ? null : Number(e.target.value) })} placeholder="warn" aria-label="Warn at" className={`${inp} w-[70px]`} />
          <input type="number" step="any" value={c.crit ?? ''} onChange={(e) => set(i, { crit: e.target.value === '' ? null : Number(e.target.value) })} placeholder="crit" aria-label="Critical at" className={`${inp} w-[70px]`} />
          <label className="flex items-center gap-1 text-[11.5px]"><input type="checkbox" checked={!!c.low_is_bad} onChange={(e) => set(i, { low_is_bad: e.target.checked })} />low is bad</label>
          <button type="button" className="text-[#B42318]" onClick={() => onChange(value.filter((_, j) => j !== i))}>Remove</button>
        </div>))}
      <span><button type="button" className="rounded-[7px] border border-[#D7DCE3] px-2 py-0.5 text-[11.5px]"
        onClick={() => onChange([...value, { key: '', label: '', expr: '', unit: '', warn: null, crit: null, low_is_bad: false }])}>Add calculated metric</button></span>
    </fieldset>
  );
}

/* ─── Templates ─────────────────────────────────────────────────────── */

export function TemplatesBar({ conn, all }: { conn: HealthConnection; all: HealthConnection[] }) {
  const qc = useQueryClient();
  const t = useQuery({ queryKey: ['db-health', 'templates'], queryFn: () => dbHealthApi.templates().then((r) => r.data.items) });
  const [msg, setMsg] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: (name: string) => dbHealthApi.saveTemplate({ name, from_connection_id: conn.id }),
    onSuccess: () => { setMsg('Template saved.'); qc.invalidateQueries({ queryKey: ['db-health', 'templates'] }); },
    onError: (e) => setMsg(show(e)),
  });
  const apply = useMutation({
    mutationFn: ({ id, ids }: { id: number; ids: number[] }) => dbHealthApi.applyTemplate(id, ids).then((r) => r.data),
    onSuccess: (r) => { setMsg(`Applied to ${r.applied} login(s).${r.items.some((i) => !i.ok) ? ' Some skipped: ' + r.items.filter((i) => !i.ok).map((i) => i.error).join('; ') : ''}`); qc.invalidateQueries({ queryKey: ['db-health'] }); },
    onError: (e) => setMsg(show(e)),
  });
  const same = (t.data ?? []).filter((x) => x.engine === conn.engine);
  const peers = all.filter((c) => c.engine === conn.engine && c.id !== conn.id);
  return (
    <div className="mt-3 flex flex-wrap items-center gap-2 rounded-[12px] border border-[#E6E9EF] bg-white px-4 py-3 text-[12px]" data-export-hide>
      <span className="font-semibold">Templates</span>
      <button type="button" className="rounded-[7px] border border-[#D7DCE3] px-2 py-0.5" onClick={() => { const n = window.prompt('Template name (saves this login\'s schedule, thresholds, alerts and calculated metrics)'); if (n) save.mutate(n); }}>Save as template</button>
      {same.map((x) => (
        <span key={x.id} className="inline-flex items-center gap-1 rounded-[7px] border border-[#EEF1F5] px-2 py-0.5">
          {x.name}
          <button type="button" className="text-[#28578F] hover:underline" onClick={() => apply.mutate({ id: x.id, ids: [conn.id] })}>apply here</button>
          {peers.length > 0 && <button type="button" className="text-[#28578F] hover:underline" onClick={() => { if (window.confirm(`Apply "${x.name}" to all ${peers.length + 1} ${conn.engine} logins?`)) apply.mutate({ id: x.id, ids: [conn.id, ...peers.map((p) => p.id)] }); }}>apply to all {peers.length + 1}</button>}
        </span>))}
      {msg && <span role="status" className="text-[#334155]">{msg}</span>}
    </div>
  );
}

/* ─── Bulk import ───────────────────────────────────────────────────── */

const SAMPLE = 'name,kind,target,port\nCustomer portal,http,https://portal.example.com/health,\nCore DB port,tcp,10.0.0.12,5432\nEdge router,ping,10.0.0.1,';

export function BulkImport({ onDone }: { onDone: () => void }) {
  const qc = useQueryClient();
  const [csv, setCsv] = useState(SAMPLE);
  const [res, setRes] = useState<ImportResult | null>(null);
  const run = useMutation({
    mutationFn: (dry: boolean) => dbHealthApi.importChecks(csv, dry).then((r) => r.data),
    onSuccess: (r) => { setRes(r); if (!r.dry_run && r.created) { qc.invalidateQueries({ queryKey: ['db-health'] }); } },
  });
  return (
    <div className="flex w-full flex-col gap-2 text-[12.5px]">
      <p className="m-0 text-[11.5px] text-[#64748B]">One check per line (max 500). Kinds: http, tcp, ping, ftp, modbus, ipmi, zabbix, munin, checkmk. Nothing is created unless every line is valid; checks run on their schedule.</p>
      <textarea value={csv} onChange={(e) => setCsv(e.target.value)} rows={6} aria-label="Checks as CSV" className="rounded-[8px] border border-[#D7DCE3] p-2 font-mono text-[12px]" />
      <div className="flex gap-2">
        <button type="button" className="h-8 rounded-[8px] border border-[#D7DCE3] px-3" disabled={run.isPending} onClick={() => run.mutate(true)}>Validate</button>
        <button type="button" className={btn} disabled={run.isPending} onClick={() => run.mutate(false)}>Import</button>
        {res && !res.dry_run && res.created > 0 && <button type="button" className="h-8 px-2 text-[#28578F]" onClick={onDone}>Close</button>}
      </div>
      {run.isError && <span role="alert" className="text-[#991B1B]">{show(run.error)}</span>}
      {res && (
        <div>
          <p className="m-0 text-[12px]">{res.dry_run ? 'Validation' : 'Import'}: {res.created} created · {res.failed} with errors</p>
          <ul className="m-0 pl-4 text-[11.5px]">{res.items.filter((i) => !i.ok).map((i) => <li key={i.row} className="text-[#991B1B]">Line {i.row}: {i.error}</li>)}</ul>
        </div>)}
    </div>
  );
}
