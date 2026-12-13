/**
 * agents — installed compliance agents (GET /agents).
 *
 * Filter keys: id · state (active | stale | pending | revoked | expired | fleet — `stale` is the page's own
 * rule: an active agent with no heartbeat for 5 minutes) · os_family · agent_version · mode · kind ·
 * enrolled · never_reported · outdated · linked (bools) · heartbeat (days since the last heartbeat).
 * `outdated` = older than the newest agent version seen in this fleet.
 * A row opens the agent's inventory asset (hardware / software telemetry) when it is linked to one.
 */
import { loadAgents, type AgentRow } from '../cData';
import { localEntity } from '../localEntity';
import { cap, Muted, Two, ago, time, words } from './_cShared';
import type { Facet } from './types';

export const AGENT_STATES = [
  { value: 'active', label: 'Online' }, { value: 'stale', label: 'Stale (no heartbeat 5 min+)' }, { value: 'pending', label: 'Pending enrolment' },
  { value: 'revoked', label: 'Revoked' }, { value: 'expired', label: 'Expired' }, { value: 'fleet', label: 'Fleet installer' },
];
export const AGENT_FACETS: Facet[] = [
  { key: 'state', label: 'State', type: 'enum', options: AGENT_STATES },
  { key: 'os_family', label: 'Operating system', type: 'enum' },
  { key: 'agent_version', label: 'Version', type: 'enum' },
  { key: 'mode', label: 'Mode', type: 'enum' },
  { key: 'heartbeat', label: 'Last seen', type: 'range', unit: 'days', options: [{ value: '..0', label: 'Seen today' }, { value: '..7', label: 'Seen in the last 7 days' }, { value: '8..', label: 'Not seen for over 7 days' }] },
  { key: 'enrolled', label: 'Enrolled', type: 'bool', trueLabel: 'Enrolled', falseLabel: 'Not enrolled yet' },
  { key: 'never_reported', label: 'Never reported', type: 'bool', trueLabel: 'Never reported results', falseLabel: 'Has reported results' },
  { key: 'outdated', label: 'Outdated version', type: 'bool', trueLabel: 'Outdated version', falseLabel: 'On the newest version' },
  { key: 'linked', label: 'Linked to an asset', type: 'bool', trueLabel: 'Linked to an inventory asset', falseLabel: 'Not linked to an asset' },
  { key: 'library', label: 'Agent type', type: 'enum' },
  { key: 'installed', label: 'Installed', type: 'bool', trueLabel: 'Installed (enrolled, not revoked)', falseLabel: 'Not installed' },
  { key: 'id', label: 'Agent', type: 'enum' },
];
export const AGENT_GET = {
  fields: ['agent_name', 'hostname', 'ip_address', 'os_family', 'agent_version'],
  text: (r: AgentRow, f: string): unknown => (r as unknown as Record<string, unknown>)[f],
  value: (r: AgentRow, k: string): unknown => {
    const own: Record<string, unknown> = { heartbeat: r.heartbeat_days, linked: r.asset_id != null };
    return k in own ? own[k] : (r as unknown as Record<string, unknown>)[k];
  },
};
export const agentStateLabel = (s: string) => AGENT_STATES.find((x) => x.value === s)?.label ?? cap(s);

export default localEntity<AgentRow>({
  key: 'agents', label: 'agent', plural: 'agents', registerPath: '/agents', registerExtra: { tab: 'installed' },
  load: loadAgents,
  facets: AGENT_FACETS, get: AGENT_GET,
  rowKey: (r) => r.id,
  rowHref: (r) => (r.asset_id != null ? `/assets/${r.asset_id}` : `/agents?tab=installed&f.id=${r.id}`),
  defaultSort: '-heartbeat',
  sorts: {
    heartbeat: (a, b) => time(a.last_heartbeat_at) - time(b.last_heartbeat_at) || a.id - b.id, name: (a, b) => a.agent_name.localeCompare(b.agent_name),
    state: (a, b) => a.state.localeCompare(b.state), os: (a, b) => (a.os_family ?? '').localeCompare(b.os_family ?? ''),
    version: (a, b) => (a.agent_version ?? '').localeCompare(b.agent_version ?? '', undefined, { numeric: true }),
  },
  groupBys: [{ key: 'library', label: 'Agent type' }, { key: 'state', label: 'State' }, { key: 'os_family', label: 'Operating system' }, { key: 'agent_version', label: 'Version' }, { key: 'mode', label: 'Mode' }],
  groupLabel: (key, by) => (by === 'state' ? agentStateLabel(key) : key === 'none' ? 'Not reported' : by === 'agent_version' ? key : cap(key)),
  searchFields: [{ key: 'agent_name', label: 'Agent name' }, { key: 'hostname', label: 'Host name' }, { key: 'ip_address', label: 'IP address' }, { key: 'os_family', label: 'Operating system' }, { key: 'agent_version', label: 'Version' }],
  title: (f) => ['Agents', f.state && `State: ${words(f.state, agentStateLabel)}`, f.os_family && `OS: ${words(f.os_family)}`, f.agent_version && `Version: ${f.agent_version}`,
    f.mode && `Mode: ${words(f.mode)}`, f.heartbeat && (AGENT_FACETS[4].options?.find((o) => o.value === f.heartbeat)?.label ?? `Last seen: ${f.heartbeat} days ago`),
    f.enrolled && (f.enrolled === '1' ? 'Enrolled' : 'Not enrolled yet'), f.never_reported && (f.never_reported === '1' ? 'Never reported results' : 'Has reported results'),
    f.outdated && (f.outdated === '1' ? 'Outdated version' : 'On the newest version'), f.linked && (f.linked === '1' ? 'Linked to an asset' : 'Not linked to an asset'),
    f.library && `Agent: ${words(f.library)}`, f.installed && (f.installed === '1' ? 'Installed' : 'Not installed'), f.id && `#${f.id}`].filter(Boolean).join(' · '),
  columns: [
    { key: 'name', label: 'Agent', sort: 'name', text: (r) => r.agent_name, render: (r, { q }) => <Two a={r.agent_name} b={[r.hostname, r.ip_address].filter(Boolean).join(' · ') || 'no host reported yet'} q={q} /> },
    { key: 'os', label: 'OS', width: 76, sort: 'os', text: (r) => r.os_family ?? '', render: (r) => <Muted>{cap(r.os_family)}</Muted> },
    { key: 'version', label: 'Version', width: 70, sort: 'version', text: (r) => r.agent_version ?? '', render: (r) => <Muted>{r.agent_version ?? '—'}</Muted> },
    { key: 'state', label: 'State', width: 90, sort: 'state', text: (r) => agentStateLabel(r.state), render: (r) => <Muted>{agentStateLabel(r.state).replace(/ \(.*/, '')}</Muted> },
    { key: 'heartbeat', label: 'Last heartbeat', width: 96, align: 'right', sort: 'heartbeat', text: (r) => r.last_heartbeat_at ?? '', render: (r) => <Muted>{ago(r.last_heartbeat_at)}</Muted> },
  ],
});
