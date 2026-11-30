/**
 * tickets — the Help Desk tickets behind the Performance page's Help Desk card, from
 * GET /idash/helpdesk-window-tickets (the card's own window and SLA / response / resolution rules, computed
 * per ticket by the backend with the Help Desk dashboard's helpers), so every card figure = its drawer total.
 *
 * Filter keys: window (1 = created in the card's window) · category (Open · Paused · Resolved) ·
 * sla (met · breached · none) · responded (has a first response) · resolved_in (has a resolution time) ·
 * created / closed (yyyymmdd range: created / resolved that day range, any ticket).
 */
import apiClient from '@/lib/api';
import { cached, localEntity } from '../localEntity';
import { Mark } from '../mark';
import type { Facet, FetchOpts } from './types';
import type { Filters } from '../filters';

export type TicketRow = {
  id: number; name: string; subject: string; status: string; category: string; in_window: boolean;
  sla: 'met' | 'breached' | null; first_response_hours: number | null; resolution_days: number | null;
  created_day: string | null; resolved_day: string | null; created_at: string | null;
};

const ymd = (d: string | null) => (d ? Number(d.replace(/-/g, '')) : null);
export const ymdOf = (iso: string) => iso.slice(0, 10).replace(/-/g, '');
const load = cached(async () => ((await apiClient.get('/idash/helpdesk-window-tickets')).data?.tickets ?? []) as TicketRow[]);

const FACETS: Facet[] = [
  { key: 'window', label: 'Created in the last 30 days', type: 'bool', trueLabel: 'Created in the last 30 days', falseLabel: 'Created before the window' },
  { key: 'category', label: 'Status', type: 'enum', options: [{ value: 'open', label: 'Open' }, { value: 'paused', label: 'On hold' }, { value: 'resolved', label: 'Resolved' }] },
  { key: 'sla', label: 'SLA', type: 'enum', options: [{ value: 'met', label: 'SLA met' }, { value: 'breached', label: 'SLA breached' }, { value: 'none', label: 'No SLA verdict yet' }] },
  { key: 'responded', label: 'First response', type: 'bool', trueLabel: 'Has a first response', falseLabel: 'No first response yet' },
  { key: 'resolved_in', label: 'Resolution time', type: 'bool', trueLabel: 'Has a resolution time', falseLabel: 'Not resolved' },
  { key: 'created', label: 'Created (yyyymmdd)', type: 'range', pick: false },
  { key: 'closed', label: 'Resolved (yyyymmdd)', type: 'range', pick: false },
  // the drawer's order, carried by the drill of an average (first_response | resolution): longest first
  { key: 'sortby', label: 'Sorted by', type: 'text', hidden: true, pick: false },
];
const fmtH = (h: number | null) => (h == null ? '—' : h < 1 ? `${Math.round(h * 60)}m` : h < 48 ? `${h.toFixed(1)}h` : `${(h / 24).toFixed(1)}d`);

const base = localEntity<TicketRow>({
  key: 'tickets', label: 'ticket', plural: 'tickets', registerPath: '/helpdesk/tickets',
  load,
  facets: FACETS,
  get: {
    fields: ['name', 'subject'],
    text: (r, f) => (f === 'name' ? r.name : r.subject),
    value: (r, k) => (k === 'window' ? r.in_window : k === 'category' ? r.category.toLowerCase() : k === 'sla' ? r.sla ?? 'none'
      : k === 'responded' ? r.first_response_hours != null : k === 'resolved_in' ? r.resolution_days != null
        : k === 'created' ? ymd(r.created_day) : k === 'closed' ? ymd(r.resolved_day) : undefined),
  },
  rowKey: (r) => String(r.id),
  rowHref: (r) => `/helpdesk/tickets/${encodeURIComponent(r.name)}`,
  defaultSort: '-created',
  sorts: {
    created: (a, b) => (a.created_at ?? '').localeCompare(b.created_at ?? ''),
    first_response: (a, b) => (a.first_response_hours ?? -1) - (b.first_response_hours ?? -1),
    resolution: (a, b) => (a.resolution_days ?? -1) - (b.resolution_days ?? -1),
  },
  groupBys: [{ key: 'category', label: 'Status' }, { key: 'sla', label: 'SLA' }],
  searchFields: [{ key: 'name', label: 'Ticket' }, { key: 'subject', label: 'Subject' }],
  title: (f) => ['Tickets', f.window === '1' && 'created in the last 30 days', f.category && `status ${f.category}`, f.sla && `SLA ${f.sla}`,
    f.responded === '1' && 'with a first response', f.resolved_in === '1' && 'with a resolution time',
    f.created && `created ${f.created}`, f.closed && `resolved ${f.closed}`].filter(Boolean).join(' · '),
  columns: [
    { key: 'name', label: 'Ticket', sort: 'created', text: (r) => `${r.name} ${r.subject}`, render: (r, { q }) => <span><b className="font-semibold text-[#0F172A]"><Mark text={r.name} q={q} /></b> <span className="text-[#475569]"><Mark text={r.subject} q={q} /></span></span> },
    { key: 'status', label: 'Status', width: 90, text: (r) => r.status, render: (r) => <span className="text-[#334155]">{r.status || r.category}</span> },
    { key: 'sla', label: 'SLA', width: 80, text: (r) => r.sla ?? '', render: (r) => <span className="text-[#334155]">{r.sla ?? '—'}</span> },
    { key: 'fr', label: 'First response', width: 96, align: 'right', sort: 'first_response', text: (r) => String(r.first_response_hours ?? ''), render: (r) => <span className="tabular-nums">{fmtH(r.first_response_hours)}</span> },
    { key: 'res', label: 'Resolution', width: 86, align: 'right', sort: 'resolution', text: (r) => String(r.resolution_days ?? ''), render: (r) => <span className="tabular-nums">{r.resolution_days == null ? '—' : `${r.resolution_days.toFixed(1)}d`}</span> },
  ],
});

/** an average's drill opens its tickets sorted by that time (filter `sortby`), longest first */
export default { ...base, fetch: (f: Filters, o: FetchOpts) => base.fetch(f, { ...o, sort: o.sort ?? (f.sortby ? `-${f.sortby}` : undefined) }) } as typeof base;
