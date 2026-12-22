'use client';

/*
 * Inventory -> APIs -> "From code": per repository asset, the API routes its code defines, the APIs it calls and the
 * spec files it carries (API list from the code). Routes no spec or gateway lists (shadow APIs, OWASP API9) are
 * highlighted; outbound calls show their OWASP API10 signs (plain http, TLS check off, no timeout, unvalidated use).
 *
 * Data: GET /api-security/code/repos, GET /api-security/code/repos/{id}. Action: POST .../repos/{id}/read
 * ("Read APIs from code", optional API to link the repo to). A read also runs after each repo scan.
 */
import { useMemo, useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Code2, Loader2, RefreshCw } from 'lucide-react';
import apiClient from '@/lib/api';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { usePermissions } from '@/hooks/usePermissions';
import { useUrlState } from '@/lib/interactive/nav';
import { BTN, SELECT, errText } from './apiCategories';

type ReadSummary = {
  status: 'running' | 'done' | 'failed'; trigger: string | null; error: string | null; commit_sha: string | null;
  started_at: string | null; finished_at: string | null; routes: number; undocumented: number; outbound: number;
  unsafe_calls: number; frameworks: string[]; linked_apis: { id: number; name: string; base_url: string | null }[];
};
type RepoRow = { id: number; name: string; url: string | null; read: ReadSummary | null };
type CodeRoute = {
  method: string; path: string; params: { name: string; in: string }[]; auth: string | null; file: string; line: number;
  framework: string; api_asset_id: number | null; documented: boolean;
};
type Outbound = {
  url: string | null; host: string | null; client: string; kind: string | null; file: string; line: number;
  issues: string[]; secret_present: boolean; secret_line: number | null; api_asset_id?: number | null; api_name?: string | null;
};
type RepoDetail = RepoRow & {
  routes: CodeRoute[]; outbound: Outbound[]; unsafe: { issue: string; file: string; line: number; detail: string }[];
  specs: { file: string; format: string | null; title?: string; operations: unknown[]; error: string | null; catalogue?: string; api_asset_id?: number }[];
  frameworks: string[]; linked_apis: ReadSummary['linked_apis']; files_read: number | null; truncated: boolean;
};

const KEY = ['api-from-code'];
const TD = 'px-3 py-2 align-top text-[12px] text-[#334155]';
const ISSUE: Record<string, string> = {
  'plain-http': 'plain http', 'no-timeout': 'no timeout', 'unsafe-sink': 'response used unchecked', 'tls-verify-off': 'TLS check off',
};
const when = (s: string | null) => (s ? new Date(s + (s.endsWith('Z') ? '' : 'Z')).toLocaleString() : '');

function Badge({ tone, children }: { tone: 'red' | 'amber' | 'grey' | 'green'; children: React.ReactNode }) {
  const c = { red: 'bg-[#FDECEC] text-[#B23A3A]', amber: 'bg-[#FEF3C7] text-[#92400E]', grey: 'bg-[#F1F5F9] text-[#475569]', green: 'bg-[#E8F5EE] text-[#1e7a42]' }[tone];
  return <span className={`inline-block whitespace-nowrap rounded-[6px] px-1.5 py-[1px] text-[10.5px] font-semibold ${c}`}>{children}</span>;
}

function ReadState({ r }: { r: ReadSummary | null }) {
  if (!r) return <span className="text-[#94A3B8]">not read yet</span>;
  if (r.status === 'running') return <span className="inline-flex items-center gap-1 text-[#005B96]"><Loader2 className="h-3 w-3 animate-spin" />reading…</span>;
  return (
    <>
      {r.status === 'failed' ? <span className="font-semibold text-[#B23A3A]" title={r.error ?? ''}>failed</span> : 'read'}
      <span className="block text-[11px] text-[#64748B]">{when(r.finished_at)}{r.commit_sha ? ` · ${r.commit_sha.slice(0, 8)}` : ''}{r.trigger === 'after-scan' ? ' · after scan' : ''}</span>
    </>
  );
}

export default function ApiFromCode() {
  const qc = useQueryClient();
  const { hasPermission } = usePermissions();
  const canRead = hasPermission('assets:asset_inventory:create');
  const q = useQuery({
    queryKey: KEY,
    queryFn: async () => (await apiClient.get('/api-security/code/repos')).data.repos as RepoRow[],
    refetchInterval: (query) => ((query.state.data as RepoRow[] | undefined)?.some((r) => r.read?.status === 'running') ? 5000 : false),
  });
  const [pickStr, setPick] = useUrlState<string>('api.code', '');
  const [msg, setMsg] = useState<string | null>(null);
  const start = useMutation({
    mutationFn: async ({ id, api }: { id: number; api?: number | null }) =>
      (await apiClient.post(`/api-security/code/repos/${id}/read`, api ? { api_asset_id: api } : {})).data as { already_running?: boolean },
    onSuccess: (r) => { setMsg(r.already_running ? 'This repository is already being read.' : 'Reading the repository: cloning and reading its code takes a minute or two.'); qc.invalidateQueries({ queryKey: KEY }); },
    onError: (e) => setMsg(errText(e)),
  });
  const allRows = q.data ?? [];
  const rows = allRows.filter((r) => r.url);   // an uploaded source has no link to download again, so its APIs cannot be read
  const hiddenUploads = allRows.length - rows.length;
  const remove = useMutation({
    mutationFn: (id: number) => apiClient.delete(`/assets/${id}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
    onError: (e) => setMsg(errText(e)),
  });
  const pick = Number(pickStr) || null;

  return (
    <div className="overflow-hidden rounded-[13px] border border-[#E2E5EC] bg-white" data-api-from-code>
      <div className="ix-head" style={{ margin: 0, padding: '10px 14px 9px' }}>
        <h2 className="m-0 text-[13px]">APIs from code</h2>
        <p className="m-0 mt-0.5 text-[11.5px] text-[#64748B]">These are the code repositories your team gave CAIVA to scan (a GitHub / GitLab link or an uploaded source, saved in Asset Inventory as a repository). CAIVA reads each one&apos;s code after its scan: the API addresses it creates, the APIs it calls, and API files it carries. An address no API file or gateway lists is a hidden (shadow) API. Nothing here was added from outside your own scans.</p>
      </div>
      {msg && <div className="border-t border-[#EEF1F4] px-4 py-2 text-[11.5px] text-[#475569]" data-code-msg>{msg}</div>}
      <div className="border-t border-[#EEF1F4] bg-[#F8FAFC] px-4 py-2 text-[11.5px] text-[#475569]" data-code-howto>
        Click a repository to see its API addresses. These show the doors the code builds; to <b>scan</b> them, the API needs its live address: add it in the API list (Find APIs) and link it here, then scan it there.
        {hiddenUploads > 0 && ` ${hiddenUploads} uploaded source${hiddenUploads === 1 ? ' is' : 's are'} not listed: an upload cannot be downloaded again to read.`}
      </div>
      {q.isLoading ? (
        <div className="flex items-center gap-2 px-4 py-8 text-[12.5px] text-[#64748B]"><Loader2 className="h-4 w-4 animate-spin" />Loading repositories…</div>
      ) : q.isError ? (
        <div className="px-4 py-8 text-[12.5px] text-[#B23A3A]">The repositories could not be loaded. Reload the page to try again.</div>
      ) : rows.length === 0 ? (
        <div className="flex flex-col items-center gap-1.5 px-4 py-10 text-center text-[12.5px] text-[#64748B]">
          <Code2 className="h-5 w-5 text-[#94A3B8]" />No repositories in the inventory yet. Scan a repository by its git URL (Vulnerabilities &gt; Scan) and it appears here.
        </div>
      ) : (
        <table className="w-full table-fixed border-collapse">
          <colgroup><col style={{ width: '28%' }} /><col style={{ width: '18%' }} /><col style={{ width: '9%' }} /><col style={{ width: '12%' }} /><col style={{ width: '10%' }} /><col style={{ width: '9%' }} /><col /></colgroup>
          <thead>
            <tr className="text-left text-[10.5px] uppercase tracking-[.04em]">
              <th className="ix-thead px-3 py-2">Repository</th><th className="ix-thead px-3 py-2">Last read</th>
              <th className="ix-thead px-3 py-2 text-right">Routes</th><th className="ix-thead px-3 py-2 text-right">Undocumented</th>
              <th className="ix-thead px-3 py-2 text-right">APIs called</th><th className="ix-thead px-3 py-2 text-right">API10</th>
              <th className="ix-thead px-3 py-2" />
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id} className="cursor-pointer border-b border-[#EEF1F4] hover:bg-[#F7FAFC]" onClick={() => setPick(String(r.id))} data-code-repo={r.id}>
                <td className={TD} style={{ overflowWrap: 'anywhere' }}>
                  <b className="font-semibold text-[#0F172A]">{r.name}</b>
                  <span className="block font-mono text-[11px] text-[#64748B]">{r.url ?? 'no git URL'}</span>
                </td>
                <td className={TD}><ReadState r={r.read} /></td>
                <td className={`${TD} text-right tabular-nums`}>{r.read?.routes ?? '—'}</td>
                <td className={`${TD} text-right tabular-nums`}>{r.read ? <span className={r.read.undocumented ? 'font-semibold text-[#B45309]' : ''}>{r.read.undocumented}</span> : '—'}</td>
                <td className={`${TD} text-right tabular-nums`}>{r.read?.outbound ?? '—'}</td>
                <td className={`${TD} text-right tabular-nums`}>{r.read ? <span className={r.read.unsafe_calls ? 'font-semibold text-[#B23A3A]' : ''}>{r.read.unsafe_calls}</span> : '—'}</td>
                <td className={`${TD} text-right`} onClick={(e) => e.stopPropagation()}>
                  {r.read?.status === 'failed' && (
                    <span className="mr-2 inline-flex flex-col items-end text-left text-[11px] text-[#B23A3A]">Can&apos;t download: the link is dead or the repo is private
                      {canRead && <button type="button" className="font-semibold text-[#B23A3A] hover:underline" disabled={remove.isPending}
                        onClick={() => { if (window.confirm(`Remove ${r.name} from CAIVA? It is deleted from Asset Inventory with its scan results. This cannot be undone.`)) remove.mutate(r.id); }}>Remove this repository</button>}</span>)}
                  {canRead && r.url && r.read?.status !== 'failed' && (
                    <button type="button" className={BTN} disabled={start.isPending || r.read?.status === 'running'} onClick={() => { setMsg(null); start.mutate({ id: r.id }); }}>
                      <RefreshCw className="h-3.5 w-3.5" />Read APIs from code
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {pick && <RepoPanel id={pick} canRead={canRead} onClose={() => setPick(null)} onRead={(api) => { setMsg(null); start.mutate({ id: pick, api }); }} reading={start.isPending} />}
    </div>
  );
}

function RepoPanel({ id, canRead, onClose, onRead, reading }: { id: number; canRead: boolean; onClose: () => void; onRead: (api: number | null) => void; reading: boolean }) {
  const d = useQuery({
    queryKey: [...KEY, id],
    queryFn: async () => (await apiClient.get(`/api-security/code/repos/${id}`)).data as RepoDetail,
    refetchInterval: (query) => ((query.state.data as RepoDetail | undefined)?.read?.status === 'running' ? 5000 : false),
  });
  const apis = useQuery({ queryKey: ['api-catalogue'], queryFn: async () => (await apiClient.get('/api-security/apis')).data.apis as { id: number; name: string; base_url: string }[] });
  const [onlyShadow, setOnlyShadow] = useState(false);
  const [linkTo, setLinkTo] = useState('');
  const r = d.data;
  const apiName = useMemo(() => Object.fromEntries((apis.data ?? []).map((a) => [a.id, a.name])), [apis.data]);
  const routes = (r?.routes ?? []).filter((x) => !onlyShadow || !x.documented);
  const busy = reading || r?.read?.status === 'running';

  return (
    <RightSlidePanel isOpen onClose={onClose} title={r?.name ?? 'Repository'} subtitle={r?.url ?? undefined} width="w-full max-w-4xl"
      footer={r && canRead && r.url ? (
        <div className="flex flex-wrap items-center justify-end gap-2">
          <label className="text-[11.5px] text-[#64748B]" htmlFor="code-link-api">This repository serves</label>
          <select id="code-link-api" className={SELECT} value={linkTo} onChange={(e) => setLinkTo(e.target.value)}>
            <option value="">(find the API by its spec or name)</option>
            {(apis.data ?? []).map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
          </select>
          <button type="button" className={BTN} disabled={busy} onClick={() => onRead(linkTo ? Number(linkTo) : null)}>
            {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}Read APIs from code
          </button>
        </div>) : undefined}>
      {d.isLoading || !r ? (
        <div className="flex items-center gap-2 py-6 text-[12.5px] text-[#64748B]"><Loader2 className="h-4 w-4 animate-spin" />Loading…</div>
      ) : !r.read ? (
        <p className="m-0 py-6 text-[12.5px] text-[#64748B]">This repository has not been read yet. Read it with the button below.</p>
      ) : (
        <div className="flex flex-col gap-4" data-code-detail={r.id}>
          {r.read.status === 'failed' && <p className="m-0 rounded-[8px] bg-[#FDECEC] px-3 py-2 text-[12px] text-[#B23A3A]">The last read failed: {r.read.error}{r.routes.length ? ' The result below is from the read before.' : ''}</p>}
          <dl className="grid grid-cols-[150px_1fr] gap-x-3 gap-y-1.5 text-[12.5px]">
            <dt className="text-[#64748B]">Read</dt><dd className="m-0"><ReadState r={r.read} /></dd>
            <dt className="text-[#64748B]">Frameworks</dt><dd className="m-0">{r.frameworks.join(', ') || 'none recognised'}{r.files_read != null ? ` · ${r.files_read} files read` : ''}{r.truncated ? ' · list cut at the limit' : ''}</dd>
            <dt className="text-[#64748B]">APIs it serves</dt>
            <dd className="m-0">{r.linked_apis.length ? r.linked_apis.map((a, i) => (
              <span key={a.id}>{i ? ', ' : ''}<Link href={`/assets/apis?api.pick=${a.id}`} className="font-semibold text-[#005B96] hover:underline">{a.name}</Link></span>
            )) : <span className="text-[#94A3B8]">none in the catalogue: pick one below, or upload its spec</span>}</dd>
          </dl>

          <section>
            <div className="mb-1.5 flex items-center justify-between">
              <h3 className="m-0 text-[12.5px]">Routes in code ({r.routes.length}, {r.routes.filter((x) => !x.documented).length} undocumented)</h3>
              <label className="flex items-center gap-1.5 text-[11.5px] text-[#475569]"><input type="checkbox" checked={onlyShadow} onChange={(e) => setOnlyShadow(e.target.checked)} />Only undocumented</label>
            </div>
            <div className="max-h-[360px] overflow-auto rounded-[10px] border border-[#E2E5EC]">
              <table className="w-full border-collapse text-[12px]" data-code-routes>
                <tbody>
                  {routes.length === 0 && <tr><td className="px-3 py-3 text-[#64748B]">{r.routes.length ? 'Every route is documented.' : 'No routes found in a framework we read.'}</td></tr>}
                  {routes.map((x, i) => (
                    <tr key={`${x.method}-${x.path}-${x.file}-${x.line}-${i}`} className={`border-b border-[#EEF1F4] ${x.documented ? '' : 'bg-[#FFFBEB]'}`} data-undocumented={!x.documented || undefined}>
                      <td className="w-20 px-3 py-1 font-mono text-[11px] font-semibold text-[#475569]">{x.method}</td>
                      <td className="px-3 py-1" style={{ overflowWrap: 'anywhere' }}>
                        <span className="font-mono text-[11.5px] text-[#0F172A]">{x.path}</span>{' '}
                        {x.documented ? <Badge tone="green">documented</Badge> : <Badge tone="amber">undocumented</Badge>}
                        <span className="block text-[11px] text-[#64748B]">
                          {x.framework} · {x.auth ? `auth: ${x.auth}` : 'no auth check visible'}{x.params.length ? ` · ${x.params.map((p) => `${p.name} (${p.in})`).join(', ')}` : ''}
                          {x.api_asset_id ? ` · ${apiName[x.api_asset_id] ?? `API ${x.api_asset_id}`}` : ''}
                        </span>
                      </td>
                      <td className="w-[34%] px-3 py-1 font-mono text-[11px] text-[#64748B]" style={{ overflowWrap: 'anywhere' }}>{x.file}:{x.line}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section>
            <h3 className="m-0 mb-1.5 text-[12.5px]">APIs it calls ({r.outbound.length})</h3>
            <div className="max-h-[300px] overflow-auto rounded-[10px] border border-[#E2E5EC]">
              <table className="w-full border-collapse text-[12px]" data-code-outbound>
                <tbody>
                  {r.outbound.length === 0 && <tr><td className="px-3 py-3 text-[#64748B]">No outbound API calls with a visible address.</td></tr>}
                  {r.outbound.map((o, i) => (
                    <tr key={`${o.file}-${o.line}-${i}`} className="border-b border-[#EEF1F4]">
                      <td className="px-3 py-1" style={{ overflowWrap: 'anywhere' }}>
                        <span className="font-mono text-[11.5px] text-[#0F172A]">{o.url ?? 'address from a variable'}</span>{' '}
                        {o.kind && <Badge tone="grey">{o.api_name ? `catalogue: ${o.api_name}` : o.kind}</Badge>}{' '}
                        {o.issues.map((s) => <span key={s} className="mr-1"><Badge tone={s === 'no-timeout' ? 'amber' : 'red'}>{ISSUE[s] ?? s}</Badge></span>)}
                        {o.secret_present && <Badge tone="red">{`secret in code (line ${o.secret_line})`}</Badge>}
                        <span className="block text-[11px] text-[#64748B]">{o.client}</span>
                      </td>
                      <td className="w-[34%] px-3 py-1 font-mono text-[11px] text-[#64748B]" style={{ overflowWrap: 'anywhere' }}>{o.file}:{o.line}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {r.unsafe.length > 0 && (
              <div className="mt-2 rounded-[10px] border border-[#F3C9C9] bg-[#FFF7F7] px-3 py-2 text-[12px]" data-code-unsafe>
                <b className="text-[#B23A3A]">TLS certificate check switched off ({r.unsafe.length})</b>
                <ul className="m-0 mt-1 list-none p-0">{r.unsafe.map((u, i) => <li key={i} className="font-mono text-[11px] text-[#475569]">{u.file}:{u.line} · {u.detail}</li>)}</ul>
              </div>
            )}
          </section>

          {r.specs.length > 0 && (
            <section>
              <h3 className="m-0 mb-1.5 text-[12.5px]">Spec files in the repository ({r.specs.length})</h3>
              <ul className="m-0 list-none rounded-[10px] border border-[#E2E5EC] p-0" data-code-specs>
                {r.specs.map((s) => (
                  <li key={s.file} className="border-b border-[#EEF1F4] px-3 py-1.5 text-[12px] last:border-b-0">
                    <span className="font-mono text-[11.5px] text-[#0F172A]">{s.file}</span>{' '}
                    {s.error ? <span className="text-[#B23A3A]">not readable: {s.error}</span>
                      : <span className="text-[#475569]">{s.format}, {s.operations.length} operations{s.catalogue ? ` · ${s.catalogue}` : ''}</span>}
                  </li>
                ))}
              </ul>
            </section>
          )}
          <p className="m-0 text-[11px] text-[#64748B]">Read statically: nothing in the repository is run. Routes built at run time are not seen. Secret values are never kept, only that one sits next to a call.</p>
        </div>
      )}
    </RightSlidePanel>
  );
}
