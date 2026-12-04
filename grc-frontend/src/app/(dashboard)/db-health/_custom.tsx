'use client';

/** Custom views: saved dashboards of up to 12 panels, each one login + one metric (perf series or a check's
 * history). Data: /db-health/views (writes need execute permission), /perf and /metrics for the panels. */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Plus, Trash2 } from 'lucide-react';
import { dbHealthApi, ENGINE_LABEL, type CustomView, type HealthConnection, type PerfRange, type ViewPanel } from '@/lib/dbHealthApi';
import { CARD_SHADOW, Empty } from '../dashboard/_components/kit';
import { ChartSkeleton, PERF_METRICS, PERF_RANGES, PerfChart, SeriesChart, chip, errText, perfQuery } from './_perf';

const box = `rounded-[14px] border border-[#E2E5EC] bg-white p-[16px] ${CARD_SHADOW}`;
const inp = 'h-8 rounded-[8px] border border-[#D7DCE3] px-2 text-[12px]';
const btn = 'inline-flex h-8 items-center gap-1 rounded-[8px] border border-[#D7DCE3] bg-white px-3 text-[12px] font-medium text-[#334155] hover:bg-[#F8FAFC] disabled:opacity-60';
const MAX_PANELS = 12;

const catalogueQuery = (engine: string) => ({
  queryKey: ['db-health', 'catalogue', engine],
  queryFn: () => dbHealthApi.catalogue(engine).then((r) => r.data.items),
  enabled: !!engine, staleTime: 300000,
});

export function CustomViews({ conns }: { conns: HealthConnection[] }) {
  const q = useQuery({ queryKey: ['db-health', 'views'], queryFn: () => dbHealthApi.views().then((r) => r.data.items) });
  const [sel, setSel] = useState<number | null>(null);
  const [editing, setEditing] = useState<CustomView | 'new' | null>(null);
  const views = q.data ?? [];
  const current = views.find((v) => v.id === sel) ?? views[0];
  return (
    <div className="flex flex-col gap-3">
      <section className={`${box} flex flex-wrap items-center gap-2`} aria-label="Custom views">
        <h2 className="m-0 mr-1 !text-[13.5px] font-semibold">Custom views</h2>
        {q.isLoading ? <span className="text-[12px] text-[#64748B]">Loading…</span>
          : views.map((v) => <button key={v.id} type="button" aria-pressed={current?.id === v.id} className={chip(current?.id === v.id)}
            onClick={() => { setSel(v.id); setEditing(null); }}>{v.name}</button>)}
        <button type="button" className={`${btn} ml-auto`} onClick={() => setEditing('new')}><Plus size={13} aria-hidden /> New view</button>
      </section>
      {q.isError && <p role="alert" className="m-0 text-[12px] text-[#991B1B]">{errText(q.error)}</p>}
      {editing ? (
        <ViewForm key={editing === 'new' ? 'new' : editing.id} view={editing === 'new' ? null : editing} conns={conns.filter((c) => c.supported)}
          onDone={(v) => { setEditing(null); if (v) setSel(v.id); }} />
      ) : current ? (
        <ViewBoard view={current} conns={conns} onEdit={() => setEditing(current)} onDeleted={() => setSel(null)} />
      ) : !q.isLoading && !q.isError ? (
        <section className={box}><Empty title="No custom views yet" body="Put the charts you watch together on one screen, e.g. CPU of every production SQL Server, or blocking and waits of one login." /></section>
      ) : null}
    </div>
  );
}

function ViewBoard({ view, conns, onEdit, onDeleted }: { view: CustomView; conns: HealthConnection[]; onEdit: () => void; onDeleted: () => void }) {
  const qc = useQueryClient();
  const [range, setRange] = useState<PerfRange>('6h');
  const del = useMutation({
    mutationFn: () => dbHealthApi.deleteView(view.id),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['db-health', 'views'] }); onDeleted(); },
  });
  return (
    <section className={box} aria-label={view.name}>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <h3 className="m-0 !text-[13.5px] font-semibold">{view.name}</h3>
        {view.created_by && <span className="text-[11px] text-[#64748B]">by {view.created_by}</span>}
        <span role="group" aria-label="Time range" className="ml-auto flex gap-1">
          {PERF_RANGES.map((r) => <button key={r} type="button" aria-pressed={range === r} className={chip(range === r)} onClick={() => setRange(r)}>{r}</button>)}
        </span>
        <button type="button" className={btn} onClick={onEdit}>Edit</button>
        <button type="button" className={`${btn} !border-[#F3C0BE] !text-[#B42318]`} disabled={del.isPending}
          onClick={() => { if (window.confirm(`Delete the view "${view.name}"? The charts' data is not affected.`)) del.mutate(); }}>
          <Trash2 size={13} aria-hidden /> Delete</button>
      </div>
      {del.isError && <p role="alert" className="m-0 mb-2 text-[12px] text-[#991B1B]">{errText(del.error)}</p>}
      {!view.panels.length ? <Empty compact title="This view has no panels" body="Edit it to add charts." />
        : <div className="grid grid-cols-1 gap-3 lg:grid-cols-2 2xl:grid-cols-3">
          {view.panels.map((p, i) => <Panel key={i} p={p} range={range} conn={conns.find((c) => c.id === p.connection_id)} />)}
        </div>}
    </section>
  );
}

function Panel({ p, range, conn }: { p: ViewPanel; range: PerfRange; conn?: HealthConnection }) {
  const who = conn?.name ?? `Login #${p.connection_id}`;
  if (p.metric.startsWith('check:')) return <CheckPanel p={p} range={range} who={who} engine={conn?.engine ?? ''} />;
  return <PerfPanel p={p} range={range} who={who} engine={conn?.engine} />;
}

function PerfPanel({ p, range, who, engine }: { p: ViewPanel; range: PerfRange; who: string; engine?: string }) {
  const q = useQuery(perfQuery(p.connection_id, range));
  const label = PERF_METRICS.find((m) => m.key === p.metric)?.label ?? p.metric;
  if (q.isLoading) return <ChartSkeleton />;
  if (q.isError) return <div className="rounded-[10px] border border-[#E2E8F0] p-3 text-[12px]"><b>{p.title || `${who} · ${label}`}</b><p role="alert" className="m-0 mt-1 text-[#991B1B]">{errText(q.error)}</p></div>;
  return <PerfChart kind={p.metric as typeof PERF_METRICS[number]['key']} data={q.data!} engine={engine} title={p.title || `${who} · ${label}`} />;
}

function CheckPanel({ p, range, who, engine }: { p: ViewPanel; range: PerfRange; who: string; engine: string }) {
  const key = p.metric.slice('check:'.length);
  const q = useQuery({ queryKey: ['db-health', 'metrics', p.connection_id, key, range], queryFn: () => dbHealthApi.metrics(p.connection_id, key, range).then((r) => r.data) });
  const cat = useQuery(catalogueQuery(engine));
  const c = cat.data?.find((x) => x.key === key);
  if (q.isLoading) return <ChartSkeleton />;
  const title = p.title || `${who} · ${c?.label ?? key}`;
  if (q.isError) return <div className="rounded-[10px] border border-[#E2E8F0] p-3 text-[12px]"><b>{title}</b><p role="alert" className="m-0 mt-1 text-[#991B1B]">{errText(q.error)}</p></div>;
  return <SeriesChart title={title} points={q.data?.points ?? []} range={range} unit={c?.unit} />;
}

function ViewForm({ view, conns, onDone }: { view: CustomView | null; conns: HealthConnection[]; onDone: (v: CustomView | null) => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState(view?.name ?? '');
  const [panels, setPanels] = useState<ViewPanel[]>(view?.panels ?? []);
  const save = useMutation({
    mutationFn: () => {
      const body = { name: name.trim(), panels: panels.map((p) => ({ ...p, title: p.title?.trim() || null })) };
      return (view ? dbHealthApi.saveView(view.id, body) : dbHealthApi.addView(body)).then((r) => r.data);
    },
    onSuccess: (v) => { qc.invalidateQueries({ queryKey: ['db-health', 'views'] }); onDone(v); },
  });
  const set = (i: number, patch: Partial<ViewPanel>) => setPanels((ps) => ps.map((p, j) => (j === i ? { ...p, ...patch } : p)));
  const valid = name.trim().length >= 1 && name.trim().length <= 100 && panels.every((p) => p.connection_id && p.metric);
  return (
    <form className={`${box} flex flex-col gap-3 text-[12.5px]`} aria-label={view ? `Edit ${view.name}` : 'New view'} onSubmit={(e) => { e.preventDefault(); if (valid) save.mutate(); }}>
      <h3 className="m-0 !text-[13.5px] font-semibold">{view ? `Edit "${view.name}"` : 'New view'}</h3>
      <label className="flex flex-wrap items-center gap-2">Name
        <input value={name} maxLength={100} onChange={(e) => setName(e.target.value)} required className={`${inp} min-w-[240px] flex-1`} placeholder="e.g. Production SQL Servers" /></label>
      <fieldset className="flex flex-col gap-2 rounded-[8px] border border-[#EEF1F5] p-2">
        <legend className="px-1 font-semibold">Panels ({panels.length}/{MAX_PANELS})</legend>
        {!conns.length && <p className="m-0 text-[12px] text-[#64748B]">No monitored logins to chart yet.</p>}
        {panels.map((p, i) => <PanelRow key={i} i={i} p={p} conns={conns} onChange={(patch) => set(i, patch)} onRemove={() => setPanels((ps) => ps.filter((_, j) => j !== i))} />)}
        <button type="button" className={`${btn} self-start`} disabled={panels.length >= MAX_PANELS || !conns.length}
          onClick={() => setPanels((ps) => [...ps, { connection_id: ps[ps.length - 1]?.connection_id ?? conns[0].id, metric: 'cpu', title: null }])}>
          <Plus size={13} aria-hidden /> Add panel</button>
      </fieldset>
      <div className="flex flex-wrap items-center gap-2">
        <button type="submit" disabled={!valid || save.isPending} className="h-8 rounded-[8px] bg-[#28578F] px-4 text-[12.5px] font-semibold text-white disabled:opacity-60">{save.isPending ? 'Saving…' : 'Save view'}</button>
        <button type="button" className={btn} onClick={() => onDone(null)}>Cancel</button>
        {save.isError && <span role="alert" className="text-[12px] text-[#991B1B]">{errText(save.error)}</span>}
      </div>
    </form>
  );
}

function PanelRow({ i, p, conns, onChange, onRemove }: { i: number; p: ViewPanel; conns: HealthConnection[]; onChange: (patch: Partial<ViewPanel>) => void; onRemove: () => void }) {
  const engine = conns.find((c) => c.id === p.connection_id)?.engine ?? '';
  const cat = useQuery(catalogueQuery(engine));
  return (
    <div className="flex flex-wrap items-center gap-2 border-t border-[#F1F3F7] pt-2 first-of-type:border-0">
      <span className="w-5 text-right text-[11px] text-[#64748B]">{i + 1}.</span>
      <select aria-label={`Panel ${i + 1} login`} value={p.connection_id} className={`${inp} max-w-[220px]`}
        onChange={(e) => onChange({ connection_id: Number(e.target.value), ...(p.metric.startsWith('check:') ? { metric: 'cpu' } : {}) })}>
        {!conns.some((c) => c.id === p.connection_id) && <option value={p.connection_id}>Login #{p.connection_id}</option>}
        {conns.map((c) => <option key={c.id} value={c.id}>{c.name} ({ENGINE_LABEL[c.engine] ?? c.engine})</option>)}
      </select>
      <select aria-label={`Panel ${i + 1} metric`} value={p.metric} className={`${inp} max-w-[240px]`} onChange={(e) => onChange({ metric: e.target.value as ViewPanel['metric'] })}>
        <optgroup label="Performance">{PERF_METRICS.map((m) => <option key={m.key} value={m.key}>{m.label}</option>)}</optgroup>
        <optgroup label={cat.isLoading ? 'Checks (loading…)' : 'Check history'}>
          {(cat.data ?? []).map((c) => <option key={c.key} value={`check:${c.key}`}>{c.label}{c.unit ? ` (${c.unit})` : ''}</option>)}
          {p.metric.startsWith('check:') && !cat.data?.some((c) => `check:${c.key}` === p.metric) && <option value={p.metric}>{p.metric.slice(6)}</option>}
        </optgroup>
      </select>
      <input aria-label={`Panel ${i + 1} title (optional)`} value={p.title ?? ''} maxLength={100} placeholder="Title (optional)"
        onChange={(e) => onChange({ title: e.target.value })} className={`${inp} min-w-[140px] flex-1`} />
      <button type="button" onClick={onRemove} aria-label={`Remove panel ${i + 1}`} className="grid h-8 w-8 place-items-center rounded-[8px] text-[#B42318] hover:bg-[#FDECEC]"><Trash2 size={14} aria-hidden /></button>
    </div>
  );
}

