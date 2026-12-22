'use client';

/*
 * Inventory -> APIs (/assets?tab=apis): the whole API flow in one tab, in this order:
 *   1. Bank API map (ApiBankMap): who calls -> gateway -> what the APIs do; a box filters the list.
 *   2. API list: filters, categories, found by, scan bar; the OWASP API Top 10 table under it.
 *   3. API detail (DetailPanel, ?api.pick=<id>): operations, findings, OWASP, scan, code repos, found by.
 *   4. Find more APIs: every source (upload, probe, connectors, code, app, web, traffic, portal, by hand).
 * Links out: findings -> Vulnerability Register, repo -> From code (?api.code=<id>), connectors page, Report Builder.
 *
 * Data: GET /api-security/apis (one row per API asset: asset_type "api"), GET /api-security/apis/{id}.
 * Actions: upload a spec (OpenAPI/Swagger JSON or YAML, Postman, GraphQL SDL), find published specs on web
 * assets (POST /api-security/probe), change test environment / speed limit / login (PATCH), scan one, the
 * selected or all APIs at a depth (ApiScanControls), schedules, test users, OWASP API Top 10 summary.
 * A scan is read-only (GET/HEAD/OPTIONS) at every depth but super deep, which needs a test-environment API.
 * Login values are write-only: the page sends them, never reads them back.
 */
import { Fragment, type ReactNode, useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Loader2, Plug, Radar, Search, Upload } from 'lucide-react';
import apiClient from '@/lib/api';
import { Drill } from '@/components/interactive';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { usePermissions } from '@/hooks/usePermissions';
import { useUrlState } from '@/lib/interactive/nav';
import { ApiOwasp, ApiScheduleAndUsers, CatalogueScanBar, DepthSelect, OwaspSummary } from './ApiScanControls';
import { ApiCategoryBar, ApiClassification, CategoryChips } from './ApiCategoryControls';
import ApiBankMap from './ApiBankMap';
import ApiFromCode from './ApiFromCode';
import { ApiSourcesPanel, SOURCES, type SourceKey, upload } from './ApiSourcesPanel';
import { BTN, BTN_PRIMARY, INPUT, LBL, errText, useCategorised } from './apiCategories';

type ApiRow = {
  id: number; name: string; base_url: string; spec_format: string | null; version: string | null;
  title: string | null; auth_type: string | null; gateway: string | null; test_environment: boolean;
  rate_limit_rps: number; operation_count: number; read_operations: number; write_operations: number;
  source: string; source_url: string | null; has_login: boolean; auth_header: string | null;
  last_scan_job_id: number | null; last_scan_at: string | null; internet_facing: boolean;
  runs_on: { id: number; name: string } | null; open_finding_ids: number[]; found_by?: string[];
  rate_burst?: number | null; rate_limit_check?: boolean | null; last_scan_depth?: string | null; last_scan_note?: string | null; scan_queued_at?: string | null;
  scan_schedule_seconds?: number | null; scan_schedule_depth?: string | null; scan_next_run_at?: string | null;
};
type ApiDetail = ApiRow & {
  auth_scheme?: string; operations: { method: string; path: string }[];
  test_users?: { id: number; role: string; role_level: number; label: string | null }[];
};

const KEY = ['api-catalogue'];
const TD = 'px-3 py-2 align-top text-[12px] text-[#334155]';
const LINK = 'font-semibold text-[#005B96] hover:underline';
const FORMAT: Record<string, string> = { openapi3: 'OpenAPI 3', swagger2: 'Swagger 2', postman: 'Postman', graphql: 'GraphQL' };

function FindingsNum({ ids, name }: { ids: number[]; name: string }) {
  const label = `Open findings on ${name}`;
  return (
    <Drill as="span" variant="text" scope="none" entity="findings" filters={{ ids: ids.length ? ids.join(',') : '0' }} count={ids.length}
      label={label} title={label} className={ids.length ? 'font-semibold text-[#B23A3A]' : ''}>
      {ids.length}
    </Drill>
  );
}

export default function ApiCatalogue() {
  const qc = useQueryClient();
  const { hasPermission } = usePermissions();
  const canCreate = hasPermission('assets:asset_inventory:create');
  const canScan = hasPermission('pentest:scan:execute');
  const [selected, setSelected] = useState<number[]>([]);
  const q = useQuery({ queryKey: KEY, queryFn: async () => (await apiClient.get('/api-security/apis')).data.apis as ApiRow[] });
  const [pickStr, setPick] = useUrlState<string>('api.pick', '');
  const [uploading, setUploading] = useState(false);
  const [sourcing, setSourcing] = useState<SourceKey | null>(null);
  const [probeMsg, setProbeMsg] = useState<string | null>(null);
  const [probeLeft, setProbeLeft] = useState<number[]>([]);   // assets the last probe had no time for
  const probe = useMutation({
    mutationFn: async () => (await apiClient.post('/api-security/probe', probeLeft.length ? { asset_ids: probeLeft } : {})).data as { checked: number; found: any[]; not_checked?: number[] },
    onSuccess: (r) => {
      const added = r.found.filter((f) => f.api_asset_id).length;
      const left = r.not_checked?.length ?? 0;
      setProbeLeft(r.not_checked ?? []);
      setProbeMsg(`Checked ${r.checked} web asset${r.checked === 1 ? '' : 's'}: ${added} new API${added === 1 ? '' : 's'} found.`
        + (left ? ` ${left} not checked yet: run it again to continue.` : ''));
      qc.invalidateQueries({ queryKey: KEY });
    },
    onError: (e) => setProbeMsg(errText(e)),
  });
  const all = q.data ?? [];
  const ctl = useCategorised(all);     // domain / channel / exposure / sensitivity filters + group-by
  const rows = ctl.rows;
  const pick = Number(pickStr) || null;

  const toFind = () => document.getElementById('api-find-more')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  const head = (title: string, text: string, right?: ReactNode) => (
    <div className="ix-head flex flex-wrap items-start justify-between gap-3" style={{ margin: 0, padding: '10px 14px 9px' }}>
      <div><h2 className="m-0 text-[13px]">{title}</h2><p className="m-0 mt-0.5 text-[11.5px] text-[#64748B]">{text}</p></div>
      {right}
    </div>
  );

  return (
    <div className="flex flex-col gap-2.5 pb-3" data-api-catalogue>
      <div className="overflow-hidden rounded-[13px] border border-[#E2E5EC] bg-white" data-api-step="map">
        {head('1 · Bank API map', 'Who calls the APIs, which gateway they pass, and what they do. Click a box to filter the API list below.')}
        <div className="px-4 pb-3">
          {all.length ? <ApiBankMap ctl={ctl} /> : (
            <p className="m-0 py-3 text-[12px] text-[#64748B]">The map fills in once the list has APIs. <button type="button" className={LINK} onClick={toFind}>Find APIs</button> to start.</p>)}
        </div>
      </div>
      <div className="overflow-hidden rounded-[13px] border border-[#E2E5EC] bg-white" data-api-step="list">
        {head('2 · API list', 'Every API the bank has and the sources that found it. Click a row for its detail: operations, findings, OWASP, scan. Scans are read-only except super deep on an API marked test environment.',
          <div className="flex items-center gap-3 text-[11.5px]">
            <Link href="/reports?asset_category=api" className={LINK} title="Report Builder with the API asset category">Report on APIs</Link>
            {canCreate && <button type="button" className={BTN} onClick={toFind}><Search className="h-3.5 w-3.5" />Find more APIs</button>}
          </div>)}
        <CatalogueScanBar selected={selected} total={rows.length} canScan={canScan}
          onDone={() => { setSelected([]); qc.invalidateQueries({ queryKey: KEY }); }} />
        <ApiCategoryBar ctl={ctl} shown={rows.length} total={all.length} />
        {q.isLoading ? (
          <div className="flex items-center gap-2 px-4 py-8 text-[12.5px] text-[#64748B]"><Loader2 className="h-4 w-4 animate-spin" />Reading the API catalogue…</div>
        ) : q.isError ? (
          <div className="px-4 py-8 text-[12.5px] text-[#B23A3A]">The API catalogue could not be loaded. Reload the page to try again.</div>
        ) : all.length === 0 ? (
          <div className="flex flex-col items-center gap-1.5 px-4 py-10 text-center text-[12.5px] text-[#64748B]">
            <Plug className="h-5 w-5 text-[#94A3B8]" />No APIs yet. Add them under <button type="button" className={LINK} onClick={toFind}>4 · Find more APIs</button>: upload a spec, find specs on web assets, connect a gateway, read a repository, or add them by hand.
          </div>
        ) : (
          <table className="w-full table-fixed border-collapse">
            <colgroup><col style={{ width: '34px' }} /><col style={{ width: '20%' }} /><col style={{ width: '21%' }} /><col style={{ width: '10%' }} /><col style={{ width: '8%' }} /><col style={{ width: '13%' }} /><col style={{ width: '12%' }} /><col style={{ width: '7%' }} /><col /></colgroup>
            <thead>
              <tr className="text-left text-[10.5px] uppercase tracking-[.04em]">
                <th className="ix-thead px-2 py-2"><input type="checkbox" aria-label="Select all APIs" checked={rows.length > 0 && selected.length === rows.length}
                  onChange={(e) => setSelected(e.target.checked ? rows.map((r) => r.id) : [])} /></th>
                <th className="ix-thead px-3 py-2">API</th><th className="ix-thead px-3 py-2">Base URL</th>
                <th className="ix-thead px-3 py-2">Spec</th><th className="ix-thead px-3 py-2 text-right">Operations</th>
                <th className="ix-thead px-3 py-2">Found by</th><th className="ix-thead px-3 py-2">Runs on</th><th className="ix-thead px-3 py-2 text-right">Findings</th>
                <th className="ix-thead px-3 py-2">Mode</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => (
                <Fragment key={r.id}>
                {ctl.filters.group && (i === 0 || ctl.groupOf(rows[i - 1].id) !== ctl.groupOf(r.id)) && (
                  <tr className="bg-[#F8FAFC]" data-api-group><td colSpan={9} className="px-3 py-1.5 text-[11px] font-semibold uppercase tracking-[.04em] text-[#475569]">{ctl.groupOf(r.id) || 'Not classified yet'}</td></tr>)}
                <tr className="cursor-pointer border-b border-[#EEF1F4] hover:bg-[#F7FAFC]" onClick={() => setPick(String(r.id))} data-api-row={r.id}>
                  <td className="px-2 py-2 align-top" onClick={(e) => e.stopPropagation()}>
                    <input type="checkbox" aria-label={`Select ${r.name}`} checked={selected.includes(r.id)}
                      onChange={(e) => setSelected(e.target.checked ? [...selected, r.id] : selected.filter((x) => x !== r.id))} /></td>
                  <td className={TD} style={{ overflowWrap: 'anywhere' }}>
                    <b className="font-semibold text-[#0F172A]">{r.name}</b>
                    <span className="block text-[11px] text-[#64748B]">{[r.version && `version ${r.version}`, r.auth_type, r.internet_facing ? 'internet-facing' : null].filter(Boolean).join(' · ') || '—'}</span>
                    <CategoryChips c={ctl.byId.get(r.id)} cats={ctl.cats.data} />
                  </td>
                  <td className={`${TD} font-mono text-[11.5px]`} style={{ overflowWrap: 'anywhere' }}>{r.base_url}</td>
                  <td className={TD}>{r.spec_format ? FORMAT[r.spec_format] ?? r.spec_format : <span className="text-[#94A3B8]">no spec</span>}
                    <span className="block text-[11px] text-[#64748B]">{r.gateway ? `gateway: ${r.gateway}` : r.source === 'probe' ? 'found on web asset' : r.source === 'upload' ? 'uploaded' : ''}</span>
                  </td>
                  <td className={`${TD} text-right tabular-nums`}>{r.operation_count ?? '—'}</td>
                  <td className={TD} data-api-found-by>{(r.found_by ?? []).map((s) => <span key={s} className="mb-0.5 mr-1 inline-block rounded border border-[#E2E8F0] bg-[#F8FAFC] px-1.5 py-px text-[11px] text-[#334155]">{s}</span>)}</td>
                  <td className={TD} onClick={(e) => e.stopPropagation()}>{r.runs_on ? <Link href={`/assets/${r.runs_on.id}`} className="font-semibold text-[#005B96] hover:underline">{r.runs_on.name}</Link> : <span className="text-[#94A3B8]">not linked</span>}</td>
                  <td className={`${TD} text-right tabular-nums`} onClick={(e) => e.stopPropagation()}><FindingsNum ids={r.open_finding_ids} name={r.name} /></td>
                  <td className={TD}>{r.test_environment ? <span className="font-semibold text-[#B45309]">test environment</span> : 'read-only'}<span className="block text-[11px] text-[#64748B]">{r.rate_limit_rps}/s{r.has_login ? ' · login set' : ''}{r.scan_queued_at ? ' · scan queued' : ''}</span></td>
                </tr>
                </Fragment>
              ))}
            </tbody>
          </table>
        )}
      </div>
      <OwaspSummary onPick={(id) => setPick(String(id))} />
      <div id="api-find-more" className="overflow-hidden rounded-[13px] border border-[#E2E5EC] bg-white" data-api-step="find">
        {head('4 · Find more APIs', 'Every way CAIVA finds the bank\'s APIs. Each source adds to the list above (same base URL = same API) and nothing is scanned until you start a scan.')}
        {canCreate ? (
          <div className="flex flex-wrap items-center gap-2 px-4 pb-3" data-api-sources-bar>
            <button type="button" className={BTN_PRIMARY} onClick={() => setUploading(true)}><Upload className="h-3.5 w-3.5" />Upload spec</button>
            <button type="button" className={BTN} disabled={probe.isPending} onClick={() => { setProbeMsg(null); probe.mutate(); }}
              title="Look for swagger.json, openapi.json and v3/api-docs on the web assets in the inventory">
              {probe.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Radar className="h-3.5 w-3.5" />}Find specs on web assets
            </button>
            {SOURCES.map((s) => <button key={s.key} type="button" className={BTN} onClick={() => setSourcing(s.key)}>{s.label}</button>)}
            <Link href="/admin/connectors" className={BTN} title="Kong, Azure APIM, AWS API Gateway, Apigee and other connectors with API discovery on"><Plug className="h-3.5 w-3.5" />Gateways and connectors</Link>
          </div>
        ) : <p className="m-0 px-4 pb-3 text-[12px] text-[#64748B]">Adding APIs needs the inventory create permission.</p>}
        {probeMsg && <div className="border-t border-[#EEF1F4] px-4 py-2 text-[11.5px] text-[#475569]" data-probe-result>{probeMsg}</div>}
      </div>
      <ApiFromCode />
      {uploading && <UploadPanel onClose={() => setUploading(false)} onDone={(id) => { setUploading(false); qc.invalidateQueries({ queryKey: KEY }); setPick(String(id)); }} />}
      {pick && <DetailPanel id={pick} onClose={() => setPick(null)} />}
      {sourcing && <ApiSourcesPanel initial={sourcing} onClose={() => setSourcing(null)} onDone={() => qc.invalidateQueries({ queryKey: KEY })} />}
    </div>
  );
}

function UploadPanel({ onClose, onDone }: { onClose: () => void; onDone: (id: number) => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [baseUrl, setBaseUrl] = useState('');
  const [name, setName] = useState('');
  const [internet, setInternet] = useState(false);
  const [testEnv, setTestEnv] = useState(false);
  const [rps, setRps] = useState(5);
  const up = useMutation({
    mutationFn: async () => (await upload('/api-security/apis', file as File, {
      base_url: baseUrl.trim(), name: name.trim(), internet_facing: String(internet), test_environment: String(testEnv), rate_limit_rps: String(rps),
    })) as ApiDetail,
    onSuccess: (d) => onDone(d.id),
  });
  return (
    <RightSlidePanel isOpen onClose={onClose} title="Upload an API spec" subtitle="OpenAPI / Swagger (JSON or YAML), Postman collection or GraphQL schema" width="w-full max-w-lg"
      footer={<div className="flex justify-end gap-2"><button type="button" className={BTN} onClick={onClose}>Cancel</button>
        <button type="button" className={BTN_PRIMARY} disabled={!file || up.isPending} onClick={() => up.mutate()}>{up.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}Add to catalogue</button></div>}>
      <div className="flex flex-col gap-3.5" data-api-upload>
        <div><label className={LBL} htmlFor="api-spec-file">Spec file</label>
          <input id="api-spec-file" type="file" accept=".json,.yaml,.yml,.graphql,.graphqls,.gql" className="text-[12px]" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></div>
        <div><label className={LBL} htmlFor="api-base-url">Base URL</label>
          <input id="api-base-url" className={INPUT} placeholder="https://api.bank.example/v1 (empty: taken from the spec)" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} />
          <p className="m-0 mt-1 text-[11px] text-[#64748B]">Scans touch this host only. A GraphQL schema needs its endpoint URL here.</p></div>
        <div><label className={LBL} htmlFor="api-name">Name</label>
          <input id="api-name" className={INPUT} placeholder="empty: the spec's title" value={name} onChange={(e) => setName(e.target.value)} /></div>
        <div><label className={LBL} htmlFor="api-rps">Calls per second during a scan</label>
          <input id="api-rps" type="number" min={1} max={50} className={`${INPUT} w-28`} value={rps} onChange={(e) => setRps(Math.max(1, Math.min(50, Number(e.target.value) || 1)))} /></div>
        <label className="flex items-center gap-2 text-[12.5px] text-[#334155]"><input type="checkbox" checked={internet} onChange={(e) => setInternet(e.target.checked)} />Internet-facing</label>
        <label className="flex items-start gap-2 text-[12.5px] text-[#334155]"><input type="checkbox" className="mt-0.5" checked={testEnv} onChange={(e) => setTestEnv(e.target.checked)} />
          <span>Test environment: scans may <b>create, change and delete data</b> (POST, PUT, PATCH, DELETE). Leave off for production.</span></label>
        {up.isError && <p className="m-0 text-[12px] text-[#B23A3A]">{errText(up.error)}</p>}
      </div>
    </RightSlidePanel>
  );
}

function DetailPanel({ id, onClose }: { id: number; onClose: () => void }) {
  const qc = useQueryClient();
  const { hasPermission } = usePermissions();
  const canEdit = hasPermission('assets:asset_inventory:edit');
  const canScan = hasPermission('pentest:scan:execute');
  const d = useQuery({ queryKey: [...KEY, id], queryFn: async () => (await apiClient.get(`/api-security/apis/${id}`)).data as ApiDetail });
  const code = useQuery({ queryKey: ['api-from-code', 'api', id], queryFn: async () => (await apiClient.get(`/api-security/code/apis/${id}/operations`)).data as { repos: { id: number; name: string | null }[] } });
  const [token, setToken] = useState('');
  const [header, setHeader] = useState<string | null>(null);
  const [scheme, setScheme] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [depth, setDepth] = useState('medium');
  const refresh = (x: ApiDetail) => { qc.setQueryData([...KEY, id], x); qc.invalidateQueries({ queryKey: KEY }); };
  const save = useMutation({
    mutationFn: async (body: Record<string, unknown>) => (await apiClient.patch(`/api-security/apis/${id}`, body)).data as ApiDetail,
    onSuccess: (x) => { refresh(x); setToken(''); setMsg('Saved.'); },
    onError: (e) => setMsg(errText(e)),
  });
  const scan = useMutation({
    mutationFn: async () => (await apiClient.post(`/api-security/apis/${id}/scan`, { depth })).data as { job_id: number | null; status: string; already_running?: boolean },
    onSuccess: (r) => {
      setMsg(r.already_running ? 'A scan of this API is already queued or running.'
        : r.job_id ? `Scan started (job ${r.job_id}). Findings land in the Vulnerability Register.`
          : 'Scan queued: it starts when one of the running API scans ends.');
      qc.invalidateQueries({ queryKey: KEY });
    },
    onError: (e) => setMsg(errText(e)),
  });
  const a = d.data;
  return (
    <RightSlidePanel isOpen onClose={onClose} title={a?.name ?? 'API'} subtitle={a?.base_url} width="w-full max-w-2xl"
      footer={a && canScan ? <div className="flex items-center justify-between gap-3">
        <span className="text-[11.5px] text-[#64748B]">{depth === 'super' ? 'Super deep: write calls allowed (test environment).' : 'Read-only: GET, HEAD and OPTIONS only.'} {a.rate_limit_rps} calls per second, this host only.</span>
        <span className="flex items-center gap-2"><DepthSelect id="api-scan-depth" value={depth} onChange={setDepth} testEnv={a.test_environment} />
        <button type="button" className={BTN_PRIMARY} disabled={scan.isPending} onClick={() => { setMsg(null); scan.mutate(); }}>{scan.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}Scan API</button></span></div> : undefined}>
      {d.isLoading || !a ? (
        <div className="flex items-center gap-2 py-6 text-[12.5px] text-[#64748B]"><Loader2 className="h-4 w-4 animate-spin" />Loading…</div>
      ) : (
        <div className="flex flex-col gap-4" data-api-detail={a.id}>
          {msg && <p className="m-0 rounded-[8px] bg-[#F1F5F9] px-3 py-2 text-[12px] text-[#334155]" data-api-msg>{msg}</p>}
          <dl className="grid grid-cols-[150px_1fr] gap-x-3 gap-y-1.5 text-[12.5px]">
            <dt className="text-[#64748B]">Spec</dt><dd className="m-0">{a.spec_format ? FORMAT[a.spec_format] ?? a.spec_format : 'no spec'}{a.version ? `, version ${a.version}` : ''}</dd>
            <dt className="text-[#64748B]">Login type (spec)</dt><dd className="m-0">{a.auth_type || 'not declared'}</dd>
            <dt className="text-[#64748B]">Operations</dt><dd className="m-0">{a.operation_count ?? 0} ({a.read_operations ?? 0} read, {a.write_operations ?? 0} write)</dd>
            <dt className="text-[#64748B]">Internet-facing</dt><dd className="m-0">{a.internet_facing ? 'yes' : 'no'}</dd>
            <dt className="text-[#64748B]">Runs on</dt><dd className="m-0">{a.runs_on ? <Link href={`/assets/${a.runs_on.id}`} className="font-semibold text-[#005B96] hover:underline">{a.runs_on.name}</Link> : 'not linked'}</dd>
            <dt className="text-[#64748B]">Found by</dt><dd className="m-0" style={{ overflowWrap: 'anywhere' }} data-api-detail-found-by>{(a.found_by ?? []).join(', ') || '—'}
              {a.source_url ? <span className="block text-[11px] text-[#64748B]">{a.source_url}</span> : null}
              {a.gateway ? <span className="block text-[11px] text-[#64748B]">gateway {a.gateway} · <Link href="/admin/connectors" className={LINK}>connectors</Link></span> : null}</dd>
            <dt className="text-[#64748B]">Code</dt><dd className="m-0" data-api-detail-repos>{code.data?.repos.length ? code.data.repos.map((r, i) => (
              <span key={r.id}>{i ? ', ' : ''}<Link href={`/assets?tab=apis&api.code=${r.id}`} className={LINK}>{r.name ?? `repository ${r.id}`}</Link></span>))
              : <span className="text-[#94A3B8]">no repository linked: read one under From code</span>}</dd>
            <dt className="text-[#64748B]">Open findings</dt><dd className="m-0"><FindingsNum ids={a.open_finding_ids} name={a.name} /> in the Vulnerability Register · <Link href={`/assets/${a.id}`} className="text-[#005B96] hover:underline">open the asset</Link></dd>
          </dl>

          <ApiOwasp id={a.id} />

          <ApiClassification id={a.id} canEdit={canEdit} />

          {canEdit && (
            <section className="flex flex-col gap-2.5 rounded-[10px] border border-[#E2E5EC] p-3" data-api-settings>
              <h3 className="m-0 text-[12.5px]">Scan settings</h3>
              <label className="flex items-start gap-2 text-[12.5px] text-[#334155]">
                <input type="checkbox" className="mt-0.5" checked={a.test_environment} disabled={save.isPending}
                  onChange={(e) => save.mutate({ test_environment: e.target.checked })} />
                <span>Test environment: a <b>super deep</b> scan may <b>create, change and delete data</b>. Leave off for production APIs.</span>
              </label>
              <div className="flex items-center gap-2 text-[12.5px] text-[#334155]">Calls per second
                <input type="number" min={1} max={50} defaultValue={a.rate_limit_rps} className={`${INPUT} w-20`}
                  onBlur={(e) => { const v = Math.max(1, Math.min(50, Number(e.target.value) || 1)); if (v !== a.rate_limit_rps) save.mutate({ rate_limit_rps: v }); }} />
                <span className="ml-3">Rate-limit check burst</span>
                <input type="number" min={5} max={50} defaultValue={a.rate_burst ?? 20} className={`${INPUT} w-20`} title="requests sent back to back by the deep rate-limit check (never more than 50)"
                  onBlur={(e) => { const v = Math.max(5, Math.min(50, Number(e.target.value) || 20)); if (v !== (a.rate_burst ?? 20)) save.mutate({ rate_burst: v }); }} /></div>
              {!a.test_environment && (
                <label className="flex items-start gap-2 text-[12.5px] text-[#334155]">
                  <input type="checkbox" className="mt-0.5" checked={!!a.rate_limit_check} disabled={save.isPending}
                    onChange={(e) => save.mutate({ rate_limit_check: e.target.checked })} />
                  <span>Rate-limit check on this production API (deep scans): a short burst of at most the calls per second above + 2. Off by default.</span>
                </label>)}
              <div className="grid grid-cols-[1fr_110px] gap-2">
                <div><label className={LBL} htmlFor="api-auth-header">Login header</label>
                  <input id="api-auth-header" className={INPUT} value={header ?? a.auth_header ?? 'Authorization'} onChange={(e) => setHeader(e.target.value)} /></div>
                <div><label className={LBL} htmlFor="api-auth-scheme">Value form</label>
                  <select id="api-auth-scheme" className={INPUT} value={scheme ?? a.auth_scheme ?? 'bearer'} onChange={(e) => setScheme(e.target.value)}>
                    <option value="bearer">Bearer token</option><option value="raw">As typed</option></select></div>
              </div>
              <div><label className={LBL} htmlFor="api-auth-value">Test login token {a.has_login && <span className="normal-case text-[#1e7a42]">(set)</span>}</label>
                <input id="api-auth-value" type="password" autoComplete="off" className={INPUT} placeholder={a.has_login ? 'type a new token to replace it' : 'a dedicated test account token, never a customer login'} value={token} onChange={(e) => setToken(e.target.value)} /></div>
              <div className="flex justify-end gap-2">
                {a.has_login && <button type="button" className={BTN} disabled={save.isPending} onClick={() => save.mutate({ auth_value: '' })}>Remove login</button>}
                <button type="button" className={BTN_PRIMARY} disabled={save.isPending || (!token && header === null && scheme === null)}
                  onClick={() => save.mutate({ ...(header !== null ? { auth_header: header } : {}), ...(scheme !== null ? { auth_scheme: scheme } : {}), ...(token ? { auth_value: token } : {}) })}>Save login</button>
              </div>
            </section>
          )}

          <ApiScheduleAndUsers id={a.id} a={a} canEdit={canEdit} canScan={canScan} onSaved={refresh} />

          <section>
            <h3 className="m-0 mb-1.5 text-[12.5px]">Operations ({a.operations.length})</h3>
            <div className="max-h-[320px] overflow-auto rounded-[10px] border border-[#E2E5EC]">
              <table className="w-full border-collapse text-[12px]">
                <tbody>
                  {a.operations.map((o, i) => (
                    <tr key={`${o.method}-${o.path}-${i}`} className="border-b border-[#EEF1F4]">
                      <td className="w-24 px-3 py-1 font-mono text-[11px] font-semibold text-[#475569]">{o.method}</td>
                      <td className="px-3 py-1 font-mono text-[11.5px] text-[#0F172A]" style={{ overflowWrap: 'anywhere' }}>{o.path}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </div>
      )}
    </RightSlidePanel>
  );
}
