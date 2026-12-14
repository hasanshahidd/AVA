/**
 * Data loaders for the operational entities (pentest runs + findings, advisories, agents, connectors,
 * reports). Each returns the WHOLE small list once (shared 15 s cache); the entities and the page tiles
 * count from these same rows through `applyLocal`, which is what keeps tile = drawer = register.
 *
 * Count bases (read before wiring a number):
 * - pentest run "findings" = the run's findings as GET /pentest/runs/{id}/findings returns them: the
 *   classified, de-duplicated set (`counts.total`). The run list's `findings_count` is the RAW count
 *   before de-duplication (`counts.prior`) and is therefore NOT used for anything that drills.
 * - advisory "assets affected" = distinct assets with an applicability verdict `affected`
 *   (GET /advisories/affected-assets), the same rows the summary KPI counts.
 */
import apiClient from '@/lib/api';
import { cached } from './localEntity';
import { utc } from './tokens';

const days = (iso?: string | null) => { const d = utc(iso); return d ? Math.floor((Date.now() - d.getTime()) / 864e5) : null; };

// ── pentest ──────────────────────────────────────────────────────────────────────────────
export type PentestFindingRow = {
  key: string; run_id: number; run_name: string; finding_id: number; asset_id: number | null; host: string;
  lane: string | null; severity: string; title: string; cve_id: string | null; cvss: number | null; port: number | null;
  exploit_status: string; exploitable: boolean; armed: boolean; tool: string | null; source: string | null;
  category: string | null; kev: boolean; public_exploit: boolean; occurrences: number; exploited: boolean;
  /** run-level fields, so one page filter (stage, target…) narrows runs and findings alike */
  stage: string; target: string; launched: string; status: string; active: boolean; age_days: number | null;
};
export type PentestRunRow = {
  run_id: number; name: string; source: string; mode: string; phase: string; status: string; stage: string; lane: string | null;
  total_assets: number; assets_done: number; raw_findings: number; findings: number; exploitable: number; armed: number;
  exploited: number; critical: number; high: number; created_at: string | null; finished_at: string | null; age_days: number | null;
  active: boolean; assets: PentestRunAsset[]; fs: PentestFindingRow[];
};
export type PentestRunAsset = { run_id: number; asset_id: number | null; host: string; lane: string | null; scan_status: string; findings_count: number };

export const SCAN_STATE = (s?: string | null): 'scanned' | 'running' | 'failed' | 'other' => {
  const t = String(s || '').toLowerCase();
  if (['scanned', 'done', 'complete', 'completed'].includes(t)) return 'scanned';
  if (['error', 'failed', 'cancelled'].includes(t)) return 'failed';
  if (['scanning', 'running', 'queued', 'pending', 'in_progress'].includes(t)) return 'running';
  return 'other';
};
/** Same stage rule as the hub (pentest/page.tsx toStage). */
export function runStage(phase: string, status: string): string {
  if (status === 'failed' || status === 'cancelled') return 'failed';
  if (phase === 'done' || status === 'done') return 'done';
  if (phase === 'paused_gate' || status === 'paused_gate') return 'gate';
  if (phase === 'exploit') return 'exploit';
  if (phase === 'scan') return 'scanning';
  return 'planning';
}
const sev = (s?: string | null) => { const t = (s || '').toLowerCase(); return ['critical', 'high', 'medium', 'low'].find((x) => t.startsWith(x.slice(0, 3))) ?? 'info'; };

export const loadPentest = cached(async (): Promise<{ runs: PentestRunRow[]; findings: PentestFindingRow[]; assets: PentestRunAsset[] }> => {
  const list = ((await apiClient.get('/pentest/runs', { params: { limit: 50 } })).data ?? []) as any[];
  const per = await Promise.all(list.map(async (r) => {
    const [f, d, x] = await Promise.all([
      apiClient.get(`/pentest/runs/${r.run_id}/findings`).then((y) => y.data, () => null),
      apiClient.get(`/pentest/runs/${r.run_id}`).then((y) => y.data, () => null),
      // confirmed exploits are only fetched for runs that report any
      r.exploited_count > 0 ? apiClient.get(`/pentest/runs/${r.run_id}/exploits`).then((y) => y.data, () => null) : null,
    ]);
    return { f, d, x };
  }));
  const findings: PentestFindingRow[] = [];
  const assets: PentestRunAsset[] = [];
  const runs = list.map((r, i): PentestRunRow => {
    const name = r.primary_target || r.source || `Run ${r.run_id}`;
    const stage = runStage(r.phase, r.status), active = r.status === 'running' && r.phase !== 'done', age = days(r.created_at);
    // the exploits API sends finding_id as text ("1418"), the findings list as a number: compare as text
    const confirmed = new Set<string>(((per[i].x?.exploits ?? []) as any[]).filter((e) => e.confirmed).map((e) => String(e.finding_id)));
    const fs = ((per[i].f?.findings ?? []) as any[]).map((v): PentestFindingRow => ({
      key: `${r.run_id}:${v.finding_id}`, run_id: r.run_id, run_name: name, finding_id: v.finding_id, asset_id: v.asset_id ?? null,
      host: v.host || v.affected_host || v.external_target || '', lane: v.lane ?? null, severity: sev(v.severity), title: v.title ?? '(finding)',
      cve_id: v.cve_id ?? null, cvss: v.cvss ?? null, port: v.port ?? null, exploit_status: v.exploit_status || 'not-exploitable',
      exploitable: !!v.exploitable, armed: !!(v.exploitable && v.tool_available), tool: v.assigned_tool ?? null, source: v.source ?? null,
      category: v.category ?? null, kev: !!v.kev, public_exploit: !!v.public_exploit, occurrences: v.occurrences ?? 1, exploited: confirmed.has(String(v.finding_id)),
      stage, target: name, launched: r.source, status: r.status, active, age_days: age,
    }));
    findings.push(...fs);
    const as = ((per[i].d?.assets ?? []) as any[]).map((a): PentestRunAsset => ({ run_id: r.run_id, asset_id: a.asset_id ?? null, host: a.host || a.external_target || '', lane: a.lane ?? null, scan_status: SCAN_STATE(a.scan_status), findings_count: a.findings_count ?? 0 }));
    assets.push(...as);
    return {
      run_id: r.run_id, name, source: r.source, mode: r.mode, phase: r.phase, status: r.status, stage, lane: r.lane ?? null,
      total_assets: r.total_assets ?? 0, assets_done: r.assets_done ?? 0, raw_findings: r.findings_count ?? 0, findings: fs.length,
      exploitable: fs.filter((x) => x.exploitable).length, armed: fs.filter((x) => x.armed).length, exploited: fs.filter((x) => x.exploited).length,
      critical: fs.filter((x) => x.severity === 'critical').length, high: fs.filter((x) => x.severity === 'high').length,
      created_at: r.created_at ?? null, finished_at: r.finished_at ?? null, age_days: age, active, assets: as, fs,
    };
  });
  return { runs, findings, assets };
});

// ── advisories ───────────────────────────────────────────────────────────────────────────
export type AdvisoryRow = {
  id: number; external_id: string | null; title: string; summary: string | null; severity: string; status: string;
  source: string; region: string; origin: 'upload' | 'sync'; year: string; cve_count: number; cve_ids: string[]; products: string[];
  asset_affected_count: number; affected_asset_ids: number[]; checked: boolean; published_at: string | null; created_at: string | null; age_days: number | null;
};
/** Same wording as the advisories page: an uploaded advisory is labelled by its issuer code. */
export function advisorySource(a: { origin?: string | null; external_id?: string | null; source_name?: string | null }): string {
  if (a.origin === 'upload') {
    const ext = (a.external_id || '').trim();
    return ext.replace(/\d.*$/, '').replace(/[-_.:\s]+$/, '').trim() || ext || 'Uploaded document';
  }
  return a.source_name || 'Unknown source';
}
export function advisoryYear(a: { published_at?: string | null; created_at?: string | null }): string {
  const d = a.published_at || a.created_at;
  const y = d ? new Date(d).getFullYear() : NaN;
  return isNaN(y) ? 'Undated' : String(y);
}
export function toAdvisoryRows(list: any[], affected: any[]): AdvisoryRow[] {
  const byAdv = new Map<number, Set<number>>();
  for (const g of affected ?? []) for (const it of g.items ?? []) (byAdv.get(it.advisory_id) ?? byAdv.set(it.advisory_id, new Set()).get(it.advisory_id)!).add(g.asset_id);
  return (list ?? []).map((a): AdvisoryRow => ({
    id: a.id, external_id: a.external_id ?? null, title: a.title, summary: a.summary ?? null, severity: (a.severity || 'none').toLowerCase(), status: a.status,
    source: advisorySource(a), region: a.region || 'Other', origin: a.origin === 'sync' ? 'sync' : 'upload', year: advisoryYear(a),
    cve_count: a.cve_count ?? 0, cve_ids: a.cve_ids ?? [], products: a.products ?? [],
    asset_affected_count: a.asset_affected_count ?? 0, affected_asset_ids: Array.from(byAdv.get(a.id) ?? []), checked: (a.asset_total_count ?? 0) > 0,
    published_at: a.published_at ?? null, created_at: a.created_at ?? null, age_days: days(a.published_at || a.created_at),
  }));
}
export const loadAdvisories = cached(async (): Promise<AdvisoryRow[]> => {
  const [list, aff] = await Promise.all([apiClient.get('/advisories'), apiClient.get('/advisories/affected-assets').catch(() => ({ data: { assets: [] } }))]);
  return toAdvisoryRows(list.data?.advisories ?? [], aff.data?.assets ?? []);
});

// ── agents ───────────────────────────────────────────────────────────────────────────────
export type AgentRow = {
  id: number; agent_name: string; mode: string; hostname: string | null; ip_address: string | null; os_family: string | null;
  status: string; state: string; agent_version: string | null; asset_id: number | null; kind: string | null;
  last_heartbeat_at: string | null; last_result_at: string | null; enrolled_at: string | null; created_at: string | null;
  heartbeat_days: number | null; never_reported: boolean; outdated: boolean; enrolled: boolean; spawned_from_agent_id: number | null;
  /** agent-library card this agent belongs to: the software key ("postgresql", "chrome") or the OS ("windows", "linux", "macos") */
  library: string; installed: boolean;
};
/** Library card of an agent row: `sw:<key>` software agents by key, OS agents by OS family (darwin = macos). */
export function agentLibraryKey(a: { mode?: string | null; os_family?: string | null }): string {
  const m = a.mode ?? '';
  if (m.startsWith('sw:')) return m.slice(3);
  const os = (a.os_family ?? '').toLowerCase();
  return os === 'darwin' ? 'macos' : os || 'none';
}
const STALE_MS = 5 * 60 * 1000;   // same threshold as the agents page
/** Effective state: an `active` agent with no heartbeat for 5 minutes shows as stale (the page's rule). */
export function agentState(a: { status: string; last_heartbeat_at?: string | null }): string {
  if (a.status !== 'active') return a.status;
  const d = utc(a.last_heartbeat_at);
  if (!d) return 'pending';
  return Date.now() - d.getTime() > STALE_MS ? 'stale' : 'active';
}
const verKey = (v?: string | null) => (v || '').replace(/^v/i, '').split(/[.-]/).map((x) => parseInt(x, 10) || 0);
const verLt = (a: number[], b: number[]) => { for (let i = 0; i < Math.max(a.length, b.length); i++) { const d = (a[i] ?? 0) - (b[i] ?? 0); if (d) return d < 0; } return false; };
export function toAgentRows(items: any[]): AgentRow[] {
  // "outdated" = older than the newest version seen in this fleet (there is no published-latest endpoint).
  const newest = (items ?? []).map((a) => verKey(a.agent_version)).reduce((m, v) => (verLt(m, v) ? v : m), [0]);
  return (items ?? []).map((a): AgentRow => ({
    id: a.id, agent_name: a.agent_name, mode: a.mode ?? '', hostname: a.hostname ?? null, ip_address: a.ip_address ?? null, os_family: a.os_family ?? null,
    status: a.status, state: agentState(a), agent_version: a.agent_version ?? null, asset_id: a.asset_id ?? null, kind: a.kind ?? null,
    last_heartbeat_at: a.last_heartbeat_at ?? null, last_result_at: a.last_result_at ?? null, enrolled_at: a.enrolled_at ?? null, created_at: a.created_at ?? null,
    heartbeat_days: days(a.last_heartbeat_at), never_reported: !a.last_result_at, outdated: !!a.agent_version && verLt(verKey(a.agent_version), newest),
    enrolled: !!a.enrolled_at, spawned_from_agent_id: a.spawned_from_agent_id ?? null,
    library: agentLibraryKey(a), installed: !!a.enrolled_at && a.status !== 'revoked' && a.kind !== 'fleet',
  }));
}
export const loadAgents = cached(async (): Promise<AgentRow[]> => toAgentRows((await apiClient.get('/agents')).data?.items ?? []));

// ── connectors ───────────────────────────────────────────────────────────────────────────
export type ConnectorEntRow = {
  key: string; kind: 'connector' | 'scanner' | 'cloud'; id: number; provider: string; provider_label: string; category: string;
  name: string; status: string; health: 'healthy' | 'failing' | 'never_synced' | 'inactive'; is_active: boolean;
  last_sync_at: string | null; last_sync_status: string | null; failures: number; sync_days: number | null; console_url: string | null;
  /** what the last sync imported, in words (from last_sync_stats); empty when nothing is recorded */
  imported: string;
  /** scanner connections: the findings and inventory assets it imported (GET /integrations/analytics/connection-stats) */
  imported_findings: number | null; imported_asset_ids: number[];
};
const health = (active: boolean, status: string, lastAt: string | null, lastStatus: string | null, failures: number): ConnectorEntRow['health'] => {
  if (!active) return 'inactive';
  if (failures > 0 || /fail|error/i.test(lastStatus || '') || /error|fail|disconnect/i.test(status || '')) return 'failing';
  return lastAt ? 'healthy' : 'never_synced';
};
/** "1 new finding · 12 updated findings · 1 updated asset" from a last_sync_stats object (scalar counters only, zeros skipped). */
export function syncStatsText(stats: unknown): string {
  if (!stats || typeof stats !== 'object') return '';
  return Object.entries(stats as Record<string, unknown>).filter(([, v]) => typeof v === 'number' && v > 0)
    .map(([k, v]) => { const [what, how] = k.split('_'); return `${v} ${how ?? ''} ${what.replace(/s$/, '').replace('vuln', 'finding')}${v === 1 ? '' : 's'}`.replace(/\s+/g, ' ').trim(); }).join(' · ');
}
export function toConnectorRows(conn: any[], scanners: any[], cloud: any[], providers: any[] = []): ConnectorEntRow[] {
  const label = (p: string) => providers.find((x) => x.provider === p)?.label ?? p.replace(/_/g, ' ');
  return [
    ...(conn ?? []).map((c): ConnectorEntRow => ({
      key: `connector:${c.id}`, kind: 'connector', id: c.id, provider: c.provider, provider_label: label(c.provider), category: c.category || 'other',
      name: c.connection_name, status: c.status || 'unknown', is_active: c.is_active !== false, last_sync_at: c.last_sync_at ?? null, last_sync_status: c.last_sync_status ?? null,
      failures: c.consecutive_failures ?? 0, sync_days: days(c.last_sync_at), console_url: c.console_url ?? null, imported: syncStatsText(c.last_sync_stats), imported_findings: null, imported_asset_ids: [],
      health: health(c.is_active !== false, c.status, c.last_sync_at, c.last_sync_status, c.consecutive_failures ?? 0),
    })),
    ...(scanners ?? []).map((c): ConnectorEntRow => ({
      key: `scanner:${c.id}`, kind: 'scanner', id: c.id, provider: c.integration_type, provider_label: label(c.integration_type), category: 'scanner',
      name: c.connection_name, status: c.status || 'unknown', is_active: c.is_active !== false, last_sync_at: c.last_sync_at ?? null, last_sync_status: c.last_sync_status ?? null,
      failures: c.consecutive_failures ?? 0, sync_days: days(c.last_sync_at), console_url: c.console_url ?? null, imported: syncStatsText(c.last_sync_stats), imported_findings: null, imported_asset_ids: [],
      health: health(c.is_active !== false, c.status, c.last_sync_at, c.last_sync_status, c.consecutive_failures ?? 0),
    })),
    ...(cloud ?? []).map((c): ConnectorEntRow => ({
      key: `cloud:${c.id}`, kind: 'cloud', id: c.id, provider: c.provider, provider_label: label(c.provider), category: 'cloud',
      name: c.display_name || c.name || `${c.provider} connector`, status: c.status || c.health_status || 'unknown', is_active: c.is_active !== false && c.enabled !== false,
      last_sync_at: c.last_sync_at ?? null, last_sync_status: c.last_sync_status ?? null, failures: c.consecutive_failures ?? 0, sync_days: days(c.last_sync_at), console_url: null, imported: syncStatsText(c.last_sync_stats), imported_findings: null, imported_asset_ids: [],
      health: health(c.is_active !== false && c.enabled !== false, c.status || c.health_status, c.last_sync_at, c.last_sync_status, c.consecutive_failures ?? 0),
    })),
  ];
}
const arr = (p: Promise<any>, pick: (d: any) => any[]) => p.then((r) => pick(r.data) ?? [], () => []);
export const loadConnectors = cached(async (): Promise<ConnectorEntRow[]> => {
  const [conn, scanners, cloud, prov] = await Promise.all([
    arr(apiClient.get('/connectors'), (d) => d?.items),
    arr(apiClient.get('/integrations/connections', { params: { scanners_only: true } }), (d) => d?.connections ?? d?.items ?? d),
    arr(apiClient.get('/cloud-connectors'), (d) => (Array.isArray(d) ? d : d?.items)),
    arr(apiClient.get('/connectors/providers'), (d) => d?.providers),
  ]);
  const stats = await arr(apiClient.get('/integrations/analytics/connection-stats'), (d) => (Array.isArray(d) ? d : []));
  return toConnectorRows(conn, scanners, cloud, prov).map((r) => {
    const st = r.kind === 'scanner' ? stats.find((x: any) => x.connection_id === r.id) : null;
    return st ? { ...r, imported_findings: st.total_vulns ?? 0, imported_asset_ids: (st.asset_ids ?? []) as number[] } : r;
  });
});

// ── reports ──────────────────────────────────────────────────────────────────────────────
export type ReportRow = {
  key: string; kind: 'saved' | 'scheduled'; name: string; dataset: string; slug: string | null; schedule_id: number | null;
  shared: boolean; mine: boolean; frequency: string | null; format: string | null; active: boolean | null; last_status: string | null;
  recipients: number; filters: number; updated_at: string | null; next_run: string | null;
};
export function toReportRows(saved: any[], schedules: any[]): ReportRow[] {
  return [
    ...(saved ?? []).map((r): ReportRow => ({
      key: `saved:${r.slug}`, kind: 'saved', name: r.name, dataset: r.dataset, slug: r.slug, schedule_id: null, shared: !!r.is_shared, mine: !!r.is_mine,
      frequency: null, format: null, active: null, last_status: null, recipients: 0, filters: (r.spec?.filters ?? []).length, updated_at: r.updated_at ?? null, next_run: null,
    })),
    ...(schedules ?? []).map((s): ReportRow => ({
      key: `scheduled:${s.id}`, kind: 'scheduled', name: s.name, dataset: s.dataset || 'saved report', slug: s.saved_report_slug ?? null, schedule_id: s.id, shared: false, mine: !!s.is_mine,
      frequency: s.frequency, format: s.format, active: !!s.active, last_status: s.last_status ?? 'never', recipients: (s.recipients ?? []).length, filters: (s.filters ?? []).length,
      updated_at: s.updated_at ?? null, next_run: s.next_run ?? null,
    })),
  ];
}
export const loadReports = cached(async (): Promise<ReportRow[]> => {
  const [saved, sched] = await Promise.all([arr(apiClient.get('/reporting/reports'), (d) => d?.reports), arr(apiClient.get('/report-schedules'), (d) => d?.schedules)]);
  return toReportRows(saved, sched);
});
