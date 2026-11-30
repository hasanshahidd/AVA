/**
 * reports — saved reports (GET /reporting/reports) and scheduled, emailed reports (GET /report-schedules).
 *
 * Filter keys: kind (saved | scheduled) · dataset · frequency · format · last_status (sent | error | never) ·
 * shared · mine · active (bools).
 * A row opens the Reports page on the matching tab with that report selected by search.
 */
import { loadReports, type ReportRow } from '../cData';
import { localEntity } from '../localEntity';
import { cap, day, Muted, Two, time, words } from './_cShared';
import type { Facet } from './types';

export const REPORT_FACETS: Facet[] = [
  { key: 'kind', label: 'Kind', type: 'enum', options: [{ value: 'saved', label: 'Saved report' }, { value: 'scheduled', label: 'Scheduled report' }] },
  { key: 'dataset', label: 'Dataset', type: 'enum' },
  { key: 'frequency', label: 'Frequency', type: 'enum', options: [{ value: 'daily', label: 'Daily' }, { value: 'weekly', label: 'Weekly' }, { value: 'monthly', label: 'Monthly' }] },
  { key: 'format', label: 'Format', type: 'enum', options: [{ value: 'csv', label: 'CSV' }, { value: 'xlsx', label: 'Excel' }, { value: 'pdf', label: 'PDF' }] },
  { key: 'last_status', label: 'Last run', type: 'enum', options: [{ value: 'sent', label: 'Sent' }, { value: 'error', label: 'Failed' }, { value: 'never', label: 'Never run' }] },
  { key: 'shared', label: 'Shared', type: 'bool', trueLabel: 'Shared with the workspace', falseLabel: 'Private' },
  { key: 'mine', label: 'Mine', type: 'bool', trueLabel: 'Created by me', falseLabel: 'Created by someone else' },
  { key: 'active', label: 'Active', type: 'bool', trueLabel: 'Active schedule', falseLabel: 'Paused schedule' },
];
export const REPORT_GET = {
  fields: ['name', 'dataset', 'slug'],
  text: (r: ReportRow, f: string): unknown => (r as unknown as Record<string, unknown>)[f],
  value: (r: ReportRow, k: string): unknown => (r as unknown as Record<string, unknown>)[k],
};

export default localEntity<ReportRow>({
  key: 'reports', label: 'report', plural: 'reports', registerPath: '/reports',
  load: loadReports,
  facets: REPORT_FACETS, get: REPORT_GET,
  rowKey: (r) => r.key,
  rowHref: (r) => `/reports?tab=${r.kind === 'saved' ? 'saved' : 'scheduled'}&f.q=${encodeURIComponent(r.name)}`,
  defaultSort: '-updated',
  sorts: { updated: (a, b) => time(a.updated_at) - time(b.updated_at), name: (a, b) => a.name.localeCompare(b.name), dataset: (a, b) => a.dataset.localeCompare(b.dataset) },
  groupBys: [{ key: 'kind', label: 'Kind' }, { key: 'dataset', label: 'Dataset' }, { key: 'frequency', label: 'Frequency' }, { key: 'last_status', label: 'Last run' }],
  searchFields: [{ key: 'name', label: 'Name' }, { key: 'dataset', label: 'Dataset' }],
  title: (f) => ['Reports', f.kind && words(f.kind, (x) => (x === 'saved' ? 'Saved' : 'Scheduled')), f.dataset && `Dataset: ${words(f.dataset)}`, f.frequency && `Frequency: ${words(f.frequency)}`,
    f.format && `Format: ${f.format.toUpperCase()}`, f.last_status && `Last run: ${words(f.last_status)}`, f.shared && (f.shared === '1' ? 'Shared' : 'Private'),
    f.mine && (f.mine === '1' ? 'Created by me' : 'Created by others'), f.active && (f.active === '1' ? 'Active' : 'Paused')].filter(Boolean).join(' · '),
  columns: [
    { key: 'name', label: 'Report', sort: 'name', text: (r) => r.name, render: (r, { q }) => <Two a={r.name} b={`${r.kind === 'saved' ? 'Saved' : 'Scheduled'} · ${cap(r.dataset)}`} q={q} /> },
    { key: 'frequency', label: 'Frequency', width: 80, text: (r) => r.frequency ?? '', render: (r) => <Muted>{r.frequency ? cap(r.frequency) : '—'}</Muted> },
    { key: 'last', label: 'Last run', width: 76, text: (r) => r.last_status ?? '', render: (r) => <Muted>{r.last_status ? cap(r.last_status) : '—'}</Muted> },
    { key: 'updated', label: 'Updated', width: 84, align: 'right', sort: 'updated', text: (r) => day(r.updated_at), render: (r) => <Muted>{day(r.updated_at)}</Muted> },
  ],
});
