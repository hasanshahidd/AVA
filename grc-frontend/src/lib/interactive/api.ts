/**
 * API calls owned by the interactive kit (never add these to src/lib/api.ts).
 * Findings: list + summary on the DASHBOARD basis (distinct=true) so totals equal the tile numbers.
 */
import apiClient from '@/lib/api';
import { dec, type Filters } from './filters';
import { rememberName } from './names';
import type { FetchOpts, GroupCount, Page } from './entities/types';

/* ---------------- findings ---------------- */
export type FindingRow = {
  id: number; vuln_id?: string | null; title: string; severity?: string | null; status?: string | null;
  cve_id?: string | null; cvss_score?: number | null; epss_score?: number | null; kev_flag?: boolean | null;
  discovered_at?: string | null; due_date?: string | null; source?: string | null;
  linked_assets?: string[]; internet_exposed?: boolean; affected_host?: string | null;
  public_exploit_count?: number | null; exploitdb_count?: number | null; composite_priority?: number | null;
  assignee_name?: string | null; assigned_departments?: string[];
};
export type FindingCounts = {
  total: number; open: number; resolved: number;
  by_severity: Record<string, number>; age_by_severity: Record<string, Record<string, number>>;
  by_age?: Record<string, number>;
  internet_exposed: number; kev: number; public_exploit: number; with_cve: number; high_epss: number; intel_checked: number;
  crit_high_asset_ids?: number[];   // the hosts carrying the critical/high findings (exec summary)
  by_source: { source: string; open: number }[];
  top_assets?: ({ asset_id: number; name: string; internet_facing: boolean; open: number } & Record<string, number | string | boolean>)[];
};
export type FindingFlow = {
  start_at: string; end_at: string; added: number; resolved: number; mttr_days: number | null;
  days: { date: string; added: number; resolved: number }[];
};
/** Opened vs resolved per day under the same filters as the list (each bar = the total of its drill). */
export async function findingsFlow(f: Filters, days = 90): Promise<FindingFlow> {
  return (await apiClient.get('/vuln-management/vulnerabilities/flow', { params: { ...findingsParams(f), distinct: true, days } })).data;
}

/** Filters (+ search) -> query params of GET /vuln-management/vulnerabilities[/summary]. */
export function findingsParams(f: Filters, o: { q?: string; matchOn?: string[] } = {}): Record<string, unknown> {
  // raw=1: count stored rows instead of distinct findings (the trend's "resolved" series, the AI-pentest lens)
  // ...but never with nothing else to narrow it: the unfiltered stored-rows list skips the finding basis and would
  // include advisory template rows. An unfiltered "records" query therefore falls back to distinct findings.
  const narrowed = Object.keys(f).some((k) => k !== 'raw' && !!f[k]);
  const p: Record<string, unknown> = { distinct: !(f.raw === '1' && narrowed) };
  for (const k of ['first', 'resolved', 'changed'] as const) {
    if (!f[k]) continue;
    const [from, to] = f[k].includes('..') ? f[k].split('..') : [f[k], f[k]];   // one date = that day
    if (from) p[`${k}_from`] = from;
    if (to) p[`${k}_to`] = to;
  }
  for (const k of ['department', 'cve', 'family', 'priority', 'scope', 'ids'] as const) if (f[k]) p[k] = f[k];
  // run / owner facets: a scan run, an uploaded report, a reachability bucket, the assignee, the EPSS band
  for (const k of ['first_scan', 'last_scan', 'report', 'reach', 'assignee', 'epss_band'] as const) if (f[k]) p[k] = f[k];
  for (const k of ['severity', 'assessment', 'source', 'asset'] as const) if (f[k]) p[k] = f[k];
  const age = dec.range(f.age);
  if (age?.min != null) p.age_min = age.min;
  if (age?.max != null) p.age_max = age.max;
  const epss = dec.range(f.epss);
  if (epss?.min != null) p.epss_min = epss.min;
  for (const k of ['kev', 'has_cve', 'has_exploit', 'internet_facing', 'overdue', 'exception', 'ai_pentest', 'analysable', 'mitigated', 'has_patch', 'enriched'] as const) {
    const b = dec.bool(f[k]);
    if (b != null) p[k] = b;
  }
  if (f.status) p.status_filter = f.status;
  else if (f.state === 'closed') p.closed_only = true;
  else if (f.state === 'all') p.include_closed = true;
  const q = (o.q ?? f.q ?? '').trim();
  const matchOn = o.matchOn ?? dec.list(f.match);
  if (q) { p.search = q; if (matchOn.length) p.search_in = matchOn.join(','); }
  return p;
}

/** `extra` = further list params the facets do not cover (e.g. { ctem_scope_id }). */
export async function listFindings(f: Filters, o: FetchOpts, extra: Record<string, unknown> = {}): Promise<Page<FindingRow>> {
  const r = await apiClient.get('/vuln-management/vulnerabilities', {
    params: { ...extra, ...findingsParams(f, o), skip: o.skip, limit: o.limit, ...(o.sort ? { sort: o.sort } : {}) },
  });
  const rows = (r.data ?? []) as FindingRow[];
  const total = Number(r.headers?.['x-total-count']);
  return { rows, total: Number.isFinite(total) ? total : rows.length };
}

export async function findingsSummary(f: Filters, groupBy?: string, o: { q?: string; matchOn?: string[] } = {}) {
  const r = await apiClient.get('/vuln-management/vulnerabilities/summary', {
    params: { ...findingsParams(f, o), ...(groupBy ? { group_by: groupBy } : {}) },
  });
  const data = r.data as { total: number; findings: FindingCounts; groups?: GroupCount[] };
  // remember the names this payload carries, for chips and drawer titles (names.ts)
  for (const a of data.findings?.top_assets ?? []) rememberName('asset', a.asset_id, a.name);
  if (groupBy === 'asset' || groupBy === 'department' || groupBy === 'assignee') for (const g of data.groups ?? []) rememberName(groupBy, g.key, g.label);
  return data;
}

type PendingTotal = { params: Record<string, unknown>; qs: string; resolve: (v: { total: number }) => void; reject: (e: unknown) => void };
const TOTALS_WAIT_MS = 25;      // one render wave
const TOTALS_URL_MAX = 6000;    // chars of q=... per request, well under the server's request-line limit
const TOTALS_MAX = 200;         // the server's per-call cap
let totalsQueue: PendingTotal[] = [];

/** Only the total behind the filters (= findingsSummary(f).total, without the tile breakdowns). The calls made in
 *  one render wave go to the server as ONE /summary/totals request (a page proves ~45 numbers at once); a lone call,
 *  or one too long for a shared URL, keeps the single /summary?total_only=true request. */
export function findingsTotal(f: Filters): Promise<{ total: number }> {
  const params = findingsParams(f);
  const qs = new URLSearchParams(Object.entries(params).map(([k, v]) => [k, String(v)])).toString();
  return new Promise((resolve, reject) => {
    totalsQueue.push({ params, qs, resolve, reject });
    if (totalsQueue.length === 1) setTimeout(flushTotals, TOTALS_WAIT_MS);
  });
}

function flushTotals() {
  const all = totalsQueue;
  totalsQueue = [];
  const chunks: PendingTotal[][] = [];
  let cur: PendingTotal[] = [], len = 0;
  for (const p of all) {
    const n = encodeURIComponent(p.qs).length + 3;
    if (cur.length && (len + n > TOTALS_URL_MAX || cur.length >= TOTALS_MAX)) { chunks.push(cur); cur = []; len = 0; }
    cur.push(p); len += n;
  }
  if (cur.length) chunks.push(cur);
  for (const chunk of chunks) {
    if (chunk.length === 1) {
      const [p] = chunk;
      apiClient.get('/vuln-management/vulnerabilities/summary', { params: { ...p.params, total_only: true } })
        .then((r) => p.resolve(r.data), p.reject);
      continue;
    }
    apiClient.get(`/vuln-management/vulnerabilities/summary/totals?${chunk.map((p) => `q=${encodeURIComponent(p.qs)}`).join('&')}`)
      .then((r) => chunk.forEach((p, i) => {
        const t = r.data?.totals?.[i];
        if (typeof t === 'number') p.resolve({ total: t });
        else p.reject(new Error('invalid finding filters'));
      }), (e) => chunk.forEach((p) => p.reject(e)));
  }
}

/** Distinct findings first seen / last seen by each of the newest scan runs (same rule as the first_scan / last_scan filters). */
export async function scanRunCounts(limit = 100): Promise<Record<string, { first: number; last: number }>> {
  return (await apiClient.get('/vuln-management/vulnerabilities/scan-run-counts', { params: { limit } })).data?.runs ?? {};
}

/* ---------------- saved views ---------------- */
export type SavedView = {
  id: number; scope: string; name: string; payload: Record<string, unknown>; is_shared: boolean; is_mine: boolean;
  created_at?: string | null; updated_at?: string | null;
};
export const savedViewsApi = {
  list: async (scope: string) => (await apiClient.get('/ui/saved-views', { params: { scope } })).data as SavedView[],
  create: async (body: { scope: string; name: string; payload: Record<string, unknown>; is_shared?: boolean }) =>
    (await apiClient.post('/ui/saved-views', body)).data as SavedView,
  update: async (id: number, body: Partial<Pick<SavedView, 'name' | 'payload' | 'is_shared'>>) =>
    (await apiClient.put(`/ui/saved-views/${id}`, body)).data as SavedView,
  remove: async (id: number) => (await apiClient.delete(`/ui/saved-views/${id}`)).data as { deleted: number },
};
