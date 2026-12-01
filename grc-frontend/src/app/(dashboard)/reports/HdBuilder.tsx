'use client';

// No-code Help Desk report builder (Halo gap #3, row 62). Pick a dataset (a report view), columns, typed
// filters, a group-by with one aggregate, a sort and a chart; Preview runs it. The server compiles the choices
// to one read-only SELECT with bound values (helpdesk_native/report_builder.py) and runs it inside the same
// walls as script reports. Save keeps it private or (Help Desk admins) shares it with a role; a saved report
// runs, exports and is scheduled like a script report.
import React, { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { AlertCircle, CalendarClock, Download, FileSpreadsheet, Loader2, Play, Plus, Save, Trash2, X } from 'lucide-react';
import { apiClient } from '@/lib/api';
import { apiErrorMessage, blobErrorMessage, saveBlob } from '@/lib/reportingExtrasApi';
import { HowThisWorks } from '../helpdesk/_how';
import { fmtCell } from './dates';
import { useWorkspaceTimeZone } from './TimeZoneSetting';
import HdChart, { type ChartKind } from './HdChart';
import { ACCENT, ConfirmButton, EmptyBlock, btnGhost, btnPrimary, fieldLabel, inputCls, labelize } from './shared';

type ColType = 'text' | 'number' | 'date' | 'bool';
interface Col { name: string; description: string; type: ColType }
interface Catalog {
  datasets: { name: string; label: string; columns: Col[] }[];
  ops: Record<ColType, string[]>; aggregates: string[]; charts: ChartKind[];
  can_share: boolean; roles: { id: number; name: string }[];
}
interface Filter { column: string; op: string; value?: unknown }
export interface BuilderSpec {
  dataset: string; columns: string[]; filters: Filter[]; group_by: string[];
  aggregate: { fn: string; column: string | null } | null; sort: { column: string; dir: 'asc' | 'desc' } | null;
  chart: ChartKind; limit: number;
}
export interface BuilderReport {
  id: number; name: string; description: string | null; spec: BuilderSpec | null;
  visibility: string; shared_role_id: number | null; can_edit: boolean;
}
interface RunResp { columns: string[]; rows: unknown[][]; row_count: number; shown: number; truncated: boolean }

const OP_LABEL: Record<string, string> = {
  eq: 'is', neq: 'is not', contains: 'contains', not_contains: 'does not contain', starts_with: 'starts with',
  in: 'is one of', is_empty: 'is empty', not_empty: 'is not empty', gt: 'is more than', gte: 'is at least',
  lt: 'is less than', lte: 'is at most', between: 'is between', on: 'is on', before: 'is before', after: 'is after',
  last_days: 'is in the last (days)', is_true: 'is yes', is_false: 'is no',
};
const NO_VALUE = new Set(['is_empty', 'not_empty', 'is_true', 'is_false']);
const AGG_LABEL: Record<string, string> = { count: 'Count', sum: 'Sum', avg: 'Average', min: 'Minimum', max: 'Maximum', median: 'Median' };
const CHART_LABEL: Record<ChartKind, string> = { table: 'Table only', bar: 'Bar chart', line: 'Line chart', pie: 'Pie chart' };
const BLANK: BuilderSpec = { dataset: 'rpt_hd_tickets', columns: [], filters: [], group_by: ['team'], aggregate: { fn: 'count', column: null }, sort: null, chart: 'bar', limit: 1000 };
const MAX_GROUP = 3;
const cell = (v: unknown, tz?: string) => (v === null || v === undefined ? '' : typeof v === 'boolean' ? (v ? 'Yes' : 'No') : typeof v === 'string' ? fmtCell(v, tz) : String(v));

/** The value the server expects for an operator ("in": a list; "between": a pair). */
function wire(f: Filter): Filter {
  if (NO_VALUE.has(f.op)) return { column: f.column, op: f.op };
  if (f.op === 'in') return { ...f, value: String(f.value ?? '').split(',').map((s) => s.trim()).filter(Boolean) };
  return f;
}

export default function HdBuilder({ report, onSaved, onDeleted, onSchedule }: {
  report: BuilderReport | null;
  onSaved: (id: number) => void;
  onDeleted: () => void;
  onSchedule: (r: { id: number; name: string }) => void;
}) {
  const tz = useWorkspaceTimeZone();
  const cat = useQuery({ queryKey: ['hd-report-builder-catalog'], queryFn: async () => (await apiClient.get<Catalog>('/helpdesk/report-builder/catalog')).data });
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [spec, setSpec] = useState<BuilderSpec>(BLANK);
  const [share, setShare] = useState<{ visibility: string; role: number | null }>({ visibility: 'private', role: null });
  const [result, setResult] = useState<RunResp | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState('');

  useEffect(() => {
    setName(report?.name ?? '');
    setDescription(report?.description ?? '');
    setSpec(report?.spec ?? BLANK);
    setShare({ visibility: report?.visibility === 'role' ? 'role' : 'private', role: report?.shared_role_id ?? null });
    setResult(null);
    setErr(null);
  }, [report?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const ds = cat.data?.datasets.find((d) => d.name === spec.dataset);
  const cols = ds?.columns ?? [];
  const typeOf = (c: string) => cols.find((x) => x.name === c)?.type ?? 'text';
  const grouped = spec.group_by.length > 0;
  const aggAlias = spec.aggregate ? (spec.aggregate.column ? `${spec.aggregate.fn}_${spec.aggregate.column}` : 'count') : 'count';
  const outCols = grouped ? [...spec.group_by, aggAlias] : spec.columns;
  const canEdit = !report || report.can_edit;
  const dirty = !!report && JSON.stringify({ n: name, d: description ?? '', s: spec, v: share }) !==
    JSON.stringify({ n: report.name, d: report.description ?? '', s: report.spec, v: { visibility: report.visibility === 'role' ? 'role' : 'private', role: report.shared_role_id } });
  const set = (patch: Partial<BuilderSpec>) => { setSpec((s) => ({ ...s, ...patch })); setResult(null); };
  const body = () => ({ ...spec, filters: spec.filters.map(wire), sort: spec.sort && outCols.includes(spec.sort.column) ? spec.sort : null });

  const call = async (what: string, fn: () => Promise<void>) => {
    setBusy(what);
    setErr(null);
    try { await fn(); } catch (e) {
      setErr(what === 'csv' || what === 'xlsx' ? await blobErrorMessage(e, 'The file could not be built.') : apiErrorMessage(e, 'That did not work. Check the report and try again.'));
    } finally { setBusy(''); }
  };
  const preview = () => call('run', async () => { setResult((await apiClient.post<RunResp>('/helpdesk/report-builder/preview', { spec: body() })).data); });
  const exportAs = (format: 'csv' | 'xlsx') => call(format, async () => {
    const res = await apiClient.post('/helpdesk/report-builder/export', { spec: body(), format }, { responseType: 'blob' });
    saveBlob(res.data as Blob, `${(name || 'help-desk-report').toLowerCase().replace(/[^a-z0-9]+/g, '-')}.${format}`);
  });
  const save = () => {
    if (!name.trim()) return setErr('Give the report a name.');
    if (share.visibility === 'role' && !share.role) return setErr('Pick the role to share this report with.');
    return call('save', async () => {
      const payload = { name: name.trim(), description: description.trim() || null, spec: body(), visibility: share.visibility, shared_role_id: share.visibility === 'role' ? share.role : null };
      const res = report ? await apiClient.put<{ id: number }>(`/helpdesk/report-builder/${report.id}`, payload)
        : await apiClient.post<{ id: number }>('/helpdesk/report-builder', payload);
      onSaved(res.data.id);
    });
  };
  const remove = () => call('delete', async () => { await apiClient.delete(`/helpdesk/script-reports/${report!.id}`); onDeleted(); });

  const records = useMemo(() => (result ? result.rows.map((r) => Object.fromEntries(result.columns.map((c, i) => [c, r[i]]))) : []), [result]);
  if (cat.isLoading) return <div className="flex items-center gap-2 text-sm text-[var(--color-muted)]"><Loader2 size={16} className="animate-spin" /> Loading the builder…</div>;
  if (cat.error || !cat.data) return <div className="text-[13px] text-[var(--color-danger)]">{apiErrorMessage(cat.error, 'The report builder could not be loaded.')}</div>;
  const ops = cat.data.ops;
  const sel = `${inputCls} w-auto`;
  const roles = cat.data.roles.length ? cat.data.roles : report?.shared_role_id ? [{ id: report.shared_role_id, name: 'The shared role' }] : [];

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2">
        <h3 className="text-[15px] font-semibold text-[var(--color-text)]">{report ? report.name : 'New report'}</h3>
        <HowThisWorks compact>
          Pick a dataset and either the columns to list or a group-by with one figure (count, sum, average, minimum, maximum
          or median). Filters match on the column&apos;s type. Preview runs it read-only over the Help Desk reporting views.
          A saved report is yours alone unless a Help Desk administrator shares it with a role; it can be run, downloaded
          and emailed on a schedule.
        </HowThisWorks>
      </div>
      <fieldset disabled={!canEdit} className="space-y-4">
        <div className="grid gap-3 md:grid-cols-[1fr_1fr_200px_160px]">
          <label className="block"><span className={fieldLabel}>Name</span>
            <input value={name} maxLength={200} onChange={(e) => setName(e.target.value)} placeholder="e.g. Open tickets per team" className={inputCls} /></label>
          <label className="block"><span className={fieldLabel}>Description (optional)</span>
            <input value={description} maxLength={500} onChange={(e) => setDescription(e.target.value)} className={inputCls} /></label>
          <label className="block"><span className={fieldLabel}>Dataset</span>
            <select value={spec.dataset} className={inputCls}
              onChange={(e) => set({ dataset: e.target.value, columns: [], filters: [], group_by: [], aggregate: { fn: 'count', column: null }, sort: null })}>
              {cat.data.datasets.map((d) => <option key={d.name} value={d.name}>{d.label}</option>)}
            </select></label>
          <label className="block"><span className={fieldLabel}>Chart</span>
            <select value={spec.chart} onChange={(e) => set({ chart: e.target.value as ChartKind })} className={inputCls}>
              {cat.data.charts.map((c) => <option key={c} value={c}>{CHART_LABEL[c]}</option>)}
            </select></label>
        </div>

        <div>
          <span className={fieldLabel}>Group by (up to {MAX_GROUP}) · or leave empty to list columns</span>
          <Chips cols={cols} picked={spec.group_by} max={MAX_GROUP} onChange={(g) => set({ group_by: g, aggregate: g.length ? spec.aggregate ?? { fn: 'count', column: null } : spec.aggregate })} />
        </div>
        {grouped ? (
          <div className="flex flex-wrap items-end gap-3">
            <label className="block"><span className={fieldLabel}>Figure</span>
              <select value={spec.aggregate?.fn ?? 'count'} className={sel} onChange={(e) => set({ aggregate: { fn: e.target.value, column: e.target.value === 'count' ? null : cols.find((c) => c.type === 'number')?.name ?? null } })}>
                {cat.data.aggregates.map((a) => <option key={a} value={a}>{AGG_LABEL[a] ?? a}</option>)}
              </select></label>
            <label className="block"><span className={fieldLabel}>Of</span>
              <select value={spec.aggregate?.column ?? ''} className={sel} onChange={(e) => set({ aggregate: { fn: spec.aggregate?.fn ?? 'count', column: e.target.value || null } })}>
                {(spec.aggregate?.fn ?? 'count') === 'count' && <option value="">Rows</option>}
                {cols.filter((c) => ({ count: true, sum: c.type === 'number', avg: c.type === 'number', median: c.type === 'number', min: c.type === 'number' || c.type === 'date', max: c.type === 'number' || c.type === 'date' } as Record<string, boolean>)[spec.aggregate?.fn ?? 'count'])
                  .map((c) => <option key={c.name} value={c.name}>{labelize(c.name)}</option>)}
              </select></label>
          </div>
        ) : (
          <div>
            <span className={fieldLabel}>Columns</span>
            <Chips cols={cols} picked={spec.columns} max={40} onChange={(c) => set({ columns: c })} />
          </div>
        )}

        <div>
          <span className={fieldLabel}>Filters (all must match)</span>
          <div className="space-y-2">
            {spec.filters.map((f, i) => {
              const kind = typeOf(f.column);
              const upd = (patch: Partial<Filter>) => set({ filters: spec.filters.map((x, j) => (j === i ? { ...x, ...patch } : x)) });
              const pair = Array.isArray(f.value) ? (f.value as string[]) : ['', ''];
              const type = kind === 'date' && f.op !== 'last_days' ? 'date' : kind === 'number' || f.op === 'last_days' ? 'number' : 'text';
              return (
                <div key={i} className="flex flex-wrap items-center gap-2">
                  <select aria-label="Filter column" value={f.column} className={sel} onChange={(e) => upd({ column: e.target.value, op: ops[typeOf(e.target.value)][0], value: '' })}>
                    {cols.map((c) => <option key={c.name} value={c.name}>{labelize(c.name)}</option>)}
                  </select>
                  <select aria-label="Condition" value={f.op} className={sel} onChange={(e) => upd({ op: e.target.value, value: e.target.value === 'between' ? ['', ''] : '' })}>
                    {ops[kind].map((o) => <option key={o} value={o}>{OP_LABEL[o] ?? o}</option>)}
                  </select>
                  {!NO_VALUE.has(f.op) && (f.op === 'between' ? (
                    <>
                      <input aria-label="From" type={type} value={pair[0]} onChange={(e) => upd({ value: [e.target.value, pair[1]] })} className={sel} />
                      <span className="text-[12px] text-[var(--color-muted)]">and</span>
                      <input aria-label="To" type={type} value={pair[1]} onChange={(e) => upd({ value: [pair[0], e.target.value] })} className={sel} />
                    </>
                  ) : (
                    <input aria-label="Value" type={type} value={String(f.value ?? '')} placeholder={f.op === 'in' ? 'a, b, c' : ''} onChange={(e) => upd({ value: e.target.value })} className={sel} />
                  ))}
                  <button type="button" aria-label="Remove filter" onClick={() => set({ filters: spec.filters.filter((_, j) => j !== i) })} className="rounded p-1 text-[var(--color-muted)] hover:bg-[var(--color-subtle)]"><X size={14} /></button>
                </div>
              );
            })}
            {cols.length > 0 && (
              <button type="button" onClick={() => set({ filters: [...spec.filters, { column: cols[0].name, op: ops[cols[0].type][0], value: '' }] })} className="inline-flex items-center gap-1 text-[12.5px] font-semibold text-[var(--color-base)] hover:underline">
                <Plus size={13} /> Add filter
              </button>
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-end gap-3">
          <label className="block"><span className={fieldLabel}>Sort by</span>
            <select value={spec.sort?.column ?? ''} className={sel} onChange={(e) => set({ sort: e.target.value ? { column: e.target.value, dir: spec.sort?.dir ?? 'desc' } : null })}>
              <option value="">{grouped ? 'Largest figure first' : 'No order'}</option>
              {outCols.map((c) => <option key={c} value={c}>{labelize(c)}</option>)}
            </select></label>
          {spec.sort && (
            <select aria-label="Sort direction" value={spec.sort.dir} className={sel} onChange={(e) => set({ sort: { ...spec.sort!, dir: e.target.value as 'asc' | 'desc' } })}>
              <option value="asc">Ascending</option><option value="desc">Descending</option>
            </select>
          )}
          <label className="block"><span className={fieldLabel}>Row limit</span>
            <input type="number" min={1} max={10000} value={spec.limit} onChange={(e) => set({ limit: Math.max(1, Math.min(10000, Number(e.target.value) || 1)) })} className={`${inputCls} w-28`} /></label>
          <label className="block"><span className={fieldLabel}>Who can see it</span>
            <select value={share.visibility === 'role' ? String(share.role ?? '') : 'private'} className={sel}
              onChange={(e) => setShare(e.target.value === 'private' ? { visibility: 'private', role: null } : { visibility: 'role', role: Number(e.target.value) })}>
              <option value="private">Only me</option>
              {(cat.data.can_share || share.visibility === 'role') && roles.map((r) => <option key={r.id} value={String(r.id)}>Shared with {r.name}</option>)}
            </select></label>
        </div>
      </fieldset>

      <div className="flex flex-wrap items-center gap-2">
        <button onClick={preview} disabled={!!busy} className={btnPrimary} style={{ background: ACCENT }}>
          {busy === 'run' ? <Loader2 size={15} className="animate-spin" /> : <Play size={15} />} Preview
        </button>
        {canEdit && (
          <button onClick={save} disabled={!!busy || (!!report && !dirty)} className={btnGhost}>
            {busy === 'save' ? <Loader2 size={15} className="animate-spin" /> : <Save size={15} />} {report ? 'Save changes' : 'Save'}
          </button>
        )}
        <button onClick={() => exportAs('csv')} disabled={!!busy} className={btnGhost}>{busy === 'csv' ? <Loader2 size={15} className="animate-spin" /> : <Download size={15} />} CSV</button>
        <button onClick={() => exportAs('xlsx')} disabled={!!busy} className={btnGhost}>{busy === 'xlsx' ? <Loader2 size={15} className="animate-spin" /> : <FileSpreadsheet size={15} />} Excel</button>
        {report && (
          <button onClick={() => onSchedule({ id: report.id, name: report.name })} disabled={!!busy || dirty} className={btnGhost}
            title={dirty ? 'Save your changes first: a schedule sends the saved report.' : undefined}>
            <CalendarClock size={15} /> Schedule
          </button>
        )}
        {report && canEdit && <ConfirmButton label="Delete" confirmLabel="Delete report" busy={busy === 'delete'} onConfirm={remove} icon={<Trash2 size={13} />} />}
      </div>
      {err && <div role="alert" className="flex items-start gap-1.5 text-[13px] text-[var(--color-danger)]"><AlertCircle size={14} className="mt-0.5 flex-none" /> {err}</div>}
      {result && (result.rows.length === 0 ? (
        <EmptyBlock icon={Play} title="No rows">Loosen the filters and preview again.</EmptyBlock>
      ) : (
        <>
          <HdChart kind={spec.chart} rows={records} x={result.columns[0] ?? null} y={result.columns.slice(1)} labels={Object.fromEntries(result.columns.map((c) => [c, labelize(c)]))} />
          <p className="text-[12px] text-[var(--color-muted)]">{result.row_count.toLocaleString()} row{result.row_count === 1 ? '' : 's'}{result.shown < result.row_count && ` · showing ${result.shown}; download for all`}</p>
          <div className="max-h-[420px] overflow-auto rounded-lg border border-[var(--color-border)]">
            <table className="min-w-full text-left text-[12.5px]">
              <thead className="sticky top-0 bg-[var(--color-subtle)]"><tr>{result.columns.map((c) => <th key={c} className="whitespace-nowrap px-3 py-2 font-semibold">{labelize(c)}</th>)}</tr></thead>
              <tbody>{result.rows.map((r, i) => <tr key={i} className="border-t border-[var(--color-border)]">{r.map((v, j) => <td key={j} className="max-w-[320px] truncate whitespace-nowrap px-3 py-1.5">{cell(v, tz)}</td>)}</tr>)}</tbody>
            </table>
          </div>
        </>
      ))}
    </div>
  );
}

function Chips({ cols, picked, max, onChange }: { cols: Col[]; picked: string[]; max: number; onChange: (v: string[]) => void }) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {cols.map((c) => {
        const on = picked.includes(c.name);
        return (
          <button key={c.name} type="button" title={c.description} aria-pressed={on}
            disabled={!on && picked.length >= max}
            onClick={() => onChange(on ? picked.filter((x) => x !== c.name) : [...picked, c.name])}
            className="rounded-full border px-2.5 py-0.5 text-[12px] disabled:opacity-40"
            style={on ? { borderColor: ACCENT, background: 'var(--color-base-soft)', color: ACCENT, fontWeight: 600 } : { borderColor: 'var(--color-border)' }}>
            {labelize(c.name)}
          </button>
        );
      })}
    </div>
  );
}
