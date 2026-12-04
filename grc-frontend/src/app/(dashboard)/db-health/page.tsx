'use client';

/**
 * Database Health — read-only health checks on every saved database login (backend: /db-health).
 * URL-held: ?status=crit|warn|ok|error|never|unsupported, ?engine=postgres_sql, ?conn=<id> opens the
 * drawer (&settings=1 opens its Schedule and thresholds), ?days=7|30 sets the drawer's trend window,
 * ?tab=fleet|list|alerts|rules|views picks the tab (default Performance, ?server=<id> its server). Exports via ExportScope (XLSX / PDF / per card).
 */
import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { usePathname, useRouter, useSearchParams } from 'next/navigation';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Database, FileSpreadsheet, Play, X } from 'lucide-react';
import { dbHealthApi, ENGINE_LABEL, type HealthConnection, type HealthSettings } from '@/lib/dbHealthApi';
import { ExportMenu, ExportScope, exportPdf } from '@/components/dashboard/WidgetExport';
import { CARD_SHADOW, Empty, Loading, Pill, fmtWhen, nfmt, utc } from '../dashboard/_components/kit';
import { ChecksTable, STATUS, fleetStatus, fmtValue, type FleetStatus } from './_shared';
import { ActionsPanel, DeadlockView, EndpointForm, Investigate, PlanViewer } from './_views';
import { MetricModal, PlanSnapshots, QueryAnalytics } from './_analytics';
import { BulkImport, CalculatedEditor, SloPanel, TemplatesBar } from './_ops';
import type { Calculated, PerfAlertMetric, PerfAlertRule } from '@/lib/dbHealthApi';
import { usePermissions } from '@/hooks/usePermissions';
import { workflowsApi } from '@/lib/workflowsApi';
import type { Deadlock } from '@/lib/dbHealthApi';
import { FleetOverview } from './_fleet';
import { PerformanceTab } from './_perftab';
import { PerfSection } from './_perf';
import { AlertHistory, AlertRules } from './_alerts';
import { CustomViews } from './_custom';

const TABS = [['perf', 'Performance'], ['fleet', 'Fleet overview'], ['list', 'Databases and devices'],
  ['alerts', 'Alert history'], ['rules', 'Alert rules'], ['views', 'Custom views']] as const;
type Tab = typeof TABS[number][0];

const box = `rounded-[14px] border border-[#E2E5EC] bg-white p-[16px] ${CARD_SHADOW}`;
const btnSm = 'inline-flex h-8 items-center rounded-[9px] border border-[#D7DCE3] bg-white px-3 text-[12px] font-medium text-[#334155] hover:bg-[#F8FAFC]';
const linkChip = 'inline-flex h-7 items-center rounded-full border border-[#E2E5EC] bg-white px-2.5 font-medium text-[#28578F] hover:border-[#BFD3EA] hover:bg-[#F5F9FD]';
const chipBtn = 'inline-flex h-7 items-center rounded-full border border-[#D7DCE3] bg-white px-2.5 text-[11.5px] font-medium text-[#28578F] hover:bg-[#F5F9FD]';
const btn = 'inline-flex h-8 items-center rounded-[9px] border border-[#D7DCE3] bg-white px-3 text-[12px] font-medium text-[#334155] hover:bg-[#F8FAFC]';
const FILTERS: FleetStatus[] = ['offline', 'crit', 'warn', 'error', 'ok', 'never', 'unsupported'];
const errText = (e: unknown) => (e as { response?: { data?: { detail?: string } }; message?: string })?.response?.data?.detail
  || (e as { message?: string })?.message || 'Request failed';

export default function DbHealthPage() {
  const sp = useSearchParams();
  const router = useRouter();
  const path = usePathname();
  const status = (sp?.get('status') || '') as FleetStatus | '';
  const engine = sp?.get('engine') || '';
  const connId = Number(sp?.get('conn')) || null;
  const rawTab = sp?.get('tab') || '';
  // the network map moved to IT Asset Inventory; old ?tab=map / ?view=map links go there
  const movedMap = rawTab === 'map' || sp?.get('view') === 'map';
  useEffect(() => { if (movedMap) router.replace('/assets?tab=network'); }, [movedMap, router]);
  const tab: Tab = TABS.some(([k]) => k === rawTab) ? rawTab as Tab : 'perf';
  const [adding, setAdding] = useState(false);
  const [importing, setImporting] = useState(false);
  const setParams = (kv: Record<string, string>) => {
    const n = new URLSearchParams(sp?.toString() || '');
    Object.entries(kv).forEach(([k, v]) => { if (v) n.set(k, v); else n.delete(k); });
    router.replace(`${path}?${n}`);
  };
  const setParam = (k: string, v: string) => setParams({ [k]: v });
  const open = (id: number) => setParam('conn', String(id));
  const rootRef = useRef<HTMLDivElement>(null);

  const q = useQuery({ queryKey: ['db-health', 'connections'], queryFn: () => dbHealthApi.connections().then((r) => r.data.items) });
  const all = q.data ?? [];
  const engines = Array.from(new Set(all.map((c) => c.engine)));
  const byEngine = all.filter((c) => !engine || c.engine === engine);
  const counts = Object.fromEntries(FILTERS.map((f) => [f, byEngine.filter((c) => fleetStatus(c) === f).length])) as Record<FleetStatus, number>;
  const rows = byEngine.filter((c) => !status || fleetStatus(c) === status);

  const exportRows = () => rows.map((c) => ({
    Database: c.name, Engine: ENGINE_LABEL[c.engine] ?? c.engine, Host: c.host, Status: STATUS[fleetStatus(c)].label,
    Critical: c.last_run?.summary.crit ?? 0, Warning: c.last_run?.summary.warn ?? 0,
    'Last check (UTC)': c.last_run?.started_at ?? '', Schedule: c.settings.schedule, Enabled: c.settings.enabled ? 'yes' : 'no',
    Error: c.last_run?.error ?? '' }));

  return (
    <ExportScope title="Database and device health" meta={{ Status: status ? STATUS[status].label : 'all', Engine: engine ? ENGINE_LABEL[engine] ?? engine : 'all' }}>
      <div ref={rootRef} className="flex flex-col gap-4 p-5">
        <header className="flex flex-wrap items-end gap-x-4 gap-y-3" aria-label="Summary">
          <div className="min-w-0 flex-1">
            <h1 className="m-0 !text-[20px] font-semibold tracking-[-0.01em] text-[#0F172A]">Database and device health</h1>
            <p className="m-0 mt-1 text-[12.5px] text-[#64748B]">
              Read-only monitoring of {nfmt(all.filter((c) => c.active).length)} database{all.filter((c) => c.active).length === 1 ? '' : 's'}, devices and websites. Nothing is ever changed on a target.{' '}
              <Link className="font-medium text-[#28578F] hover:underline" href="/asset-discovery?tab=connections">Add a login</Link>
            </p>
          </div>
          <span data-export-hide className="flex flex-wrap items-center gap-2">
            <button type="button" onClick={() => setAdding((v) => !v)} className={btn}>{adding ? 'Cancel' : 'Add website / port'}</button>
            <button type="button" onClick={() => setImporting((v) => !v)} className={btn}>{importing ? 'Close import' : 'Bulk import'}</button>
            <button type="button" onClick={() => rootRef.current && exportPdf(rootRef.current, 'Database and device health', { Status: status ? STATUS[status].label : 'all', Engine: engine ? ENGINE_LABEL[engine] ?? engine : 'all' })}
              className={btn}>Export PDF</button>
            <ReportButton params={{ status: (status === 'offline' ? 'error' : status) || undefined, engine: engine || undefined }} />
          </span>
          {adding && <div className={`${box} w-full`} data-export-hide><EndpointForm onDone={(cid) => { setAdding(false); if (cid) open(cid); }} /></div>}
          {importing && <div className={`${box} w-full`} data-export-hide><BulkImport onDone={() => setImporting(false)} /></div>}
        </header>

        <nav className="-mb-1 flex flex-wrap gap-1 border-b border-[#E2E5EC]" role="tablist" aria-label="View" data-export-hide>
          {TABS.map(([k, label]) => (
            <button key={k} type="button" role="tab" aria-selected={tab === k} onClick={() => setParams({ tab: k === 'perf' ? '' : k, view: '' })}
              className={`-mb-px border-b-2 px-3 pb-2.5 pt-1 text-[13px] ${tab === k ? 'border-[#28578F] font-semibold text-[#0F172A]' : 'border-transparent text-[#64748B] hover:border-[#CBD5E1] hover:text-[#0F172A]'}`}>
              {label}</button>))}
        </nav>
        {tab === 'perf' ? <PerformanceTab selected={Number(sp?.get('server')) || null} onSelect={(id) => setParam('server', String(id))} onOpen={open} />
        : tab === 'fleet' ? <FleetOverview onOpen={open} />
        : tab === 'alerts' ? <AlertHistory conns={all} onOpen={open} />
        : tab === 'rules' ? <AlertRules onEdit={(id) => setParams({ conn: String(id), settings: '1' })} />
        : tab === 'views' ? <CustomViews conns={all} />
        : (<>

        <section className={`${box} flex flex-wrap items-center gap-2`} aria-label="Filters" data-export-hide>
          <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter by status">
            <button type="button" onClick={() => setParam('status', '')} aria-pressed={!status}
              className={`rounded-full border px-3 py-1 text-[12px] ${!status ? 'border-[#28578F] bg-[#EAF1F9] font-semibold' : 'border-[#D7DCE3]'}`}>All ({nfmt(byEngine.length)})</button>
            {FILTERS.filter((f) => counts[f] > 0 || f === status).map((f) => (
              <button key={f} type="button" onClick={() => setParam('status', f)} aria-pressed={status === f}
                className={`rounded-full border px-3 py-1 text-[12px] ${status === f ? 'border-[#28578F] bg-[#EAF1F9] font-semibold' : 'border-[#D7DCE3]'}`}>
                {STATUS[f].label} ({nfmt(counts[f])})
              </button>))}
          </div>
          {engines.length > 1 && (
            <select aria-label="Engine" value={engine} onChange={(e) => setParam('engine', e.target.value)}
              className="ml-auto h-8 rounded-[8px] border border-[#D7DCE3] px-2 text-[12px]">
              <option value="">All engines</option>
              {engines.map((e) => <option key={e} value={e}>{ENGINE_LABEL[e] ?? e}</option>)}
            </select>)}
        </section>

        <section className={box} aria-label="Databases">
          <div className="mb-2 flex items-center"><h2 className="m-0 !text-[13.5px] font-semibold">Databases and devices</h2>
            <span className="ml-auto"><ExportMenu title="Databases and devices" getRows={exportRows} /></span></div>
          {q.isLoading ? <Loading /> : q.isError ? <p role="alert" className="m-0 text-[12px] text-[#991B1B]">{errText(q.error)}</p>
            : !all.length ? (
              <Empty title="Nothing monitored yet" body="Save a database login (read-only monitoring account) or an SNMP device in Asset Discovery, or add a website / port check above; health is then checked on a schedule."
                href="/asset-discovery?tab=connections" cta="Add a login" />
            ) : !rows.length ? <Empty compact title="Nothing matches these filters" body="Clear a filter to see more databases." /> : (
              <div className="overflow-auto"><table className="w-full text-[12.5px]">
                <thead><tr className="text-left text-[#64748B]">
                  <th className="py-1.5">Name</th><th>Engine</th><th>Host</th><th>Status</th>
                  <th className="text-right">Problems</th><th className="pl-3">Last check</th><th>Schedule</th><th data-export-hide />
                </tr></thead>
                <tbody>{rows.map((c) => <FleetRow key={c.id} c={c} onOpen={() => setParam('conn', String(c.id))} />)}</tbody>
              </table></div>
            )}
        </section>
        </>)}
        <details className="text-[12px] text-[#64748B]" data-export-hide>
          <summary className="cursor-pointer text-[#28578F]">Use this data in Grafana or an AI assistant (MCP)</summary>
          <ul className="m-0 mt-1 pl-4">
            <li><b>Grafana:</b> add a &ldquo;JSON API / SimpleJSON&rdquo; data source with URL <code>{'<CAIVA>'}/grc/db-health/grafana</code>, header
              {' '}<code>Authorization: Bearer &lt;token of a read-only CAIVA user&gt;</code> and <code>X-Tenant-Slug</code>. Metrics are named <code>conn:&lt;id&gt;:&lt;check&gt;</code>; status changes come as annotations.</li>
            <li><b>AI assistants (Claude, Copilot …):</b> add an MCP server (HTTP) at <code>{'<CAIVA>'}/grc/db-health/mcp</code> with the same headers. Read-only tools:
              {' '}list_health, get_connection_health, get_run, get_trend, investigate, top_queries.</li>
          </ul>
        </details>
        {connId && <DbDrawer key={connId} id={connId} conn={all.find((c) => c.id === connId)} all={all} listLoaded={q.isSuccess} days={sp?.get('days') === '30' ? 30 : 7}
          openSettings={sp?.get('settings') === '1'}
          onDays={(d) => setParam('days', d === 7 ? '' : String(d))} onClose={() => setParams({ conn: '', settings: '' })} />}
      </div>
    </ExportScope>
  );
}

/** Styled Excel health report from the backend: dashboard with charts, filterable linked tables. */
function ReportButton({ params, label = 'Download report' }: { params: { connection_id?: number; status?: string; engine?: string }; label?: string }) {
  const dl = useMutation({
    mutationFn: () => dbHealthApi.report(params).then((r) => r.data),
    onSuccess: (blob) => {
      const d = new Date(), p2 = (n: number) => String(n).padStart(2, '0');
      const url = URL.createObjectURL(blob), a = document.createElement('a');
      a.href = url; a.download = `caiva-health-report-${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())}.xlsx`;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
  });
  return (
    <span className="inline-flex items-center gap-2" data-export-hide>
      <button type="button" disabled={dl.isPending} onClick={() => dl.mutate()} title="Excel workbook: dashboard with charts, then filterable Logins, Checks, Alerts and Daily trend sheets"
        className="inline-flex h-8 items-center gap-1.5 rounded-[8px] bg-[#28578F] px-3 text-[12px] font-semibold text-white hover:bg-[#1F4573] disabled:opacity-60">
        <FileSpreadsheet size={13} aria-hidden /> {dl.isPending ? 'Preparing…' : label}</button>
      {dl.isError && <span role="alert" className="text-[11.5px] text-[#991B1B]">Report failed</span>}
    </span>
  );
}

function RunNow({ id, small }: { id: number; small?: boolean }) {
  const qc = useQueryClient();
  const run = useMutation({
    mutationFn: () => dbHealthApi.runNow(id).then((r) => r.data),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['db-health'] }),
  });
  return (
    <span className="inline-flex items-center gap-2" data-export-hide>
      <button type="button" disabled={run.isPending} onClick={(e) => { e.stopPropagation(); run.mutate(); }}
        className={`inline-flex items-center gap-1 rounded-[8px] border border-[#D7DCE3] bg-white font-medium text-[#334155] hover:bg-[#F8FAFC] disabled:opacity-60 ${small ? 'h-7 px-2 text-[11.5px]' : 'h-8 px-3 text-[12px]'}`}>
        <Play size={12} aria-hidden /> {run.isPending ? 'Checking…' : 'Run now'}
      </button>
      {run.isError && <span role="alert" className="text-[11.5px] text-[#991B1B]">{errText(run.error)}</span>}
    </span>
  );
}

function FleetRow({ c, onOpen }: { c: HealthConnection; onOpen: () => void }) {
  const st = fleetStatus(c);
  const r = c.last_run;
  return (
    <tr className="cursor-pointer border-t border-[#EEF1F5] hover:bg-[#F8FAFC]" onClick={onOpen}>
      <td className="py-1.5 font-medium text-[#28578F]">{c.name}{!c.active && <span className="ml-1 text-[11px] text-[#94A3B8]">(inactive)</span>}</td>
      <td>{ENGINE_LABEL[c.engine] ?? c.engine}</td>
      <td className="text-[#475569]">{c.host}</td>
      <td><Pill tone={STATUS[st]} /></td>
      <td className="text-right tabular-nums">{r ? <>{r.summary.crit ? <b className="text-[#991B1B]">{r.summary.crit} crit</b> : null}{r.summary.crit && r.summary.warn ? ' · ' : ''}{r.summary.warn ? <span className="text-[#92400E]">{r.summary.warn} warn</span> : null}{!r.summary.crit && !r.summary.warn ? (r.error ? <span className="text-[#991B1B]">could not connect</span> : '—') : null}</> : '—'}</td>
      <td className="pl-3 text-[#475569]">{r ? fmtWhen(utc(r.started_at)) : '—'}</td>
      <td className="whitespace-nowrap text-[#475569]">{c.supported ? (c.settings.enabled ? <code className="text-[11.5px]">{c.settings.schedule}</code> : 'paused') : '—'}</td>
      <td className="text-right">{c.supported && c.active && <RunNow id={c.id} small />}</td>
    </tr>
  );
}

function DbDrawer({ id, conn, all, days, onDays, onClose, listLoaded, openSettings }: {
  id: number; conn?: HealthConnection; all: HealthConnection[]; days: number; onDays: (d: number) => void; onClose: () => void; listLoaded: boolean; openSettings?: boolean;
}) {
  const [section, setSection] = useState<'checks' | 'perf'>('checks');
  const runs = useQuery({ queryKey: ['db-health', 'runs', id], queryFn: () => dbHealthApi.runs(id, 20).then((r) => r.data.items), enabled: !!conn?.supported });
  const trend = useQuery({ queryKey: ['db-health', 'trend', id, days], queryFn: () => dbHealthApi.trend(id, days).then((r) => r.data), enabled: !!conn?.supported });
  const latest = runs.data?.[0];
  const label = conn ? conn.name : 'Database';
  const qc = useQueryClient();
  const [inv, setInv] = useState<string | null>(null);
  const [plan, setPlan] = useState<{ id?: string } | null>(null);
  const [preset, setPreset] = useState<{ action: string; target: string } | null>(null);
  const [metric, setMetric] = useState<{ key: string; label: string; unit: string } | null>(null);
  const canPlan = !!conn && PLAN_ENGINES.includes(conn.engine);
  const latestTone: FleetStatus = latest ? (latest.error?.startsWith('could not connect') ? 'offline' : latest.status) : 'never';
  const del = useMutation({ mutationFn: () => dbHealthApi.deleteEndpoint(id),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['db-health'] }); onClose(); } });
  return (
    <div className="fixed inset-0 z-40 flex justify-end bg-[#0F172A]/25 backdrop-blur-[1px]" onClick={onClose}>
      <aside role="dialog" aria-label={`${label} health`} className="flex h-full w-full max-w-[920px] flex-col bg-[#F6F8FB] shadow-[0_0_48px_rgba(16,24,40,.22)]" onClick={(e) => e.stopPropagation()}>
        <header className="shrink-0 border-b border-[#E6E9EF] bg-white px-6 pt-5">
          <div className="flex items-start gap-3">
            <span aria-hidden className="relative grid h-11 w-11 shrink-0 place-items-center rounded-[12px] bg-[#EAF1F9] text-[#28578F]">
              <Database size={20} />
              {latest && <i className="absolute -right-0.5 -top-0.5 h-3 w-3 rounded-full border-2 border-white" style={{ background: STATUS[latestTone].c }} />}
            </span>
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="m-0 truncate !text-[18px] font-semibold tracking-[-0.01em] text-[#0F172A]">{label}</h2>
                {latest && <Pill tone={STATUS[latestTone]} />}
              </div>
              {conn && <p className="m-0 mt-0.5 truncate text-[12.5px] text-[#64748B]">{ENGINE_LABEL[conn.engine] ?? conn.engine} · {conn.host}
                {latest ? ` · checked ${fmtWhen(utc(latest.started_at))}` : ''}</p>}
            </div>
            <button type="button" onClick={onClose} aria-label="Close" className="grid h-9 w-9 shrink-0 place-items-center rounded-[10px] text-[#64748B] hover:bg-[#F1F5F9]"><X size={18} /></button>
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            {conn?.supported && conn.active && <RunNow id={id} />}
            {conn?.supported && <ReportButton params={{ connection_id: id }} label="Report" />}
            {canPlan && <button type="button" onClick={() => setPlan({})} className={btnSm}>Explain a query</button>}
            {conn && <span className="ml-auto flex flex-wrap items-center gap-1.5 text-[12px]">
              {latest?.asset_id ? <Link href={`/assets/${latest.asset_id}`} className={linkChip}>Open asset</Link> : null}
              <Link href={`/vulnerabilities?q=DBH-${id}-`} className={linkChip}>Findings</Link>
              <Link href="/workflows" className={linkChip}>Automate</Link>
              {conn.engine === 'endpoint_check' && <button type="button" disabled={del.isPending}
                onClick={() => { if (window.confirm('Delete this check and its history?')) del.mutate(); }}
                className="inline-flex h-7 items-center rounded-full px-2.5 font-medium text-[#B42318] hover:bg-[#FDECEC] disabled:opacity-60">Delete</button>}
            </span>}
          </div>
          {conn?.supported ? (
            <nav className="-mb-px mt-3 flex gap-1" role="tablist" aria-label="Drawer section" data-export-hide>
              {([['checks', 'Health checks'], ['perf', 'Performance']] as const).map(([k, l]) => (
                <button key={k} type="button" role="tab" aria-selected={section === k} onClick={() => setSection(k)}
                  className={`border-b-2 px-3 pb-2.5 pt-1 text-[13px] ${section === k ? 'border-[#28578F] font-semibold text-[#0F172A]' : 'border-transparent text-[#64748B] hover:text-[#0F172A]'}`}>{l}</button>))}
            </nav>) : <div className="h-4" />}
        </header>

        <div className="min-h-0 flex-1 overflow-y-auto px-6 py-5">
        {conn?.supported && section === 'perf' ? <PerfSection connId={id} engine={conn.engine} />
        : !conn ? (listLoaded ? <Empty compact title="Not found" body="This login no longer exists or belongs to another workspace." /> : <Loading />) : !conn.supported ? (
          <Empty compact title="Not supported" body={`CAIVA has no health checks for ${ENGINE_LABEL[conn.engine] ?? conn.engine}.`} />
        ) : runs.isLoading ? <Loading /> : !latest ? (
          <Empty compact title="Not checked yet" body="Run now, or wait for the schedule." />
        ) : (
          <>
            <div className="mb-3 flex flex-wrap items-center gap-2 text-[12px] text-[#64748B]">
              <span>Last check {fmtWhen(utc(latest.started_at))} · {latest.trigger === 'manual' ? 'run by hand' : 'scheduled'}</span>
              <span className="ml-auto inline-flex items-center gap-2">Trend
                <span role="group" aria-label="Trend window" className="inline-flex rounded-[9px] border border-[#D7DCE3] bg-white p-0.5">
                  {[7, 30].map((d) => (
                    <button key={d} type="button" aria-pressed={days === d} onClick={() => onDays(d)}
                      className={`h-6 rounded-[7px] px-2.5 text-[11.5px] font-medium ${days === d ? 'bg-[#28578F] text-white' : 'text-[#64748B] hover:text-[#0F172A]'}`}>{d} days</button>))}
                </span>
              </span>
              <ExportMenu title={`${label} health checks`} getRows={() => (latest.results ?? []).map((c) => ({
                Check: c.label, Status: STATUS[c.status].label, Value: fmtValue(c),
                Thresholds: JSON.stringify(c.thresholds), Note: (c.detail?.note as string) ?? '' }))} />
            </div>
            {latest.error && <div role="alert" className="mb-3 flex flex-wrap items-start gap-2 rounded-[12px] border border-[#F7C4C4] bg-[#FEF2F2] px-4 py-3 text-[12.5px] text-[#991B1B]">
              <span className="min-w-0 flex-1"><b>Could not check this server.</b> {latest.error}</span>
              <button type="button" onClick={() => setInv(inv === 'availability' ? null : 'availability')} className={chipBtn}>Investigate</button></div>}
            {latest.error && inv === 'availability' && <Investigate runId={latest.id} checkKey="availability" onClose={() => setInv(null)} onSuggest={setPreset} />}
            {!!latest.results?.length && <ChecksTable checks={latest.results} series={trend.data?.checks}
              onPlan={canPlan ? (qid) => setPlan({ id: qid }) : undefined}
              renderExtra={(c) => (<>
                {c.key === 'deadlocks' && <DeadlockView deadlocks={(c.detail?.deadlocks as Deadlock[]) ?? []} />}
                {typeof c.value === 'number' && <button type="button" onClick={() => setMetric({ key: c.key, label: c.label, unit: c.unit })}
                  className={chipBtn} data-export-hide>View history</button>}
                {['crit', 'warn', 'error'].includes(c.status) && (inv === c.key
                  ? <Investigate runId={latest.id} checkKey={c.key} onClose={() => setInv(null)} onSuggest={setPreset} />
                  : <button type="button" onClick={() => setInv(c.key)} className={chipBtn} data-export-hide>Investigate with AI</button>)}
              </>)} />}
            {plan && <PlanViewer connId={id} queryId={plan.id} onClose={() => setPlan(null)} />}
            {metric && <MetricModal connId={id} checkKey={metric.key} label={metric.label} unit={metric.unit} onClose={() => setMetric(null)} />}
            {canPlan && <QueryAnalytics connId={id} onPlan={(qid) => setPlan({ id: qid })} />}
            {canPlan && <PlanSnapshots connId={id} />}

            <section className="mt-4 rounded-[12px] border border-[#E6E9EF] bg-white px-4 py-3">
              <h3 className="m-0 mb-2 flex items-center !text-[13px] font-semibold text-[#0F172A]">Recent runs<span className="ml-2 text-[11.5px] font-normal text-[#94A3B8]">oldest → newest, hover for details</span></h3>
              <ul className="m-0 flex list-none flex-wrap gap-1 p-0" aria-label="Recent runs">
                {[...(runs.data ?? [])].reverse().map((r) => (
                  <li key={r.id} title={`${fmtWhen(utc(r.started_at))} · ${STATUS[r.status].label}${r.error ? ` · ${r.error}` : ''}`}>
                    <i className="inline-block h-6 w-3 rounded-[4px]" style={{ background: STATUS[r.status].c }} aria-label={STATUS[r.status].label} />
                  </li>))}
              </ul>
            </section>
            <SloPanel connId={id} checks={(latest.results ?? []).map((c) => ({ key: c.key, label: c.label, unit: c.unit }))} />
            <ActionsPanel connId={id} connName={conn.name} preset={preset} onDone={() => setPreset(null)} />
            <TemplatesBar conn={conn} all={all} />
            <SettingsForm id={id} engine={conn.engine} settings={conn.settings} open={openSettings} />
          </>
        )}
        </div>
      </aside>
    </div>
  );
}

const PLAN_ENGINES = ['postgres_sql', 'mssql_sql', 'mysql_sql', 'oracle_sql'];

function SettingsForm({ id, engine, settings, open }: { id: number; engine: string; settings: HealthSettings; open?: boolean }) {
  // Thresholds come from the engine's check catalogue + this login's saved overrides, so the form
  // is complete even when the latest run could not connect.
  const cat = useQuery({ queryKey: ['db-health', 'catalogue', engine], queryFn: () => dbHealthApi.catalogue(engine).then((r) => r.data.items) });
  if (!cat.data) return null;
  const checks = cat.data.map((c) => ({ ...c, defaults: c.thresholds, thresholds: { ...c.thresholds, ...(settings.thresholds[c.key] ?? {}) } }));
  // key: a different login (or new saved values) starts a fresh form, never another login's values.
  return <SettingsFormInner key={`${id}:${JSON.stringify(settings)}`} id={id} engine={engine} settings={settings} checks={checks} open={open} />;
}

function SettingsFormInner({ id, engine, settings, checks, open }: { id: number; engine: string; settings: HealthSettings; open?: boolean; checks: { key: string; label: string; thresholds: Record<string, number>; defaults: Record<string, number> }[] }) {
  const qc = useQueryClient();
  const [enabled, setEnabled] = useState(settings.enabled);
  const [schedule, setSchedule] = useState(settings.schedule);
  const [emails, setEmails] = useState((settings.notify?.emails ?? []).join(', '));
  const [webhook, setWebhook] = useState(settings.notify?.webhook ?? '');
  const [on, setOn] = useState<'crit' | 'warn'>(settings.notify?.on ?? 'crit');
  const [slack, setSlack] = useState(settings.notify?.slack ?? '');
  const [teams, setTeams] = useState(settings.notify?.teams ?? '');
  const [inApp, setInApp] = useState<number[]>(settings.notify?.in_app_user_ids ?? []);
  const [actionsOn, setActionsOn] = useState(!!settings.actions_enabled);
  const [calc, setCalc] = useState<Calculated[]>(settings.calculated ?? []);
  const [perfRules, setPerfRules] = useState<PerfAlertRule[]>(settings.perf_alerts ?? []);
  const { isAdmin } = usePermissions();
  const users = useQuery({ queryKey: ['workflows', 'users'], queryFn: () => workflowsApi.users(), retry: false });
  const [th, setTh] = useState<Record<string, Record<string, string>>>(() =>
    Object.fromEntries(checks.map((c) => [c.key, Object.fromEntries(Object.entries(c.thresholds).map(([k, v]) => [k, String(v)]))])));
  const save = useMutation({
    mutationFn: () => dbHealthApi.saveSettings(id, {
      enabled, schedule,
      notify: { emails: emails.split(',').map((e) => e.trim()).filter(Boolean), webhook: webhook.trim() || null,
        slack: slack.trim() || null, teams: teams.trim() || null, in_app_user_ids: inApp, on },
      calculated: calc.filter((c) => c.expr.trim() && c.label.trim()),
      ...(PLAN_ENGINES.slice(0, 3).includes(engine) ? { perf_alerts: perfRules.filter((r) => Number.isFinite(r.value)) } : {}),
      ...(isAdmin && actionsOn !== !!settings.actions_enabled ? { actions_enabled: actionsOn } : {}),
      // Save only what differs from the default, so later default changes still apply; empty = default.
      thresholds: Object.fromEntries(checks.map((c) => [c.key, Object.fromEntries(Object.entries(th[c.key] ?? {})
        .filter(([k, v]) => String(v).trim() !== '' && Number(v) !== c.defaults[k]).map(([k, v]) => [k, Number(v)]))])
        .filter(([, v]) => Object.keys(v).length)),
    }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['db-health'] }),
  });
  const tunable = checks.filter((c) => Object.keys(c.thresholds).length);
  const ref = useRef<HTMLDetailsElement>(null);
  // Opened from Alert rules > Edit: unfold and bring into view.
  useEffect(() => { if (open && ref.current) { ref.current.open = true; ref.current.scrollIntoView({ block: 'start' }); } }, [open]);
  return (
    <details ref={ref} className="group mt-3 rounded-[12px] border border-[#E6E9EF] bg-white px-4 py-3 open:pb-4" data-export-hide>
      <summary className="flex cursor-pointer list-none items-center gap-2 text-[13px] font-semibold text-[#0F172A] [&::-webkit-details-marker]:hidden"><span aria-hidden className="text-[#94A3B8] transition-transform group-open:rotate-90">›</span>Schedule and thresholds</summary>
      <form className="mt-3 flex flex-col gap-3 text-[12.5px]" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
        <label className="flex items-center gap-2"><input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} /> Run on schedule</label>
        <label className="flex flex-wrap items-center gap-2">Schedule (cron, UTC)
          <input aria-label="Schedule (cron, UTC)" value={schedule} onChange={(e) => setSchedule(e.target.value)} className="h-8 w-[160px] rounded-[8px] border border-[#D7DCE3] px-2 font-mono text-[12px]" />
          <span className="text-[11.5px] text-[#64748B]">e.g. <code>0 * * * *</code> hourly, <code>*/15 * * * *</code> every 15 minutes</span>
        </label>
        <fieldset className="flex flex-col gap-2 rounded-[8px] border border-[#EEF1F5] p-2">
          <legend className="px-1 font-semibold">Alerts</legend>
          <label className="flex flex-wrap items-center gap-2">Email
            <input value={emails} onChange={(e) => setEmails(e.target.value)} placeholder="dba@corp.com, oncall@corp.com" aria-label="Alert emails"
              className="h-8 min-w-[260px] flex-1 rounded-[8px] border border-[#D7DCE3] px-2" /></label>
          <label className="flex flex-wrap items-center gap-2">Slack
            <input value={slack} onChange={(e) => setSlack(e.target.value)} placeholder="https://hooks.slack.com/services/…" aria-label="Slack incoming webhook URL"
              className="h-8 min-w-[260px] flex-1 rounded-[8px] border border-[#D7DCE3] px-2" /></label>
          <label className="flex flex-wrap items-center gap-2">Microsoft Teams
            <input value={teams} onChange={(e) => setTeams(e.target.value)} placeholder="https://<org>.webhook.office.com/… or a Teams workflow URL" aria-label="Teams webhook URL"
              className="h-8 min-w-[260px] flex-1 rounded-[8px] border border-[#D7DCE3] px-2" /></label>
          <label className="flex flex-wrap items-center gap-2">Other webhook (JSON)
            <input value={webhook} onChange={(e) => setWebhook(e.target.value)} placeholder="https://hooks.example.com/…" aria-label="Alert webhook URL"
              className="h-8 min-w-[260px] flex-1 rounded-[8px] border border-[#D7DCE3] px-2" /></label>
          <div className="flex flex-wrap items-start gap-2">In CAIVA (bell)
            <div className="flex max-h-[120px] min-w-[260px] flex-1 flex-col overflow-auto rounded-[8px] border border-[#D7DCE3] p-1.5" role="group" aria-label="In-app alert recipients">
              {users.isError ? <span className="text-[11.5px] text-[#64748B]">User list not available for your role.</span>
                : (users.data ?? []).map((u) => (
                  <label key={u.id} className="flex items-center gap-2 text-[12px]">
                    <input type="checkbox" checked={inApp.includes(u.id)}
                      onChange={(e) => setInApp((p) => e.target.checked ? [...p, u.id] : p.filter((x) => x !== u.id))} />
                    {u.name || u.email} <span className="text-[#94A3B8]">{u.email}</span></label>))}
            </div>
          </div>
          <label className="flex items-center gap-2">Alert when status becomes
            <select value={on} onChange={(e) => setOn(e.target.value as 'crit')} className="h-8 rounded-[8px] border border-[#D7DCE3] px-2">
              <option value="crit">Critical</option><option value="warn">Warning or worse</option></select></label>
          <span className="text-[11.5px] text-[#64748B]">One message when it gets worse and one when it recovers. Email uses the workspace mailbox
            (<Link href="/helpdesk/settings/email" className="text-[#28578F] hover:underline">Help Desk › Settings › Email</Link>). For tickets or approvals, use the
            {' '}<Link href="/workflows" className="text-[#28578F] hover:underline">Workflows</Link> trigger &ldquo;Database / device health changed&rdquo;.</span>
        </fieldset>
        {PLAN_ENGINES.slice(0, 3).includes(engine) && <PerfAlertsEditor value={perfRules} onChange={setPerfRules} />}
        {isAdmin && (
          <label className="flex items-start gap-2 rounded-[8px] bg-[#FDECEC] p-2 text-[#7F1D1D]">
            <input type="checkbox" className="mt-0.5" checked={actionsOn} onChange={(e) => setActionsOn(e.target.checked)} />
            <span>Allow <b>remediation actions</b> on this login (cancel query, kill session, start an Agent job). Off by default; every action is confirmed and logged. Administrators only.</span>
          </label>)}
        <CalculatedEditor value={calc} onChange={setCalc} checkKeys={checks.map((c) => c.key)} />
        <table className="w-full text-[12px]">
          <thead><tr className="text-left text-[#64748B]"><th className="py-1">Check</th><th>Thresholds</th></tr></thead>
          <tbody>{tunable.map((c) => (
            <tr key={c.key} className="border-t border-[#F1F3F7]">
              <td className="py-1 pr-2">{c.label}</td>
              <td className="py-1">{Object.keys(c.thresholds).map((k) => (
                <label key={k} className="mr-3 inline-flex items-center gap-1">{k.replace('_', ' ')}
                  <input type="number" min={0} step="any" value={th[c.key]?.[k] ?? ''} aria-label={`${c.label} ${k}`}
                    onChange={(e) => setTh((p) => ({ ...p, [c.key]: { ...p[c.key], [k]: e.target.value } }))}
                    className="h-7 w-[80px] rounded-[6px] border border-[#D7DCE3] px-1.5 text-right" />
                </label>))}</td>
            </tr>))}</tbody>
        </table>
        <div className="flex items-center gap-2">
          <button type="submit" disabled={save.isPending} className="h-8 rounded-[8px] bg-[#28578F] px-4 text-[12.5px] font-semibold text-white disabled:opacity-60">{save.isPending ? 'Saving…' : 'Save'}</button>
          {save.isSuccess && <span role="status" className="text-[12px] text-[#166534]">Saved. New thresholds apply from the next run.</span>}
          {save.isError && <span role="alert" className="text-[12px] text-[#991B1B]">{errText(save.error)}</span>}
        </div>
      </form>
    </details>
  );
}

const PERF_ALERT_METRICS: { key: PerfAlertMetric; label: string; unit: string; op: '>' | '<'; value: number }[] = [
  { key: 'cpu', label: 'CPU', unit: '%', op: '>', value: 90 }, { key: 'memory', label: 'Memory used', unit: '%', op: '>', value: 95 },
  { key: 'blocked', label: 'Blocked sessions', unit: 'sessions', op: '>', value: 0 }, { key: 'active_sessions', label: 'Active sessions', unit: 'sessions', op: '>', value: 50 },
  { key: 'cache_hit', label: 'Cache hit', unit: '%', op: '<', value: 95 }, { key: 'read_latency', label: 'Read latency', unit: 'ms', op: '>', value: 20 },
  { key: 'tps', label: 'Transactions per second', unit: 'tps', op: '>', value: 1000 },
];

/** "Alert when CPU is above 90 % for 5 minutes": evaluated on every performance sample, sent on the channels above. */
function PerfAlertsEditor({ value, onChange }: { value: PerfAlertRule[]; onChange: (v: PerfAlertRule[]) => void }) {
  const set = (i: number, patch: Partial<PerfAlertRule>) => onChange(value.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  const add = () => {
    const m = PERF_ALERT_METRICS.find((x) => !value.some((r) => r.metric === x.key)) ?? PERF_ALERT_METRICS[0];
    onChange([...value, { metric: m.key, op: m.op, value: m.value, minutes: 5 }]);
  };
  const inp = 'h-8 rounded-[8px] border border-[#D7DCE3] px-2 text-[12px]';
  return (
    <fieldset className="flex flex-col gap-2 rounded-[8px] border border-[#EEF1F5] p-2">
      <legend className="px-1 font-semibold">Performance alerts</legend>
      <span className="text-[11.5px] text-[#64748B]">Alert when a live number stays over a limit, e.g. CPU above 90% for 5 minutes. Checked on every
        performance sample (scheduled runs and Live) and sent on the channels above, with one message when it recovers.</span>
      {value.map((r, i) => {
        const m = PERF_ALERT_METRICS.find((x) => x.key === r.metric);
        return (
          <div key={i} className="flex flex-wrap items-center gap-2">
            <select aria-label="Metric" value={r.metric} className={inp}
              onChange={(e) => { const n = PERF_ALERT_METRICS.find((x) => x.key === e.target.value)!; set(i, { metric: n.key, op: n.op, value: n.value }); }}>
              {PERF_ALERT_METRICS.map((x) => <option key={x.key} value={x.key}>{x.label}</option>)}
            </select>
            <select aria-label="Direction" value={r.op} onChange={(e) => set(i, { op: e.target.value as '>' })} className={inp}>
              <option value=">">is above</option><option value="<">is below</option></select>
            <input aria-label="Limit" type="number" min={0} step="any" value={Number.isFinite(r.value) ? r.value : ''}
              onChange={(e) => set(i, { value: e.target.value === '' ? NaN : Number(e.target.value) })} className={`${inp} w-[90px] text-right`} />
            <span className="text-[#64748B]">{m?.unit} for</span>
            <input aria-label="Minutes" type="number" min={1} max={120} value={r.minutes}
              onChange={(e) => set(i, { minutes: Math.max(1, Math.min(120, Number(e.target.value) || 1)) })} className={`${inp} w-[64px] text-right`} />
            <span className="text-[#64748B]">minutes</span>
            <button type="button" onClick={() => onChange(value.filter((_, j) => j !== i))} aria-label="Remove rule"
              className="ml-auto inline-flex h-8 items-center rounded-[8px] px-2 text-[#B42318] hover:bg-[#FDECEC]"><X size={14} /></button>
          </div>);
      })}
      {value.length < 10 && <button type="button" onClick={add} className="self-start text-[12px] font-medium text-[#28578F] hover:underline">+ Add a performance alert</button>}
    </fieldset>
  );
}
