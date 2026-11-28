/**
 * advisories — security advisories (GET /advisories: uploaded documents + synced feeds).
 *
 * Filter keys: id · severity (incl. `none` = not rated) · status · source · region · origin (upload | sync) ·
 * year · cve · asset (an affected inventory asset id) · has_exposure (bool: at least one affected asset) ·
 * has_cves (bool) · checked (bool: a match has been run, i.e. asset_total_count > 0) · age (days since published,
 * else since ingested).
 * Status `open` is the default of every synced advisory and only means "not resolved / not ruled out": it does
 * NOT mean an asset is affected. `has_exposure` is the filter for that.
 * A row drills one level deeper into its affected assets (assets: id=<ids>) when it has any and the stored
 * count agrees with the applicability rows; otherwise the row opens the advisory page.
 */
import { loadAdvisories, type AdvisoryRow } from '../cData';
import { localEntity } from '../localEntity';
import { cap, day, Muted, Num, Sev, SEV_OPTIONS, SEV_RANK, Two, time, words } from './_cShared';
import type { Facet } from './types';

export const ADV_STATUS = [
  { value: 'open', label: 'Open' }, { value: 'pending', label: 'Pending review' },
  { value: 'resolved', label: 'Resolved' }, { value: 'not_applicable', label: 'Not applicable' },
];
export const ADV_AGE = [{ value: '..30', label: 'Published in the last 30 days' }, { value: '..90', label: 'Published in the last 90 days' }, { value: '..365', label: 'Published in the last year' }, { value: '366..', label: 'Published over a year ago' }];
export const ADV_FACETS: Facet[] = [
  { key: 'severity', label: 'Severity', type: 'enum', options: [...SEV_OPTIONS.filter((o) => o.value !== 'info'), { value: 'none', label: 'Not rated' }] },
  { key: 'status', label: 'Status', type: 'enum', options: ADV_STATUS },
  { key: 'source', label: 'Source', type: 'enum' },
  { key: 'region', label: 'Region', type: 'enum' },
  { key: 'origin', label: 'Origin', type: 'enum', options: [{ value: 'upload', label: 'Uploaded' }, { value: 'sync', label: 'Synced feed' }] },
  { key: 'year', label: 'Year', type: 'enum' },
  { key: 'age', label: 'Published', type: 'range', unit: 'days', options: ADV_AGE },
  { key: 'has_exposure', label: 'Has exposure', type: 'bool', trueLabel: 'Affects our assets', falseLabel: 'No affected asset' },
  { key: 'has_cves', label: 'Lists CVEs', type: 'bool', trueLabel: 'Lists CVEs', falseLabel: 'No CVE listed' },
  { key: 'checked', label: 'Matched against assets', type: 'bool', trueLabel: 'Matched against assets', falseLabel: 'Not yet matched against assets' },
  { key: 'cve', label: 'CVE', type: 'enum' },
  { key: 'asset', label: 'Affected asset', type: 'enum' },
  { key: 'id', label: 'Advisory', type: 'enum' },
];
export const ADV_GET = {
  fields: ['title', 'cve', 'source', 'product', 'external_id', 'summary'],
  text: (r: AdvisoryRow, f: string): unknown => (f === 'cve' ? r.cve_ids.join(' ') : f === 'product' ? r.products.join(' ') : (r as unknown as Record<string, unknown>)[f]),
  value: (r: AdvisoryRow, k: string): unknown => {
    const own: Record<string, unknown> = { cve: r.cve_ids.length ? r.cve_ids : null, asset: r.affected_asset_ids.length ? r.affected_asset_ids : null, has_exposure: r.asset_affected_count > 0, has_cves: r.cve_count > 0, age: r.age_days };
    return k in own ? own[k] : (r as unknown as Record<string, unknown>)[k];
  },
};
const statusLabel = (s: string) => ADV_STATUS.find((x) => x.value === s)?.label ?? cap(s);
const sevLabel = (s: string) => (s === 'none' ? 'Not rated' : cap(s));
/** Assets an advisory affects, as a drill target — only when the applicability rows explain the stored count. */
export const advisoryAssetsTarget = (r: Pick<AdvisoryRow, 'id' | 'title' | 'asset_affected_count' | 'affected_asset_ids'>) =>
  (r.asset_affected_count > 0 && r.affected_asset_ids.length === r.asset_affected_count
    ? { entity: 'assets', filters: { id: r.affected_asset_ids.join(',') }, title: `Assets affected by ${r.title}` } : null);

export default localEntity<AdvisoryRow>({
  key: 'advisories', label: 'advisory', plural: 'advisories', registerPath: '/advisories',
  load: loadAdvisories,
  facets: ADV_FACETS, get: ADV_GET,
  rowKey: (r) => r.id,
  rowHref: (r) => `/advisories/${r.id}`,
  rowDrill: (r) => advisoryAssetsTarget(r),
  defaultSort: '-published',
  sorts: {
    published: (a, b) => time(a.published_at || a.created_at) - time(b.published_at || b.created_at) || a.id - b.id,
    severity: (a, b) => (a.severity === 'none' ? -1 : SEV_RANK(a.severity)) - (b.severity === 'none' ? -1 : SEV_RANK(b.severity)) || a.id - b.id,
    title: (a, b) => a.title.localeCompare(b.title), cves: (a, b) => a.cve_count - b.cve_count, affected: (a, b) => a.asset_affected_count - b.asset_affected_count,
    status: (a, b) => a.status.localeCompare(b.status),
  },
  groupBys: [{ key: 'severity', label: 'Severity' }, { key: 'status', label: 'Status' }, { key: 'source', label: 'Source' }, { key: 'region', label: 'Region' }, { key: 'year', label: 'Year' }, { key: 'origin', label: 'Origin' }],
  groupLabel: (key, by) => (by === 'severity' ? sevLabel(key) : by === 'status' ? statusLabel(key) : by === 'origin' ? (key === 'sync' ? 'Synced feed' : 'Uploaded') : by === 'source' || by === 'region' ? key.toUpperCase() === key ? key : cap(key) : key),
  searchFields: [{ key: 'title', label: 'Title' }, { key: 'cve', label: 'CVE' }, { key: 'source', label: 'Source / vendor' }, { key: 'product', label: 'Product' }, { key: 'external_id', label: 'Advisory ID' }, { key: 'summary', label: 'Summary' }],
  title: (f) => ['Advisories', f.status && `Status: ${words(f.status, statusLabel)}`, f.severity && `Severity: ${words(f.severity, sevLabel)}`, f.source && `Source: ${f.source}`,
    f.region && `Region: ${f.region}`, f.origin && words(f.origin, (x) => (x === 'sync' ? 'Synced feed' : 'Uploaded')), f.year && `Year: ${f.year}`,
    f.age && (ADV_AGE.find((o) => o.value === f.age)?.label ?? `Published: ${f.age} days ago`),
    f.has_exposure && (f.has_exposure === '1' ? 'Affecting our assets' : 'No affected asset'), f.has_cves && (f.has_cves === '1' ? 'Listing CVEs' : 'No CVE listed'), f.checked && (f.checked === '1' ? 'Matched against assets' : 'Not yet matched against assets'),
    f.cve && f.cve.toUpperCase(), f.asset && `Affecting asset #${f.asset}`, f.id && `#${f.id}`].filter(Boolean).join(' · '),
  columns: [
    { key: 'title', label: 'Advisory', sort: 'title', text: (r) => r.title, render: (r, { q }) => <Two a={r.title} b={`${r.source} · ${r.region}${r.cve_ids.length ? ` · ${r.cve_ids.slice(0, 3).join(', ')}${r.cve_ids.length > 3 ? '…' : ''}` : ''}`} q={q} /> },
    { key: 'severity', label: 'Severity', width: 78, sort: 'severity', text: (r) => sevLabel(r.severity), render: (r) => <Sev s={r.severity} /> },
    { key: 'status', label: 'Status', width: 96, sort: 'status', text: (r) => statusLabel(r.status), render: (r) => <Muted>{statusLabel(r.status)}</Muted> },
    { key: 'cves', label: 'CVEs', width: 48, align: 'right', sort: 'cves', text: (r) => String(r.cve_count), render: (r) => <Num n={r.cve_count} /> },
    { key: 'affected', label: 'Assets affected', width: 96, align: 'right', sort: 'affected', text: (r) => String(r.asset_affected_count), render: (r) => <Num n={r.asset_affected_count} /> },
    { key: 'published', label: 'Published', width: 84, align: 'right', sort: 'published', text: (r) => day(r.published_at), render: (r) => <Muted>{day(r.published_at)}</Muted> },
  ],
});
