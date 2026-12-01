'use client';

// Script reports (Help Desk, RFP row 34): read-only SQL over the rpt_hd_* reporting views.
// Admins (helpdesk:reports:script) write, run, save, export and schedule a query; report viewers
// run, export and schedule a saved one. The server checks every query (one SELECT/WITH, views only,
// no write keywords or system functions) and runs it read-only with a time limit and a row cap.
// The open report is in the URL (?script=<id> | new), so Back and reload return to it.
import React, { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertCircle, CalendarClock, ChevronDown, ChevronRight, Code2, Download, FileSpreadsheet, Loader2, Play, Plus, Save,
  Table2, Trash2,
} from 'lucide-react';
import { useToast } from '@/components/ui';
import { apiClient } from '@/lib/api';
import { useQueryParam } from '@/lib/useQueryParam';
import { apiErrorMessage, blobErrorMessage, saveBlob } from '@/lib/reportingExtrasApi';
import { HowThisWorks } from '../helpdesk/_how';
import HdBuilder, { type BuilderSpec } from './HdBuilder';
import { fmtCell } from './dates';
import { useWorkspaceTimeZone } from './TimeZoneSetting';
import { ACCENT, ConfirmButton, EmptyBlock, PanelShell, btnGhost, btnPrimary, fieldLabel, fmtWhen, inputCls } from './shared';

interface ViewCol { name: string; description: string }
interface ViewDef { name: string; label: string; columns: ViewCol[] }
interface ScriptReport {
  id: number; name: string; description: string | null; sql: string;
  updated_by: string | null; updated_at: string | null; last_run_at: string | null; last_row_count: number | null;
  /** r18: made with the no-code builder (private, or shared with a role) */
  builder: boolean; spec: BuilderSpec | null; visibility: string; shared_role_id: number | null; can_edit: boolean;
}
interface ListResp {
  reports: ScriptReport[]; views: ViewDef[]; can_write: boolean;
  limits: { max_rows: number; preview_rows: number; timeout_seconds: number };
}
interface RunResp { columns: string[]; rows: unknown[][]; row_count: number; shown: number; truncated: boolean; max_rows: number }

const STARTER = 'SELECT team, status_category, count(*) AS tickets\nFROM rpt_hd_tickets\nGROUP BY team, status_category\nORDER BY tickets DESC';
const KEY = ['hd-script-reports'];

/** Quick client check; the server repeats it fully. */
function sqlProblem(sql: string): string | null {
  const s = sql.trim();
  if (!s) return 'Write a SELECT query first.';
  if (!/^(select|with)\b/i.test(s)) return 'A script report must start with SELECT or WITH.';
  if (s.length > 20000) return 'The query is longer than 20,000 characters.';
  return null;
}

const cell = (v: unknown, tz?: string) => (v === null || v === undefined ? '' : typeof v === 'string' ? fmtCell(v, tz) : typeof v === 'object' ? JSON.stringify(v) : String(v));

export default function ScriptReportsPanel({ onSchedule }: { onSchedule: (r: { id: number; name: string }) => void }) {
  const qc = useQueryClient();
  const { toast } = useToast();
  const [sel, setSel] = useQueryParam<string>('script', '');
  const { data, isLoading, error } = useQuery({
    queryKey: KEY,
    queryFn: async () => (await apiClient.get<ListResp>('/helpdesk/script-reports')).data,
  });
  const reports = data?.reports ?? [];
  const canWrite = !!data?.can_write;
  const current = useMemo(() => reports.find((r) => String(r.id) === sel) ?? null, [reports, sel]);
  const isNew = sel === 'new' && canWrite;
  const building = sel === 'build' || !!current?.builder;

  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [sql, setSql] = useState('');
  const [result, setResult] = useState<RunResp | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<'' | 'run' | 'save' | 'csv' | 'xlsx' | 'delete'>('');

  // Fresh editor whenever a different report (or a new query) is opened.
  useEffect(() => {
    setResult(null);
    setErr(null);
    if (current) {
      setName(current.name);
      setDescription(current.description ?? '');
      setSql(current.sql);
    } else if (isNew) {
      setName('');
      setDescription('');
      setSql(STARTER);
    }
  }, [current?.id, isNew]); // eslint-disable-line react-hooks/exhaustive-deps

  const dirty = !!current && (sql !== current.sql || name !== current.name || description !== (current.description ?? ''));
  const editing = isNew || (!!current && !current.builder);

  const run = async () => {
    const saved = !!current && !dirty; // an unchanged saved report runs as saved (and records its last run)
    const bad = saved ? null : sqlProblem(sql);
    if (bad) return setErr(bad);
    setBusy('run');
    setErr(null);
    try {
      const res = saved
        ? await apiClient.post<RunResp>(`/helpdesk/script-reports/${current!.id}/run`)
        : await apiClient.post<RunResp>('/helpdesk/script-reports/run', { sql });
      setResult(res.data);
      if (saved) qc.invalidateQueries({ queryKey: KEY });
    } catch (e) {
      setResult(null);
      setErr(apiErrorMessage(e, 'The query could not run. Try again.'));
    } finally {
      setBusy('');
    }
  };

  const save = async () => {
    const bad = sqlProblem(sql) || (!name.trim() ? 'Give the report a name.' : null);
    if (bad) return setErr(bad);
    setBusy('save');
    setErr(null);
    try {
      const body = { name: name.trim(), description: description.trim() || null, sql };
      const res = current
        ? await apiClient.put<ScriptReport>(`/helpdesk/script-reports/${current.id}`, body)
        : await apiClient.post<ScriptReport>('/helpdesk/script-reports', body);
      await qc.invalidateQueries({ queryKey: KEY });
      toast({ title: 'Script report saved', message: `"${res.data.name}" is ready to run, export or schedule.`, type: 'success' });
      if (!current) setSel(String(res.data.id), { replace: true });
    } catch (e) {
      setErr(apiErrorMessage(e, 'The report could not be saved. Try again.'));
    } finally {
      setBusy('');
    }
  };

  const remove = async () => {
    if (!current) return;
    setBusy('delete');
    try {
      await apiClient.delete(`/helpdesk/script-reports/${current.id}`);
      await qc.invalidateQueries({ queryKey: KEY });
      toast({ title: 'Script report deleted', message: `"${current.name}" was removed.`, type: 'success' });
      setSel(null);
    } catch (e) {
      setErr(apiErrorMessage(e, 'The report could not be deleted. Try again.'));
    } finally {
      setBusy('');
    }
  };

  const exportAs = async (format: 'csv' | 'xlsx') => {
    const adhoc = canWrite && (isNew || dirty);
    const bad = adhoc ? sqlProblem(sql) : null;
    if (bad) return setErr(bad);
    setBusy(format);
    setErr(null);
    try {
      const res = adhoc
        ? await apiClient.post('/helpdesk/script-reports/export', { sql, format }, { responseType: 'blob' })
        : await apiClient.get(`/helpdesk/script-reports/${current!.id}/export?format=${format}`, { responseType: 'blob' });
      const stem = (current && !adhoc ? current.name : 'script-report').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '') || 'script-report';
      saveBlob(res.data as Blob, `${stem}.${format}`);
    } catch (e) {
      setErr(await blobErrorMessage(e, 'The export could not be built. Try again.'));
    } finally {
      setBusy('');
    }
  };

  const limits = data?.limits;
  return (
    <PanelShell
      icon={Code2}
      title="Help Desk custom reports"
      description="Build a report without code, or write read-only SQL over the Help Desk reporting views: run it, save it, export it and email it on a schedule."
      actions={
        <>
          <button onClick={() => setSel('build')} className={btnPrimary} style={{ background: ACCENT }}>
            <Plus size={15} /> New report
          </button>
          {canWrite && (
            <button onClick={() => setSel('new')} className={btnGhost}>
              <Code2 size={15} /> New SQL query
            </button>
          )}
        </>
      }
    >
      <div className="mt-4">
        <HowThisWorks id="reports-script">
          A script report is a <b>SELECT</b> query over the reporting views listed below (tickets, SLA, agents, changes,
          problems, contracts). Only those views can be read; they hold report-safe columns, never message bodies,
          passwords or tokens. Every query is checked before it runs: one statement, starting with SELECT or WITH, no
          comments, no write commands and no system functions. It then runs read-only, stops after{' '}
          {limits?.timeout_seconds ?? 15} seconds and returns at most {(limits?.max_rows ?? 10000).toLocaleString()} rows.
          {canWrite ? (
            <> Start with <b>New query</b>, press <b>Run</b> to see the rows, then <b>Save</b> it so report viewers can run
            it too. <b>Schedule</b> emails a saved report as Excel or CSV in the workspace time zone.</>
          ) : (
            <> Pick a saved report and press <b>Run</b>, export it, or <b>Schedule</b> it by email. Only a Help Desk
            administrator can write or change a query.</>
          )}{' '}
          Every save, run and export is recorded in the audit log.
        </HowThisWorks>
      </div>

      {error && (
        <div className="mt-4 flex items-start gap-1.5 text-[13px] text-[var(--color-danger)]">
          <AlertCircle size={14} className="mt-0.5 flex-none" /> {apiErrorMessage(error, 'Script reports could not be loaded. Refresh the page to try again.')}
        </div>
      )}

      {isLoading ? (
        <div className="mt-6 flex items-center gap-2 text-sm text-[var(--color-muted)]"><Loader2 size={16} className="animate-spin" /> Loading script reports…</div>
      ) : data && (
        <div className="mt-5 grid gap-5 lg:grid-cols-[260px_minmax(0,1fr)]">
          <aside className="space-y-4">
            <div>
              <div className={fieldLabel}>Saved reports</div>
              {reports.length === 0 ? (
                <p className="text-[13px] text-[var(--color-muted)]">
                  No saved reports yet. Press New report to build the first one.
                </p>
              ) : (
                <ul className="space-y-1">
                  {reports.map((r) => (
                    <li key={r.id}>
                      <button
                        onClick={() => setSel(String(r.id))}
                        className="w-full rounded-lg border px-3 py-2 text-left text-sm"
                        style={String(r.id) === sel ? { borderColor: ACCENT, background: 'var(--color-base-soft)' } : { borderColor: 'var(--color-border)' }}
                      >
                        <span className="block truncate font-medium text-[var(--color-text)]">{r.name}</span>
                        <span className="block text-[11.5px] text-[var(--color-muted)]">
                          {r.builder && (r.visibility === 'role' ? 'Shared · ' : 'Private · ')}
                          {r.last_run_at ? `Last run ${fmtWhen(r.last_run_at)} · ${r.last_row_count ?? 0} rows` : 'Not run yet'}
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <ViewList views={data.views} />
          </aside>

          <div className="min-w-0 space-y-4">
            {building ? (
              <HdBuilder
                report={current?.builder ? current : null}
                onSaved={async (id) => {
                  await qc.invalidateQueries({ queryKey: KEY });
                  toast({ title: 'Report saved', message: 'It is ready to run, download or schedule.', type: 'success' });
                  setSel(String(id), { replace: true });
                }}
                onDeleted={async () => { await qc.invalidateQueries({ queryKey: KEY }); setSel(null); }}
                onSchedule={onSchedule}
              />
            ) : !editing ? (
              <EmptyBlock icon={Table2} title={sel && sel !== 'new' ? 'That script report no longer exists' : 'Open a script report'}>
                Pick a saved report on the left, or press New report to build one.
              </EmptyBlock>
            ) : (
              <>
                {canWrite ? (
                  <div className="grid gap-3 sm:grid-cols-2">
                    <label className="block">
                      <span className={fieldLabel}>Name</span>
                      <input value={name} maxLength={200} onChange={(e) => setName(e.target.value)} placeholder="e.g. Open tickets per team" className={inputCls} />
                    </label>
                    <label className="block">
                      <span className={fieldLabel}>Description (optional)</span>
                      <input value={description} maxLength={500} onChange={(e) => setDescription(e.target.value)} placeholder="What this report answers" className={inputCls} />
                    </label>
                  </div>
                ) : (
                  <div>
                    <h3 className="text-[15px] font-semibold text-[var(--color-text)]">{current?.name}</h3>
                    {current?.description && <p className="text-[13px] text-[var(--color-muted)]">{current.description}</p>}
                  </div>
                )}
                <label className="block">
                  <span className={fieldLabel}>SQL (read-only)</span>
                  <textarea
                    value={sql}
                    onChange={(e) => setSql(e.target.value)}
                    readOnly={!canWrite}
                    spellCheck={false}
                    rows={10}
                    maxLength={20000}
                    aria-label="SQL query"
                    className={`${inputCls} resize-y font-mono text-[12.5px] leading-relaxed`}
                  />
                </label>
                <div className="flex flex-wrap items-center gap-2">
                  <button onClick={run} disabled={!!busy} className={btnPrimary} style={{ background: ACCENT }}>
                    {busy === 'run' ? <Loader2 size={15} className="animate-spin" /> : <Play size={15} />} Run
                  </button>
                  {canWrite && (
                    <button onClick={save} disabled={!!busy || (!!current && !dirty)} className={btnGhost}>
                      {busy === 'save' ? <Loader2 size={15} className="animate-spin" /> : <Save size={15} />} {current ? 'Save changes' : 'Save'}
                    </button>
                  )}
                  <button onClick={() => exportAs('csv')} disabled={!!busy} className={btnGhost}>
                    {busy === 'csv' ? <Loader2 size={15} className="animate-spin" /> : <Download size={15} />} CSV
                  </button>
                  <button onClick={() => exportAs('xlsx')} disabled={!!busy} className={btnGhost}>
                    {busy === 'xlsx' ? <Loader2 size={15} className="animate-spin" /> : <FileSpreadsheet size={15} />} Excel
                  </button>
                  {current && (
                    <button
                      onClick={() => onSchedule({ id: current.id, name: current.name })}
                      disabled={!!busy || dirty}
                      title={dirty ? 'Save your changes first: a schedule sends the saved query.' : undefined}
                      className={btnGhost}
                    >
                      <CalendarClock size={15} /> Schedule
                    </button>
                  )}
                  {canWrite && current && (
                    <ConfirmButton label="Delete" confirmLabel="Delete report" busy={busy === 'delete'} onConfirm={remove} icon={<Trash2 size={13} />} />
                  )}
                </div>
                {dirty && <p className="text-[12px] text-[var(--color-muted)]">You have unsaved changes. Run and export use the query as typed; Schedule uses the saved one.</p>}
                {err && (
                  <div role="alert" className="flex items-start gap-1.5 rounded-lg border px-3 py-2 text-[13px]" style={{ borderColor: 'var(--color-danger)', color: 'var(--color-danger)' }}>
                    <AlertCircle size={14} className="mt-0.5 flex-none" /> {err}
                  </div>
                )}
                {result && <ResultTable r={result} />}
              </>
            )}
          </div>
        </div>
      )}
    </PanelShell>
  );
}

function ViewList({ views }: { views: ViewDef[] }) {
  const [open, setOpen] = useState<string | null>(views[0]?.name ?? null);
  return (
    <div>
      <div className={fieldLabel}>Views you can read</div>
      {views.length === 0 ? (
        <p className="text-[13px] text-[var(--color-muted)]">The report views are not set up on this workspace yet. They are created when the service starts.</p>
      ) : (
        <ul className="space-y-1">
          {views.map((v) => (
            <li key={v.name} className="rounded-lg border border-[var(--color-border)]">
              <button onClick={() => setOpen(open === v.name ? null : v.name)} aria-expanded={open === v.name} className="flex w-full items-center gap-1.5 px-2.5 py-1.5 text-left">
                {open === v.name ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                <code className="text-[12px] font-semibold text-[var(--color-text)]">{v.name}</code>
                <span className="ml-auto text-[11px] text-[var(--color-muted)]">{v.label}</span>
              </button>
              {open === v.name && (
                <ul className="max-h-64 overflow-y-auto border-t border-[var(--color-border)] px-2.5 py-1.5">
                  {v.columns.map((c) => (
                    <li key={c.name} className="py-0.5 text-[11.5px] leading-snug">
                      <code className="text-[var(--color-text)]">{c.name}</code>{' '}
                      <span className="text-[var(--color-muted)]">{c.description}</span>
                    </li>
                  ))}
                </ul>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function ResultTable({ r }: { r: RunResp }) {
  const tz = useWorkspaceTimeZone();
  if (r.columns.length === 0 || r.rows.length === 0) {
    return <EmptyBlock icon={Table2} title="The query returned no rows">Loosen the WHERE clause, or check the values you filter on.</EmptyBlock>;
  }
  return (
    <div>
      <p className="mb-1.5 text-[12px] text-[var(--color-muted)]">
        {r.row_count.toLocaleString()} row{r.row_count === 1 ? '' : 's'}
        {r.shown < r.row_count && ` · showing the first ${r.shown.toLocaleString()}; export for all of them`}
        {r.truncated && ` · stopped at the ${r.max_rows.toLocaleString()}-row limit`}
      </p>
      <div className="max-h-[480px] overflow-auto rounded-lg border border-[var(--color-border)]">
        <table className="min-w-full text-left text-[12.5px]">
          <thead className="sticky top-0 bg-[var(--color-subtle)]">
            <tr>{r.columns.map((c, i) => <th key={`${c}-${i}`} className="whitespace-nowrap px-3 py-2 font-semibold text-[var(--color-text)]">{c}</th>)}</tr>
          </thead>
          <tbody>
            {r.rows.map((row, i) => (
              <tr key={i} className="border-t border-[var(--color-border)]">
                {row.map((v, j) => <td key={j} className="max-w-[320px] truncate whitespace-nowrap px-3 py-1.5 text-[var(--color-text)]" title={cell(v, tz)}>{cell(v, tz)}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
