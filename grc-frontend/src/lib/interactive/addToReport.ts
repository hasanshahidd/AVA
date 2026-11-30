/**
 * "Add this view to a report" — turn a drill target (entity + filters) into a saved Report Builder
 * definition (dataset + filters), using the existing saved-report structures (POST /reporting/reports).
 *
 *   <Drill … actions={[addToReportItem('findings', { severity: 'critical' }, 'Critical findings')]} />
 *
 * Only what the Report Builder can really express is mapped; everything else comes back in `unsupported`
 * and is named in the saved report's title prompt, never dropped silently:
 *   - datasets exist for findings (`vulnerabilities`) and assets (`assets`) only;
 *   - a builder filter is one value per field (ops: eq, notempty, after, before), joined with AND, so a
 *     multi-value or excluded list (critical,high · !info) cannot be expressed.
 * Pure mapping in `reportSpecFor` (self-check: addToReport.selfcheck.mjs).
 */
export type ReportFilter = { col: string; op: string; value?: string | number | null };
export type ReportSpec = { dataset: string; filters: ReportFilter[]; asset_ids: number[]; unsupported: string[] };

const single = (v: string) => !v.includes(',') && !v.startsWith('!');
const dayAgo = (n: number, now: Date) => new Date(now.getTime() - n * 864e5).toISOString().slice(0, 10);

export function reportSpecFor(entity: string, filters: Record<string, string>, now: Date = new Date()): ReportSpec | null {
  const out: ReportSpec = { dataset: '', filters: [], asset_ids: [], unsupported: [] };
  const eq = (col: string, v: string, key: string) => { if (single(v)) out.filters.push({ col, op: 'eq', value: v }); else out.unsupported.push(`${key}=${v}`); };
  const assetIds = (v: string, key: string) => {
    const ids = v.split(',').map(Number);
    if (ids.every((n) => Number.isInteger(n) && n > 0)) out.asset_ids = ids; else out.unsupported.push(`${key}=${v}`);
  };
  if (entity === 'findings') {
    out.dataset = 'vulnerabilities';
    for (const [k, v] of Object.entries(filters)) {
      if (k === 'severity' || k === 'source') eq(k, v, k);
      else if (k === 'kev') out.filters.push({ col: 'kev_flag', op: 'eq', value: v === '1' ? 'true' : 'false' });
      else if (k === 'has_cve') out.filters.push({ col: 'cve_id', op: v === '1' ? 'notempty' : 'empty' });
      else if (k === 'asset') assetIds(v, k);
      else if (k === 'age') {
        // age in whole days since discovered_at: min..max -> discovered between (now - max) and (now - min)
        const [min, max] = v.split('..');
        if (min) out.filters.push({ col: 'discovered_at', op: 'before', value: dayAgo(Number(min) - 1, now) });
        if (max) out.filters.push({ col: 'discovered_at', op: 'after', value: dayAgo(Number(max) + 1, now) });
      } else out.unsupported.push(`${k}=${v}`);
    }
    return out;
  }
  if (entity === 'assets') {
    out.dataset = 'assets';
    for (const [k, v] of Object.entries(filters)) {
      if (k === 'criticality' || k === 'asset_type' || k === 'scan_mode') eq(k, v, k);
      else if (k === 'internet_facing') out.filters.push({ col: 'internet_facing', op: 'eq', value: v === '1' ? 'true' : 'false' });
      else if (k === 'id') assetIds(v, k);
      else out.unsupported.push(`${k}=${v}`);
    }
    return out;
  }
  return null;   // pentest runs / findings, advisories, agents, connectors, reports: no Report Builder dataset
}

const slugOf = (name: string) => name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 60) || 'view';

/** Save the view as a report definition; resolves to the Reports URL that opens it. */
export async function addViewToReport(entity: string, filters: Record<string, string>, name: string): Promise<{ href: string; unsupported: string[] }> {
  const spec = reportSpecFor(entity, filters);
  if (!spec) throw new Error(`The Report Builder has no dataset for ${entity}.`);
  const { default: apiClient } = await import('@/lib/api');
  const slug = `${slugOf(name)}-${Date.now().toString(36)}`;
  await apiClient.post('/reporting/reports', {
    slug, name, dataset: spec.dataset, is_shared: false,
    spec: { filters: spec.filters, logic: 'AND', asset_ids: spec.asset_ids },
  });
  return { href: `/reports?tab=saved&f.q=${encodeURIComponent(name)}`, unsupported: spec.unsupported };
}

/** A context-menu item for <Drill actions> / <TileMenu actions>. Disabled where the builder has no dataset. */
export function addToReportItem(entity: string, filters: Record<string, string>, name: string) {
  const spec = reportSpecFor(entity, filters);
  return {
    label: spec ? (spec.unsupported.length ? `Add this view to a report (without ${spec.unsupported.join(', ')})` : 'Add this view to a report') : 'Add to a report: no dataset for these records',
    disabled: !spec,
    onSelect: () => {
      void addViewToReport(entity, filters, name).then(
        (r) => { void import('./nav').then((m) => m.navigate(r.href)); },   // client-side: Back returns to the view it was added from
        (e) => { window.alert(`Could not save the report: ${e?.response?.data?.detail ?? e?.message ?? 'unknown error'}`); },
      );
    },
  };
}
