'use client';

/*
 * "Find more APIs": every extra discovery source with its own inputs. Nothing found here is scanned: it is
 * listed in the catalogue (found by: ...) and a person starts the scan.
 * Data: POST /api-security/sources/{manual, manual-csv, mobile-app, web-frontend, traffic, portal},
 * GET /api-security/sources/candidates, POST /api-security/probe (the existing spec probe, one asset).
 */
import { useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Loader2, Search } from 'lucide-react';
import apiClient from '@/lib/api';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { BTN, BTN_PRIMARY, INPUT, LBL, SELECT, errText, useCategories } from './apiCategories';

type Added = { added?: { id: number; name: string }[]; updated?: { id: number; name: string }[]; skipped?: { base_url: string; reason: string }[]; errors?: { line: number; error: string }[] };
export const SOURCES = [
  { key: 'manual', label: 'Add by hand / CSV' },
  { key: 'mobile', label: 'Mobile app file' },
  { key: 'web', label: 'Web banking front-end' },
  { key: 'traffic', label: 'HAR / access log' },
  { key: 'portal', label: 'Developer portal' },
  { key: 'candidates', label: 'API candidates' },
] as const;
export type SourceKey = typeof SOURCES[number]['key'];

/** multipart POST of one file plus fields (empty values left out); resolves to the response body */
export const upload = (path: string, file: File, extra: Record<string, string> = {}) => {
  const fd = new FormData();
  fd.append('file', file);
  Object.entries(extra).forEach(([k, v]) => v && fd.append(k, v));
  return apiClient.post(path, fd, { headers: { 'Content-Type': 'multipart/form-data' } }).then((r) => r.data);
};

function Summary({ r }: { r: (Added & Record<string, any>) | null }) {
  if (!r) return null;
  const n = (x?: unknown[]) => x?.length ?? 0;
  return (
    <div className="flex flex-col gap-1 rounded-[8px] bg-[#F1F5F9] px-3 py-2 text-[12px] text-[#334155]" data-source-result>
      <span><b>{n(r.added)}</b> API{n(r.added) === 1 ? '' : 's'} added, <b>{n(r.updated)}</b> updated. Not scanned: start a scan from the catalogue.</span>
      {(r.added ?? []).concat(r.updated ?? []).slice(0, 12).map((a) => <span key={a.id} className="font-mono text-[11px]">{a.name}</span>)}
      {n(r.skipped) > 0 && <span className="text-[#B45309]">Skipped: {r.skipped!.map((s) => `${s.base_url} (${s.reason})`).join('; ')}</span>}
      {n(r.errors) > 0 && <span className="text-[#B23A3A]">Rows refused: {r.errors!.map((e) => `line ${e.line}: ${e.error}`).join('; ')}</span>}
      {n(r.secrets) > 0 && <span className="text-[#B23A3A]">Hard-coded secrets in the app (value not kept): {r.secrets.map((s: any) => `${s.kind} in ${s.location}`).join('; ')}</span>}
      {n(r.fetched) > 0 && <span className="text-[#64748B]">GET requests sent: {r.fetched.length}{n(r.not_fetched) ? `; not fetched: ${r.not_fetched.length} (other host or cap)` : ''}</span>}
      {r.used != null && <span className="text-[#64748B]">{r.used} calls read from {r.lines} lines ({r.format}).</span>}
    </div>
  );
}

function ManualSource({ onDone }: { onDone: () => void }) {
  const cats = useCategories();
  const [f, setF] = useState<Record<string, string>>({ name: '', base_url: '', domain: '', channel: '', owner: '', exposure: '', auth_type: '', notes: '' });
  const [csv, setCsv] = useState<File | null>(null);
  const [res, setRes] = useState<any>(null);
  const add = useMutation({
    mutationFn: async () => (await apiClient.post('/api-security/sources/manual', Object.fromEntries(Object.entries(f).filter(([, v]) => v.trim())))).data,
    onSuccess: (r) => { setRes({ added: r.created ? [{ id: r.id, name: f.name || f.base_url }] : [], updated: r.created ? [] : [{ id: r.id, name: f.name || f.base_url }] }); onDone(); },
    onError: (e) => setRes({ errors: [{ line: 0, error: errText(e) }] }),
  });
  const imp = useMutation({ mutationFn: () => upload('/api-security/sources/manual-csv', csv as File), onSuccess: (r) => { setRes(r); onDone(); }, onError: (e) => setRes({ errors: [{ line: 0, error: errText(e) }] }) });
  const field = (k: string, label: string, ph = '') => (
    <div><label className={LBL} htmlFor={`api-man-${k}`}>{label}</label>
      <input id={`api-man-${k}`} className={INPUT} placeholder={ph} value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} /></div>);
  const pick = (k: string, label: string, list?: { key: string; label: string }[]) => (
    <div><label className={LBL} htmlFor={`api-man-${k}`}>{label}</label>
      <select id={`api-man-${k}`} className={`${SELECT} w-full`} value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })}>
        <option value="">automatic</option>{(list ?? []).map((o) => <option key={o.key} value={o.key}>{o.label}</option>)}</select></div>);
  return (
    <div className="flex flex-col gap-3">
      <div className="grid grid-cols-2 gap-2.5">
        {field('name', 'Name', 'Transfer API')}{field('base_url', 'Base URL', 'https://api.bank.example/v1')}
        {pick('domain', 'Domain', cats.data?.domains)}{pick('channel', 'Channel', cats.data?.channels)}
        {pick('exposure', 'Exposure', cats.data?.exposures)}{field('auth_type', 'Auth type', 'oauth2, mtls, api-key')}
        {field('owner', 'Owner', 'Payments IT')}{field('notes', 'Notes')}
      </div>
      <div className="flex justify-end"><button type="button" className={BTN_PRIMARY} disabled={!f.base_url.trim() || add.isPending} onClick={() => add.mutate()}>
        {add.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}Add API</button></div>
      <div className="border-t border-[#EEF1F4] pt-3">
        <label className={LBL} htmlFor="api-man-csv">CSV import</label>
        <p className="m-0 mb-1.5 text-[11px] text-[#64748B]">Columns: name, base_url, domain, channel, owner, exposure, auth_type, notes (base_url required; up to 2000 rows).</p>
        <div className="flex items-center gap-2"><input id="api-man-csv" type="file" accept=".csv,text/csv" className="text-[12px]" onChange={(e) => setCsv(e.target.files?.[0] ?? null)} />
          <button type="button" className={BTN} disabled={!csv || imp.isPending} onClick={() => imp.mutate()}>{imp.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}Import CSV</button></div>
      </div>
      <Summary r={res} />
    </div>
  );
}

function FileSource({ path, accept, hint, withHost, onDone }: { path: string; accept: string; hint: string; withHost?: boolean; onDone: () => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [host, setHost] = useState('');
  const [res, setRes] = useState<any>(null);
  const run = useMutation({ mutationFn: () => upload(path, file as File, withHost ? { base_url: host.trim() } : {}), onSuccess: (r) => { setRes(r); onDone(); }, onError: (e) => setRes({ errors: [{ line: 0, error: errText(e) }] }) });
  return (
    <div className="flex flex-col gap-3">
      <p className="m-0 text-[12px] text-[#475569]">{hint}</p>
      <input type="file" accept={accept} aria-label="File" className="text-[12px]" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
      {withHost && <div><label className={LBL} htmlFor="api-src-host">Host of the logged API (for logs without a host column)</label>
        <input id="api-src-host" className={INPUT} placeholder="https://api.bank.example" value={host} onChange={(e) => setHost(e.target.value)} /></div>}
      <div className="flex justify-end"><button type="button" className={BTN_PRIMARY} disabled={!file || run.isPending} onClick={() => { setRes(null); run.mutate(); }}>
        {run.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}Read file</button></div>
      <Summary r={res} />
    </div>
  );
}

function UrlSource({ path, hint, placeholder, withBase, onDone }: { path: string; hint: string; placeholder: string; withBase?: boolean; onDone: () => void }) {
  const [url, setUrl] = useState('');
  const [base, setBase] = useState('');
  const [res, setRes] = useState<any>(null);
  const run = useMutation({
    mutationFn: async () => (await apiClient.post(path, { url: url.trim(), ...(withBase && base.trim() ? { base_url: base.trim() } : {}) })).data,
    onSuccess: (r) => {
      setRes(r.specs ? { added: r.specs.filter((s: any) => s.created).map((s: any) => ({ id: s.api_asset_id, name: s.name })),
        updated: r.specs.filter((s: any) => s.api_asset_id && !s.created).map((s: any) => ({ id: s.api_asset_id, name: s.name })),
        skipped: r.specs.filter((s: any) => s.skipped).map((s: any) => ({ base_url: s.spec_url, reason: s.skipped })) } : r);
      onDone();
    },
    onError: (e) => setRes({ errors: [{ line: 0, error: errText(e) }] }),
  });
  return (
    <div className="flex flex-col gap-3">
      <p className="m-0 text-[12px] text-[#475569]">{hint}</p>
      <div><label className={LBL} htmlFor="api-src-url">URL</label><input id="api-src-url" className={INPUT} placeholder={placeholder} value={url} onChange={(e) => setUrl(e.target.value)} /></div>
      {withBase && <div><label className={LBL} htmlFor="api-src-base">Base URL (only if the spec names no server)</label><input id="api-src-base" className={INPUT} value={base} onChange={(e) => setBase(e.target.value)} /></div>}
      <div className="flex justify-end"><button type="button" className={BTN_PRIMARY} disabled={url.trim().length < 8 || run.isPending} onClick={() => { setRes(null); run.mutate(); }}>
        {run.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}Read</button></div>
      <Summary r={res} />
    </div>
  );
}

type Candidate = { asset_id: number; name: string; host: string; asset_type: string; origin_source: string | null; internet_facing: boolean; reason: string };

function Candidates({ onDone }: { onDone: () => void }) {
  const q = useQuery({ queryKey: ['api-candidates'], queryFn: async () => (await apiClient.get('/api-security/sources/candidates')).data.candidates as Candidate[] });
  const [msg, setMsg] = useState<Record<number, string>>({});
  const probe = useMutation({
    mutationFn: async (id: number) => ({ id, r: (await apiClient.post('/api-security/probe', { asset_ids: [id] })).data as { found: any[] } }),
    onSuccess: ({ id, r }) => { setMsg({ ...msg, [id]: r.found.some((x) => x.api_asset_id) ? 'spec found: added' : r.found[0]?.skipped ?? 'no published spec found' }); onDone(); q.refetch(); },
    onError: (e, id) => setMsg({ ...msg, [id]: errText(e) }),
  });
  if (q.isLoading) return <div className="flex items-center gap-2 text-[12px] text-[#64748B]"><Loader2 className="h-4 w-4 animate-spin" />Looking through the inventory…</div>;
  const rows = q.data ?? [];
  return (
    <div className="flex flex-col gap-2">
      <p className="m-0 text-[12px] text-[#475569]">Hosts already in the inventory or found by external discovery whose name looks like an API, and web assets, with no API in the catalogue yet. No scan: Probe sends a few GETs for a published spec (openapi.json, swagger.json, v3/api-docs) on that host only.</p>
      {rows.length === 0 ? <p className="m-0 text-[12px] text-[#64748B]">No candidates.</p> : (
        <table className="w-full border-collapse text-[12px]"><tbody>
          {rows.map((c) => (
            <tr key={c.asset_id} className="border-b border-[#EEF1F4]" data-api-candidate={c.asset_id}>
              <td className="px-2 py-1.5"><b className="font-semibold">{c.host}</b><span className="block text-[11px] text-[#64748B]">{c.reason}{c.origin_source ? ` · ${c.origin_source}` : ''}</span></td>
              <td className="px-2 py-1.5 text-right">{msg[c.asset_id] ? <span className="text-[11.5px] text-[#475569]">{msg[c.asset_id]}</span>
                : <button type="button" className={BTN} disabled={probe.isPending} onClick={() => probe.mutate(c.asset_id)}><Search className="h-3.5 w-3.5" />Probe</button>}</td>
            </tr>))}
        </tbody></table>)}
    </div>
  );
}

export function ApiSourcesPanel({ initial = 'manual', onClose, onDone }: { initial?: SourceKey; onClose: () => void; onDone: () => void }) {
  const [src, setSrc] = useState<SourceKey>(initial);
  return (
    <RightSlidePanel isOpen onClose={onClose} title="Find more APIs" subtitle="Each source lists what it finds in the catalogue; nothing is scanned until you start a scan." width="w-full max-w-2xl">
      <div className="flex flex-col gap-3.5" data-api-sources>
        <div className="flex flex-wrap gap-1.5" role="tablist">
          {SOURCES.map((s) => (
            <button key={s.key} type="button" role="tab" aria-selected={src === s.key} onClick={() => setSrc(s.key)}
              className={`rounded-[8px] border px-2.5 py-1 text-[11.5px] font-semibold ${src === s.key ? 'border-[#005B96] bg-[#005B96] text-white' : 'border-[#D5DBE3] bg-white text-[#334155] hover:border-[#005B96]'}`}>{s.label}</button>))}
        </div>
        {src === 'manual' && <ManualSource onDone={onDone} />}
        {src === 'mobile' && <FileSource key="mobile" path="/api-security/sources/mobile-app" accept=".apk,.ipa" onDone={onDone}
          hint="Upload the bank's APK or IPA (up to 200 MB). It is read, never run: API hosts and paths in its code, resources and config files are listed (channel: mobile). A hard-coded key is reported by kind and file; its value is not kept." />}
        {src === 'web' && <UrlSource key="web" path="/api-security/sources/web-frontend" placeholder="https://ib.bank.example/" onDone={onDone}
          hint="A web banking page the bank owns (its host must be in the inventory). CAIVA sends GET requests only, to that page and its own scripts (up to 30, 15 MB, 45 s), and lists the API calls in them (channel: web)." />}
        {src === 'traffic' && <FileSource key="traffic" path="/api-security/sources/traffic" accept=".har,.log,.txt,.csv,.json" withHost onDone={onDone}
          hint="A HAR exported from the browser, or an access log: nginx / Apache, IIS W3C, HAProxy, F5 (Apache style) or CSV with method, path, host. Query values, cookies, Authorization headers and bodies are dropped before anything is stored; /accounts/123 becomes /accounts/{id}." />}
        {src === 'portal' && <UrlSource key="portal" path="/api-security/sources/portal" placeholder="https://developer.bank.example/docs/" withBase onDone={onDone}
          hint="A spec URL or a developer portal page (host in the inventory). CAIVA GETs it and the OpenAPI, Swagger or Postman links on the same host, and adds each spec. Links to other hosts are listed, not fetched." />}
        {src === 'candidates' && <Candidates onDone={onDone} />}
      </div>
    </RightSlidePanel>
  );
}
