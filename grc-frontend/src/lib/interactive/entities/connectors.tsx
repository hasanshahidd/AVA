/**
 * connectors — every configured connection on the Connectors page, from its three stores:
 * GET /connectors (ticketing, CMDB, identity…), GET /integrations/connections?scanners_only=true
 * (vulnerability scanners) and GET /cloud-connectors (cloud accounts).
 *
 * Filter keys: category · provider · kind (connector | scanner | cloud) · status (as stored) ·
 * health (healthy | failing | never_synced | inactive) · sync (days since the last sync).
 * A scanner row opens that connection's sync runs (Scanner Connections, ?r.conn=<id>); the row's second line
 * says what the last sync imported, where the connection records it.
 * health: inactive when switched off; failing on any consecutive failure or a failed / errored last sync or
 * status; never_synced when active with no sync yet; otherwise healthy.
 */
import { loadConnectors, type ConnectorEntRow } from '../cData';
import { localEntity } from '../localEntity';
import { cap, Muted, Two, ago, time, words } from './_cShared';
import { Drill } from '@/components/interactive/Drill';
import type { Facet } from './types';

export const CONN_HEALTH = [
  { value: 'healthy', label: 'Healthy', color: '#16A34A' }, { value: 'failing', label: 'Failing', color: '#DC2626' },
  { value: 'never_synced', label: 'Never synced', color: '#D97706' }, { value: 'inactive', label: 'Switched off', color: '#94A3B8' },
];
export const CONN_FACETS: Facet[] = [
  { key: 'health', label: 'Health', type: 'enum', options: CONN_HEALTH },
  { key: 'category', label: 'Category', type: 'enum' },
  { key: 'provider', label: 'Provider', type: 'enum' },
  { key: 'kind', label: 'Kind', type: 'enum', options: [{ value: 'connector', label: 'Connector' }, { value: 'scanner', label: 'Scanner' }, { value: 'cloud', label: 'Cloud account' }] },
  { key: 'status', label: 'Status', type: 'enum' },
  { key: 'sync', label: 'Last sync', type: 'range', unit: 'days', options: [{ value: '..1', label: 'Synced in the last day' }, { value: '..7', label: 'Synced in the last 7 days' }, { value: '8..', label: 'Not synced for over 7 days' }] },
];
export const CONN_GET = {
  fields: ['name', 'provider', 'provider_label', 'category', 'console_url'],
  text: (r: ConnectorEntRow, f: string): unknown => (r as unknown as Record<string, unknown>)[f],
  value: (r: ConnectorEntRow, k: string): unknown => (k === 'sync' ? r.sync_days : (r as unknown as Record<string, unknown>)[k]),
};
export const healthLabel = (h: string) => CONN_HEALTH.find((x) => x.value === h)?.label ?? cap(h);

export default localEntity<ConnectorEntRow>({
  key: 'connectors', label: 'connection', plural: 'connections', registerPath: '/admin/connectors',
  load: loadConnectors,
  facets: CONN_FACETS, get: CONN_GET,
  rowKey: (r) => r.key,
  rowHref: (r) => (r.kind === 'scanner' ? `/integrations/connections?r.conn=${r.id}` : `/admin/connectors?f.provider=${encodeURIComponent(r.provider)}`),
  defaultSort: 'name',
  sorts: {
    name: (a, b) => a.name.localeCompare(b.name), provider: (a, b) => a.provider_label.localeCompare(b.provider_label),
    health: (a, b) => a.health.localeCompare(b.health), sync: (a, b) => time(a.last_sync_at) - time(b.last_sync_at),
  },
  groupBys: [{ key: 'health', label: 'Health' }, { key: 'category', label: 'Category' }, { key: 'provider', label: 'Provider' }, { key: 'kind', label: 'Kind' }],
  groupLabel: (key, by) => (by === 'health' ? healthLabel(key) : cap(key)),
  searchFields: [{ key: 'name', label: 'Connection name' }, { key: 'provider_label', label: 'Provider' }, { key: 'category', label: 'Category' }, { key: 'console_url', label: 'Console URL' }],
  title: (f) => ['Connections', f.health && `Health: ${words(f.health, healthLabel)}`, f.category && `Category: ${words(f.category)}`, f.provider && `Provider: ${words(f.provider)}`,
    f.kind && `Kind: ${words(f.kind)}`, f.status && `Status: ${words(f.status)}`, f.sync && (CONN_FACETS[5].options?.find((o) => o.value === f.sync)?.label ?? `Last sync: ${f.sync} days ago`)].filter(Boolean).join(' · '),
  columns: [
    { key: 'name', label: 'Connection', sort: 'name', text: (r) => r.name, render: (r, { q }) => <Two a={r.name} b={`${cap(r.provider_label)} · ${cap(r.category)}${r.imported ? ` · last sync: ${r.imported}` : ''}`} q={q} /> },
    {
      key: 'imported', label: 'Imported', width: 150, text: (r) => (r.imported_findings == null ? '' : `${r.imported_findings} findings, ${r.imported_asset_ids.length} assets`),
      render: (r) => (r.imported_findings == null ? <span className="text-[#94A3B8]">—</span> : (
        <span className="flex flex-wrap gap-x-2 text-[11px]">
          <Drill as="span" entity="scannerFindings" scope="none" filters={{ connection: String(r.id) }} count={r.imported_findings} label={`Scanner findings imported by ${r.name}`} title={`Scanner findings imported by ${r.name}`} variant="text" className="cursor-pointer text-[#005B96] hover:underline">{r.imported_findings} findings</Drill>
          <Drill as="span" entity="assets" scope="none" filters={{ id: r.imported_asset_ids.length ? r.imported_asset_ids.join(',') : '0' }} count={r.imported_asset_ids.length} label={`Assets that carry findings imported by ${r.name}`} title={`Assets with findings imported by ${r.name}`} variant="text" className="cursor-pointer text-[#005B96] hover:underline">{r.imported_asset_ids.length} assets</Drill>
        </span>
      )),
    },
    { key: 'health', label: 'Health', width: 96, sort: 'health', text: (r) => healthLabel(r.health), render: (r) => <span className="font-semibold" style={{ color: CONN_HEALTH.find((x) => x.value === r.health)?.color }}>{healthLabel(r.health)}</span> },
    { key: 'status', label: 'Status', width: 90, text: (r) => r.status, render: (r) => <Muted>{cap(r.status)}</Muted> },
    { key: 'last', label: 'Last sync result', width: 104, text: (r) => r.last_sync_status ?? '', render: (r) => <Muted>{r.last_sync_status ? cap(r.last_sync_status) : '—'}</Muted> },
    { key: 'sync', label: 'Last sync', width: 80, align: 'right', sort: 'sync', text: (r) => r.last_sync_at ?? '', render: (r) => <Muted>{ago(r.last_sync_at)}</Muted> },
  ],
});
