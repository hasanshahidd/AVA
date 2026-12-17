/**
 * hosts — discovered devices: the deduplicated backlog GET /discovery/discovered-devices returns (one row
 * per device across every run). This is the ONE basis for the IT Asset Discovery page: its counters, the
 * drawer and the host list (/asset-discovery?tab=connections&f.*) all count through `applyHostFilters`.
 * It is NOT the per-run summary on a scan row (hosts_seen / awaiting_login are stored per run and count
 * that run's observations), so run-row numbers do not drill here.
 *
 * Filter keys: view (the page's three working lists — they overlap: login · adopt · inventory) ·
 * status (exclusive: inventory · uncred · review · ready · attempt · identified · silent) ·
 * side (external = found by an outside-in source) · platform · method · subnet (/24) · run · port ·
 * source · in_inventory · managed · connectable · has_credential · connected · stale · named · id.
 *
 * shortcut: the whole backlog is loaded once (cached 30 s) and filtered in the browser, as the page
 * already does. Move the filters server-side past ~10k devices.
 */
import apiClient from '@/lib/api';
import { dec, type Filters } from '../filters';
import { Mark, matches } from '../mark';
import { utc } from '../tokens';
import { registerUrl } from './describe';
import type { EntityDef, Facet, GroupCount } from './types';

export type HostRow = {
  observation_id: number; asset_id?: number | null; in_inventory?: boolean; managed?: boolean | null; agent_managed?: boolean; resolution?: string | null;
  device_type?: string | null; os_guess?: string | null; vendor?: string | null; name?: string | null; host_name?: string | null;
  ip_address?: string | null; mac_address?: string | null; os_family?: string | null; transport?: string | null;
  connectable?: boolean; login_methods?: string[]; service_suggestions?: unknown[]; open_ports?: number[]; discovery_sources?: string[];
  has_credential?: boolean; connected?: boolean; last_seen_run_id?: number | null; last_seen_at?: string | null; stale?: boolean;
  other_ips?: string[]; other_macs?: string[];
};

/* ---------- the page's own rules (asset-discovery/page.tsx imports these, so they cannot drift) ---------- */
/** In inventory AND credential-managed (an uncredentialed sweep adoption is in inventory but still awaits a login).
 *  An agent-managed host counts as done: its CAIVA agent keeps it current, agentless never logs in to it. */
export const credInv = (d: HostRow) => !!d.in_inventory && (d.managed !== false || !!d.agent_managed);
/** A host login can be attempted: Windows / Linux, or a typed service door. */
export const attemptable = (d: HostRow) => d.transport === 'windows' || d.transport === 'linux' || (d.service_suggestions || []).length > 0;
const nonTerminal = (d: HostRow) => !d.in_inventory && d.resolution !== 'review';
const identified = (d: HostRow) => !attemptable(d) && (!!d.device_type || !!d.os_guess || !!d.host_name);
// 'Certificate Transparency' is how the backend names the CT source: the old pattern (crt | ct) never matched it, so every public hostname counted as internal.
export const isExternalHost = (d: HostRow) => (d.discovery_sources || []).some((s) => /shodan|censys|securitytrail|crt|\bct\b|certificate transparency/i.test(String(s)));
/** The three working lists of the Connections tab. They overlap on purpose (an uncredentialed adoption is in two). */
export const HOST_VIEWS: Record<string, (d: HostRow) => boolean> = {
  login: (d) => !credInv(d) && d.resolution !== 'review' && attemptable(d),
  adopt: (d) => nonTerminal(d) && !attemptable(d),
  inventory: (d) => !!d.in_inventory,
};
export const hostStatus = (d: HostRow) => (credInv(d) ? 'inventory' : d.in_inventory ? 'uncred' : d.resolution === 'review' ? 'review'
  : d.connectable === true ? 'ready' : attemptable(d) ? 'attempt' : identified(d) ? 'identified' : 'silent');
export const subnetOf = (d: HostRow) => { const m = /^(\d+\.\d+\.\d+)\.\d+$/.exec(d.ip_address || ''); return m ? `${m[1]}.0/24` : 'none'; };

type Dim = { key: string; label: string; type: 'enum' | 'bool'; get: (d: HostRow) => unknown; many?: boolean; options?: { value: string; label: string }[]; trueLabel?: string; falseLabel?: string };
const DIMS: Dim[] = [
  { key: 'status', label: 'Status', type: 'enum', get: hostStatus, options: [
    { value: 'inventory', label: 'In inventory, managed' }, { value: 'uncred', label: 'In inventory, no login yet' }, { value: 'review', label: 'Needs review' },
    { value: 'ready', label: 'Login port open' }, { value: 'attempt', label: 'Login can be tried' }, { value: 'identified', label: 'Identified, no login service' }, { value: 'silent', label: 'Silent (IP / MAC only)' }] },
  { key: 'side', label: 'Side', type: 'enum', get: (d) => (isExternalHost(d) ? 'external' : 'internal'), options: [{ value: 'external', label: 'Public hostname' }, { value: 'internal', label: 'Internal host' }] },
  { key: 'platform', label: 'Platform', type: 'enum', get: (d) => d.transport, options: [{ value: 'windows', label: 'Windows' }, { value: 'linux', label: 'Linux' }, { value: 'none', label: 'No host login' }] },
  { key: 'method', label: 'Login method', type: 'enum', many: true, get: (d) => d.login_methods },
  { key: 'subnet', label: 'Subnet', type: 'enum', get: subnetOf },
  { key: 'run', label: 'Last seen in run', type: 'enum', get: (d) => d.last_seen_run_id },
  { key: 'port', label: 'Open port', type: 'enum', many: true, get: (d) => d.open_ports },
  { key: 'source', label: 'Found by', type: 'enum', many: true, get: (d) => d.discovery_sources },
  { key: 'in_inventory', label: 'Inventory', type: 'bool', get: (d) => !!d.in_inventory, trueLabel: 'Already an asset', falseLabel: 'Not in inventory' },
  { key: 'managed', label: 'Managed', type: 'bool', get: credInv, trueLabel: 'Credential-managed asset', falseLabel: 'Not credential-managed' },
  { key: 'connectable', label: 'Login port', type: 'bool', get: (d) => d.connectable === true, trueLabel: 'Login port confirmed open', falseLabel: 'Login port not confirmed' },
  { key: 'has_credential', label: 'Credential', type: 'bool', get: (d) => !!d.has_credential, trueLabel: 'Has a saved login', falseLabel: 'No saved login' },
  { key: 'connected', label: 'Login answered', type: 'bool', get: (d) => !!d.connected, trueLabel: 'Login answered', falseLabel: 'Login not answered' },
  { key: 'stale', label: 'Stale', type: 'bool', get: (d) => !!d.stale, trueLabel: 'Only seen in an older run', falseLabel: 'Seen in the latest run' },
  { key: 'named', label: 'Named', type: 'bool', get: (d) => !!(d.host_name || d.name), trueLabel: 'Has a name', falseLabel: 'No name' },
];
const DIM = new Map(DIMS.map((d) => [d.key, d]));
/** A row's value(s) on a dimension as filter strings ('none' = no value). */
export function hostValues(d: HostRow, key: string): string[] {
  const dim = DIM.get(key);
  if (!dim) return ['none'];
  const v = dim.get(d);
  if (dim.type === 'bool') return [v ? '1' : '0'];
  const list = (Array.isArray(v) ? v : [v]).map((x) => String(x ?? '').trim().toLowerCase()).filter(Boolean);
  return list.length ? list : ['none'];
}
export const hostValueLabel = (key: string, value: string) => label(key, value);
const label = (key: string, value: string) => {
  const dim = DIM.get(key);
  if (dim?.type === 'bool') return (value === '1' ? dim.trueLabel : dim.falseLabel) ?? value;
  return dim?.options?.find((o) => o.value === value)?.label ?? (value === 'none' ? 'None' : key === 'run' ? `Run #${value}` : value);
};
const pass = (values: string[], f: string) => {
  const inc = dec.include(f).map((x) => x.toLowerCase()), exc = dec.exclude(f).map((x) => x.toLowerCase());
  return (!inc.length || values.some((v) => inc.includes(v))) && !values.some((v) => exc.includes(v));
};

const SEARCH: { key: string; label: string; get: (d: HostRow) => (string | null | undefined)[] }[] = [
  { key: 'ip', label: 'IP address', get: (d) => [d.ip_address, ...(d.other_ips ?? [])] },
  { key: 'name', label: 'Host name', get: (d) => [d.host_name, d.name] },
  { key: 'mac', label: 'MAC address', get: (d) => [d.mac_address, ...(d.other_macs ?? [])] },
  { key: 'vendor', label: 'Vendor', get: (d) => [d.vendor] },
  { key: 'port', label: 'Open port', get: (d) => (d.open_ports ?? []).map(String) },
  { key: 'os', label: 'OS guess / type', get: (d) => [d.os_guess, d.os_family, d.device_type] },
];

/** The devices a filter set means. Pure; the page's counters and this entity's totals both come from it. */
export function applyHostFilters<T extends HostRow>(all: T[], f: Filters, q?: string, matchOn?: string[]): T[] {
  const tests: ((d: HostRow) => boolean)[] = [];
  for (const [key, raw] of Object.entries(f)) {
    if (key === 'view') {
      const inc = dec.include(raw).map((v) => HOST_VIEWS[v]).filter(Boolean), exc = dec.exclude(raw).map((v) => HOST_VIEWS[v]).filter(Boolean);
      tests.push((d) => (!inc.length || inc.some((v) => v(d))) && !exc.some((v) => v(d)));
    }
    else if (key === 'id') tests.push((d) => pass([String(d.observation_id)], raw));
    else if (!DIM.has(key)) continue;                                  // q / match / sort / unknown keys
    else if (DIM.get(key)!.type === 'bool') { const want = dec.bool(raw); tests.push((d) => (hostValues(d, key)[0] === '1') === want); }
    else tests.push((d) => pass(hostValues(d, key), raw));
  }
  const text = (q ?? f.q ?? '').trim();
  if (text) {
    const on = matchOn?.length ? matchOn : dec.list(f.match);
    const fields = SEARCH.filter((s) => !on.length || on.includes(s.key));
    tests.push((d) => fields.some((s) => matches(text, ...s.get(d))));
  }
  return tests.length ? all.filter((d) => tests.every((t) => t(d))) : all;
}

let cache: { at: number; rows: Promise<HostRow[]> } | null = null;
export function loadHosts(): Promise<HostRow[]> {
  if (!cache || Date.now() - cache.at > 30_000) {
    const rows = apiClient.get('/discovery/discovered-devices').then((r) => (r.data?.devices ?? []) as HostRow[]);
    rows.catch(() => { cache = null; });
    cache = { at: Date.now(), rows };
  }
  return cache.rows;
}

export const HOST_FACETS: Facet[] = [
  { key: 'view', label: 'List', type: 'enum', options: [{ value: 'login', label: 'Can log in' }, { value: 'adopt', label: 'Adopt-only' }, { value: 'inventory', label: 'In inventory' }] },
  ...DIMS.map(({ key, label: l, type, options, trueLabel, falseLabel }) => ({ key, label: l, type, options, trueLabel, falseLabel })),
  { key: 'id', label: 'Device', type: 'text' as const, pick: false as const },
];
const nameOf = (d: HostRow) => d.host_name || d.name || d.ip_address || `Device ${d.observation_id}`;
const SORTS: Record<string, (a: HostRow, b: HostRow) => number> = {
  name: (a, b) => nameOf(a).localeCompare(nameOf(b)),
  ip: (a, b) => (a.ip_address || '').localeCompare(b.ip_address || '', undefined, { numeric: true }),
  status: (a, b) => hostStatus(a).localeCompare(hostStatus(b)),
  last_seen: (a, b) => (utc(a.last_seen_at)?.getTime() ?? 0) - (utc(b.last_seen_at)?.getTime() ?? 0),
  ports: (a, b) => (a.open_ports?.length ?? 0) - (b.open_ports?.length ?? 0),
};

const hosts: EntityDef<HostRow> = {
  key: 'hosts', label: 'discovered host', plural: 'discovered hosts', implemented: true,
  registerPath: '/asset-discovery',
  toRegisterUrl: (f, o) => registerUrl('/asset-discovery', f, o, { tab: 'connections', 'r.view': 'all' }),
  fetch: async (f, o) => {
    let rows = applyHostFilters(await loadHosts(), f, o.q, o.matchOn);
    const sort = o.sort ?? '-last_seen', key = sort.replace(/^-/, ''), desc = sort.startsWith('-');
    if (SORTS[key]) rows = [...rows].sort((a, b) => SORTS[key](a, b) * (desc ? -1 : 1) || a.observation_id - b.observation_id);
    return { rows: rows.slice(o.skip, o.skip + o.limit), total: rows.length };
  },
  // a multi-valued key (port, method, source) counts a device once under each of its values
  groups: async (f, by, o) => {
    const out = new Map<string, GroupCount>();
    for (const d of applyHostFilters(await loadHosts(), f, o?.q, o?.matchOn))
      for (const key of hostValues(d, by)) out.set(key, { key, label: label(by, key), count: (out.get(key)?.count ?? 0) + 1 });
    return Array.from(out.values()).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  },
  rowKey: (d) => d.observation_id,
  rowHref: (d) => (d.asset_id ? `/assets/${d.asset_id}` : `/asset-discovery?tab=connections&f.id=${d.observation_id}`),
  // relation: the inventory asset this host became (whose own row drills on to its findings)
  rowDrill: (d) => (d.in_inventory && d.asset_id ? { entity: 'assets', filters: { id: String(d.asset_id) }, title: `The asset ${nameOf(d)} became` } : null),
  defaultSort: '-last_seen',
  facets: HOST_FACETS,
  groupBys: [
    { key: 'status', label: 'Status' }, { key: 'side', label: 'Internal / public' }, { key: 'subnet', label: 'Subnet' }, { key: 'platform', label: 'Platform' },
    { key: 'method', label: 'Login method' }, { key: 'port', label: 'Open port' }, { key: 'source', label: 'Found by' }, { key: 'run', label: 'Scan run' },
  ],
  searchFields: SEARCH.map(({ key, label: l }) => ({ key, label: l })),
  columns: [
    {
      key: 'name', label: 'Host', sort: 'name', text: nameOf,
      render: (d, { q }) => (
        <span className="block min-w-0">
          <span className="block truncate font-medium text-[#0F172A]" title={nameOf(d)}><Mark text={nameOf(d)} q={q} /></span>
          <span className="block truncate text-[10.5px] text-[#94A3B8]"><Mark text={[d.ip_address, d.mac_address, d.vendor].filter(Boolean).join(' · ')} q={q} /></span>
        </span>
      ),
    },
    { key: 'status', label: 'Status', width: 150, sort: 'status', text: (d) => label('status', hostStatus(d)), render: (d) => <span className="block truncate text-[#334155]">{label('status', hostStatus(d))}{d.in_inventory && d.asset_id ? <span className="text-[#94A3B8]"> · #{d.asset_id}</span> : null}</span> },
    { key: 'subnet', label: 'Subnet', width: 104, sort: 'ip', text: (d) => (subnetOf(d) === 'none' ? '' : subnetOf(d)), render: (d) => <span className="tabular-nums text-[#334155]">{subnetOf(d) === 'none' ? '—' : subnetOf(d)}</span> },
    { key: 'ports', label: 'Open ports', width: 110, sort: 'ports', text: (d) => (d.open_ports ?? []).join(' '), render: (d, { q }) => <span className="block truncate tabular-nums text-[#334155]" title={(d.open_ports ?? []).join(', ')}>{(d.open_ports ?? []).length ? <Mark text={(d.open_ports ?? []).join(', ')} q={q} /> : '—'}</span> },
    { key: 'run', label: 'Run', width: 50, align: 'right', text: (d) => String(d.last_seen_run_id ?? ''), render: (d) => <span className="tabular-nums text-[#64748B]">{d.last_seen_run_id != null ? `#${d.last_seen_run_id}` : '—'}</span> },
  ],
};
export default hosts;
