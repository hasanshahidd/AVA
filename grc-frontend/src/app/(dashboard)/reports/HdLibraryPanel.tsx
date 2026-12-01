'use client';

// Help Desk report library (Halo gap #3): 41 ready-made reports for bank MIS and regulator packs
// (/helpdesk/report-library). Each is a Report Builder dataset hd_std_*: it previews through
// /reporting/query, downloads as CSV / Excel / PDF through /reporting/export and is emailed on a
// schedule like any dataset. The parameters (created between, team, department, priority, process) are
// dataset filters. Every count the ticket list can filter on links to that list (backend _drill), with
// the parameters added, so the number equals the list it opens (drill.py). The open report is ?hd=<key>.
import React, { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { AlertCircle, CalendarClock, Download, FileSpreadsheet, FileText, Library, Loader2, Search } from 'lucide-react';
import { apiClient, reportingApi, type ReportFilter } from '@/lib/api';
import { useQueryParam } from '@/lib/useQueryParam';
import { apiErrorMessage, blobErrorMessage, saveBlob, type BuilderSnapshot } from '@/lib/reportingExtrasApi';
import { HowThisWorks } from '../helpdesk/_how';
import { drillHref, type Drill } from '../helpdesk/_drill';
import { fmtCell } from './dates';
import { useWorkspaceTimeZone } from './TimeZoneSetting';
import HdChart, { type ChartKind } from './HdChart';
import { ACCENT, EmptyBlock, LIBRARY_LABELS, PanelShell, btnGhost, fieldLabel, inputCls } from './shared';

interface Opt { id: number | string; name: string }
interface LibReport {
  key: string; group: string; title: string; purpose: string; chart: ChartKind; x: string | null; y: string[];
  params: string[]; drill: Drill | null; columns: { key: string; label: string }[];
}
interface LibResp { reports: LibReport[]; options: { teams: Opt[]; departments: Opt[]; priorities: Opt[]; processes: Opt[] } }
interface Params { from: string; to: string; team: string; department: string; priority: string; process: string }

const NO_PARAMS: Params = { from: '', to: '', team: '', department: '', priority: '', process: '' };
const PREVIEW = 500;
const shiftDay = (d: string, n: number) => {
  const t = new Date(`${d}T00:00:00Z`);
  t.setUTCDate(t.getUTCDate() + n);
  return t.toISOString().slice(0, 10);
};
const stem = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '') || 'report';

/** The parameters as Report Builder filters (the engine's "after <day>" is strictly after that day). */
function toFilters(p: Params): ReportFilter[] {
  const f: ReportFilter[] = [];
  if (p.from) f.push({ col: 'created_at', op: 'after', value: shiftDay(p.from, -1) });
  if (p.to) f.push({ col: 'created_at', op: 'before', value: shiftDay(p.to, 1) });
  if (p.team) f.push({ col: 'agent_group_id', op: 'eq', value: Number(p.team) });
  if (p.department) f.push({ col: 'department_id', op: 'eq', value: Number(p.department) });
  if (p.priority) f.push({ col: 'priority_id', op: 'eq', value: Number(p.priority) });
  if (p.process) f.push({ col: 'process', op: 'eq', value: p.process });
  return f;
}

/** The ticket-list filters for a row's count: the row's own, the parameters, and the tighter of the two date ranges. */
function drillFor(p: Params, o: LibResp['options'], row: Drill): string {
  const nameOf = (list: Opt[], id: string) => list.find((x) => String(x.id) === id)?.name;
  const base: Drill = {
    created_from: p.from || undefined, created_to: p.to || undefined,
    team: p.team ? nameOf(o.teams, p.team) : undefined, department: p.department ? nameOf(o.departments, p.department) : undefined,
    priority: p.priority ? nameOf(o.priorities, p.priority) : undefined, process: p.process || undefined,
  };
  const out: Drill = { ...base, ...row };
  const later = (a?: unknown, b?: unknown) => (!a ? b : !b ? a : String(a) > String(b) ? a : b);
  const earlier = (a?: unknown, b?: unknown) => (!a ? b : !b ? a : String(a) < String(b) ? a : b);
  out.created_from = later(base.created_from, row.created_from) as string | undefined;
  out.created_to = earlier(base.created_to, row.created_to) as string | undefined;
  return drillHref(out, '/reports?tab=library');
}

const show = (v: unknown, tz?: string) =>
  v === null || v === undefined || v === '' ? '' : typeof v === 'boolean' ? (v ? 'Yes' : 'No')
    : typeof v === 'string' ? fmtCell(v, tz) : String(v);

export default function HdLibraryPanel({ onSchedule }: { onSchedule: (snap: BuilderSnapshot) => void }) {
  const [sel, setSel] = useQueryParam<string>('hd', '');
  const [q, setQ] = useState('');
  const [p, setP] = useState<Params>(NO_PARAMS);
  const [busy, setBusy] = useState('');
  const [err, setErr] = useState<string | null>(null);
  const tz = useWorkspaceTimeZone();
  const lib = useQuery({
    queryKey: ['hd-report-library'],
    queryFn: async () => (await apiClient.get<LibResp>('/helpdesk/report-library')).data,
  });
  const reports = lib.data?.reports ?? [];
  useEffect(() => { reports.forEach((r) => { LIBRARY_LABELS[r.key] = `Help Desk: ${r.title}`; }); }, [reports]);
  const current = reports.find((r) => r.key === sel) ?? reports[0] ?? null;
  const filters = useMemo(() => (current?.params.length ? toFilters(p) : []), [current?.key, p]); // eslint-disable-line react-hooks/exhaustive-deps

  const run = useQuery({
    queryKey: ['hd-report-library-run', current?.key, filters],
    enabled: !!current,
    queryFn: async () => (await reportingApi.query({ dataset: current!.key, filters, limit: PREVIEW })).data,
  });

  const groups = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const m = new Map<string, LibReport[]>();
    reports.filter((r) => !needle || `${r.title} ${r.purpose} ${r.group}`.toLowerCase().includes(needle))
      .forEach((r) => m.set(r.group, [...(m.get(r.group) ?? []), r]));
    return Array.from(m.entries());
  }, [reports, q]);

  const download = async (format: 'csv' | 'xlsx' | 'pdf') => {
    if (!current) return;
    setBusy(format);
    setErr(null);
    try {
      const res = await reportingApi.exportReport({ dataset: current.key, columns: [], filters, format });
      saveBlob(res.data as Blob, `${stem(current.title)}.${format}`);
    } catch (e) {
      setErr(await blobErrorMessage(e, 'The file could not be built. Try again.'));
    } finally {
      setBusy('');
    }
  };

  const o = lib.data?.options;
  const pick = (key: keyof Params, label: string, list: Opt[]) => (
    <label className="block min-w-[140px] flex-1">
      <span className={fieldLabel}>{label}</span>
      <select value={p[key]} onChange={(e) => setP({ ...p, [key]: e.target.value })} className={inputCls}>
        <option value="">All</option>
        {list.map((x) => <option key={x.id} value={String(x.id)}>{x.name}</option>)}
      </select>
    </label>
  );
  const rows = run.data?.rows ?? [];
  const labels = Object.fromEntries((current?.columns ?? []).map((c) => [c.key, c.label]));

  return (
    <PanelShell icon={Library} title="Help Desk report library"
      description="Ready-made Help Desk reports for MIS and regulator packs. Pick one, set the parameters, then download or schedule it.">
      {lib.error ? (
        <div className="mt-4 flex items-start gap-1.5 text-[13px] text-[var(--color-danger)]">
          <AlertCircle size={14} className="mt-0.5 flex-none" /> {apiErrorMessage(lib.error, 'The report library could not be loaded.')}
        </div>
      ) : lib.isLoading ? (
        <div className="mt-6 flex items-center gap-2 text-sm text-[var(--color-muted)]"><Loader2 size={16} className="animate-spin" /> Loading reports…</div>
      ) : (
        <div className="mt-4 grid gap-5 lg:grid-cols-[280px_minmax(0,1fr)]">
          <aside className="min-w-0">
            <label className="relative block">
              <Search size={14} className="pointer-events-none absolute left-2.5 top-2.5 text-[var(--color-muted)]" />
              <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={`Search ${reports.length} reports`} aria-label="Search reports" className={`${inputCls} pl-8`} />
            </label>
            <nav className="mt-3 max-h-[calc(100vh-260px)] min-h-[300px] space-y-3 overflow-y-auto pr-1" aria-label="Reports">
              {groups.map(([g, list]) => (
                <div key={g}>
                  <div className={fieldLabel}>{g}</div>
                  <ul className="space-y-0.5">
                    {list.map((r) => (
                      <li key={r.key}>
                        <button onClick={() => { setSel(r.key); setErr(null); }}
                          className="w-full rounded-md px-2.5 py-1.5 text-left text-[13px] leading-snug"
                          style={r.key === current?.key ? { background: 'var(--color-base-soft)', color: ACCENT, fontWeight: 600 } : { color: 'var(--color-text)' }}>
                          {r.title}
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
              {groups.length === 0 && <p className="text-[13px] text-[var(--color-muted)]">No report matches “{q}”.</p>}
            </nav>
          </aside>

          {current && (
            <div className="min-w-0 space-y-4">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="text-[15px] font-semibold text-[var(--color-text)]">{current.title}</h3>
                <HowThisWorks compact>{current.purpose}{current.params.length > 0 && ' The dates pick tickets by the day they were raised. Agents restricted to their own team see only that team’s tickets.'}</HowThisWorks>
                <div className="ml-auto flex flex-wrap items-center gap-2">
                  {(['csv', 'xlsx', 'pdf'] as const).map((f) => (
                    <button key={f} onClick={() => download(f)} disabled={!!busy} className={btnGhost}>
                      {busy === f ? <Loader2 size={15} className="animate-spin" /> : f === 'xlsx' ? <FileSpreadsheet size={15} /> : f === 'pdf' ? <FileText size={15} /> : <Download size={15} />}
                      {f === 'xlsx' ? 'Excel' : f.toUpperCase()}
                    </button>
                  ))}
                  <button className={btnGhost} title="Email this report, with these parameters, on a schedule"
                    onClick={() => onSchedule({ dataset: current.key, columns: current.columns.map((c) => c.key), filters, logic: 'AND', format: 'xlsx' })}>
                    <CalendarClock size={15} /> Schedule
                  </button>
                </div>
              </div>

              {current.params.length > 0 && o && (
                <div className="flex flex-wrap items-end gap-3">
                  {current.params.includes('dates') && (
                    <>
                      <label className="block"><span className={fieldLabel}>Raised from</span>
                        <input type="date" value={p.from} max={p.to || undefined} onChange={(e) => setP({ ...p, from: e.target.value })} className={inputCls} /></label>
                      <label className="block"><span className={fieldLabel}>To</span>
                        <input type="date" value={p.to} min={p.from || undefined} onChange={(e) => setP({ ...p, to: e.target.value })} className={inputCls} /></label>
                    </>
                  )}
                  {current.params.includes('team') && pick('team', 'Team', o.teams)}
                  {current.params.includes('department') && pick('department', 'Department', o.departments)}
                  {current.params.includes('priority') && pick('priority', 'Priority', o.priorities)}
                  {current.params.includes('process') && pick('process', 'Process', o.processes)}
                  {JSON.stringify(p) !== JSON.stringify(NO_PARAMS) && (
                    <button onClick={() => setP(NO_PARAMS)} className="pb-2 text-[12.5px] font-medium text-[var(--color-base)] hover:underline">Clear</button>
                  )}
                </div>
              )}

              {err && <div role="alert" className="flex items-start gap-1.5 text-[13px] text-[var(--color-danger)]"><AlertCircle size={14} className="mt-0.5 flex-none" /> {err}</div>}
              {run.isLoading ? (
                <div className="flex items-center gap-2 py-6 text-sm text-[var(--color-muted)]"><Loader2 size={16} className="animate-spin" /> Running…</div>
              ) : run.error ? (
                <div className="flex items-start gap-1.5 text-[13px] text-[var(--color-danger)]"><AlertCircle size={14} className="mt-0.5 flex-none" /> {apiErrorMessage(run.error, 'The report could not run.')}</div>
              ) : rows.length === 0 ? (
                <EmptyBlock icon={Library} title="Nothing to report">No tickets match these parameters yet.</EmptyBlock>
              ) : (
                <>
                  <HdChart kind={current.chart} rows={rows} x={current.x} y={current.y} labels={labels} />
                  <div className="flex items-center gap-3 text-[12px] text-[var(--color-muted)]">
                    <span>{(run.data?.total ?? rows.length).toLocaleString()} row{run.data?.total === 1 ? '' : 's'}{(run.data?.total ?? 0) > rows.length && ` · showing ${rows.length}; download for all`}</span>
                    {current.drill && o && (
                      <Link href={drillFor(p, o, current.drill)} className="font-semibold text-[var(--color-base)] hover:underline">Open these tickets in the list</Link>
                    )}
                  </div>
                  <div className="max-h-[480px] overflow-auto rounded-lg border border-[var(--color-border)]">
                    <table className="min-w-full text-left text-[12.5px]">
                      <thead className="sticky top-0 bg-[var(--color-subtle)]">
                        <tr>{current.columns.map((c) => <th key={c.key} className="whitespace-nowrap px-3 py-2 font-semibold text-[var(--color-text)]">{c.label}</th>)}</tr>
                      </thead>
                      <tbody>
                        {rows.map((r, i) => {
                          const d = (r._drill ?? {}) as Record<string, Drill>;
                          return (
                            <tr key={i} className="border-t border-[var(--color-border)]">
                              {current.columns.map((c) => {
                                const v = show(r[c.key], tz);
                                return (
                                  <td key={c.key} className="max-w-[320px] truncate whitespace-nowrap px-3 py-1.5 text-[var(--color-text)]" title={v}>
                                    {d[c.key] && o && Number(r[c.key]) > 0
                                      ? <Link href={drillFor(p, o, d[c.key])} className="font-medium text-[var(--color-base)] hover:underline" title="Open these tickets">{v}</Link>
                                      : v}
                                  </td>
                                );
                              })}
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
            </div>
          )}
        </div>
      )}
    </PanelShell>
  );
}
