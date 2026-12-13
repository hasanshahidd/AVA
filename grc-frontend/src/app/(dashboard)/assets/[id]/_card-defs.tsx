'use client';

/*
 * What can be searched inside ONE asset, declared once:
 *  - the row extractors for each list-like telemetry card (so the card and the asset-wide search
 *    read the same rows),
 *  - one ListDef per card / tab (fields = "Match on", facets = filters, scope = what the box searches),
 *  - <Spec>: a specification value as a control with a menu (assets with this, findings on assets
 *    with this, search this asset, search everywhere, copy),
 *  - the highlight context: the asset-wide search text, marked wherever a card shows a value.
 */

import React, { createContext, useContext } from 'react';
import { useRouter } from 'next/navigation';
import { Mark } from '@/lib/interactive/mark';
import { useOverlays } from '@/components/interactive/overlays';
import { updateUrl } from '@/lib/interactive/useUrlFilters';
import { writeNs } from '@/lib/interactive/filters';
import type { ListDef } from '@/lib/interactive/cardSearch';
import { SPEC_LABEL, advisoriesNamingHref, assetsWithHref, findingsOnAssetsWithHref, searchEverywhere, searchEverywhereHref, type SpecKind } from '@/lib/interactive/specLinks';

/* eslint-disable @typescript-eslint/no-explicit-any */

export const isObj = (v: any) => v && typeof v === 'object' && !Array.isArray(v);
export const has = (v: any) => !(v === null || v === undefined || v === '' || (Array.isArray(v) && v.length === 0));
export const sec = (pp: any, k: string) => (pp && isObj(pp[k]) && 'status' in pp[k] && 'data' in pp[k] ? pp[k] : null);
export const dataOf = (pp: any, k: string) => sec(pp, k)?.data;
export const list = (v: any) => (Array.isArray(v) ? v.filter((x) => x !== null && x !== '') : has(v) ? [v] : []);

export const MEM_TYPE: Record<string, string> = { '20': 'DDR', '21': 'DDR2', '24': 'DDR3', '26': 'DDR4', '27': 'LPDDR', '28': 'LPDDR2', '29': 'LPDDR3', '30': 'LPDDR4', '34': 'DDR5', '35': 'LPDDR5' };
const NIC_STATUS: Record<string, string> = { '0': 'Disconnected', '1': 'Connecting', '2': 'Up', '3': 'Disconnecting', '4': 'Not present', '5': 'Disabled', '6': 'Malfunction', '7': 'Disconnected', '8': 'Authenticating', '9': 'Up', '10': 'Auth failed', '11': 'Invalid address', '12': 'Credentials required' };
export const nicStatus = (n: any): string => {
  const raw = String(n?.status ?? n?.state ?? '');
  return NIC_STATUS[raw] || (raw ? (/^up$/i.test(raw) ? 'Up' : /^down$/i.test(raw) ? 'Down' : raw) : '');
};
export const nicName = (n: any) => String(n?.description || n?.name || '—').replace(/\(R\)/g, '');
export const isWanMiniport = (n: any) => /wan miniport/i.test(n?.description || '');
const VIRTUAL_NIC = /virtual|vmware|hyper-v|vethernet|loopback|miniport|tap-|tunnel|vpn|docker|veth|^br-|^lo$|virbr|bluetooth/i;
export const isRunning = (s: any) => /running|active/i.test(String(s?.state ?? ''));

/** Normalise Windows (flat list) and Linux ({init_system, services}) service shapes. */
export function serviceRows(svcD: any): any[] {
  const rows = Array.isArray(svcD) ? svcD : isObj(svcD) && Array.isArray(svcD.services) ? svcD.services : [];
  return rows.filter((s: any) => s && typeof s === 'object').map((s: any) => ({ ...s, state: String(s.state || s.sub || '—') }));
}

export type StorageRow = { kind: 'Disk' | 'Volume'; name: string; model: string; serial: string; fs: string; media: string; pct: number | null; raw: any };
export const volumePct = (v: any): number | null => {
  const cap = v?.capacity_gb, free = v?.free_gb;
  if (typeof cap === 'number' && typeof free === 'number' && cap) return ((cap - free) / cap) * 100;
  const p = parseFloat(String(v?.use_pct || '').replace('%', ''));
  return Number.isFinite(p) ? p : null;
};

/** Every list a host's telemetry cards render, from the raw collector sections (A.raw.pp). */
export function telemetryRows(A: any) {
  const pp = A?.raw?.pp || {};
  const net = dataOf(pp, 'network');
  const mem = dataOf(pp, 'memory');
  const sto = dataOf(pp, 'storage');
  const winUsers = dataOf(pp, 'local_users');
  const nixUsers = dataOf(pp, 'users');
  const disks: any[] = isObj(sto) && Array.isArray(sto.physical_disks) ? sto.physical_disks.filter((d: any) => !/^(loop|ram|sr|fd)\d/i.test(String(d?.name ?? ''))) : [];
  const vols: any[] = isObj(sto) ? (Array.isArray(sto.volumes) ? sto.volumes : Array.isArray(sto.mounts) ? sto.mounts : []) : [];
  const storage: StorageRow[] = [
    ...disks.map((d): StorageRow => ({ kind: 'Disk', name: String(d.name ?? ''), model: String(d.model ?? ''), serial: String(d.serial ?? ''), fs: '', media: [d.media_type, d.bus_type || d.interface].filter(Boolean).join(' '), pct: null, raw: d })),
    ...vols.map((v): StorageRow => ({ kind: 'Volume', name: String(v.drive_letter || v.mount_point || v.mount || ''), model: '', serial: '', fs: String(v.type || v.filesystem || ''), media: '', pct: volumePct(v), raw: v })),
  ];
  return {
    packages: (A?.security?.software || []) as any[],
    services: serviceRows(dataOf(pp, 'services')),
    nics: (Array.isArray(net) ? net : isObj(net) && Array.isArray(net.interfaces) ? net.interfaces : []) as any[],
    dimms: (isObj(mem) && Array.isArray(mem.dimms) ? mem.dimms : []) as any[],
    storage,
    users: (Array.isArray(winUsers) ? winUsers : Array.isArray(nixUsers) ? nixUsers : []) as any[],
  };
}

const SEV_RANK: Record<string, number> = { critical: 0, high: 1, medium: 2, low: 3, info: 4 };
/** The asset's findings folded to DISTINCT ones by dedup_key (most severe kept) — the basis of the Vulnerabilities tab. */
export function distinctFindings(linked: any[] | undefined | null): any[] {
  const groups = new Map<string, any>();
  for (const v of linked ?? []) {
    const k = v.dedup_key || `_id:${v.vulnerability_id ?? v.link_id}`;
    const cur = groups.get(k);
    if (!cur || (SEV_RANK[String(v.severity || '').toLowerCase()] ?? 5) < (SEV_RANK[String(cur.severity || '').toLowerCase()] ?? 5)) groups.set(k, v);
  }
  return Array.from(groups.values());
}

/** Per name: how many findings the Vulnerabilities tab shows when that name is typed in its search (same fields, same test). */
/** Labels of the security-posture software categories (security_classifier.py), the same on every tab. */
const SW_CAT_LABELS: Record<string, string> = {
  antivirus: 'Antivirus', edr: 'EDR / XDR', database: 'Databases', web_server: 'Web servers', backup: 'Backup',
  remote_access: 'Remote access', vpn: 'VPN', container: 'Containers', monitoring: 'Monitoring', application: 'Other apps', ai: 'AI',
};
export const swCatLabel = (k: string) => SW_CAT_LABELS[k] ?? String(k).replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase());
/** package name -> its category label, from security_posture.category_items (empty for a posture stored before it existed) */
export function swCategoryOf(posture: any): Map<string, string> {
  const m = new Map<string, string>();
  Object.entries(posture?.category_items ?? {}).forEach(([c, names]) => (Array.isArray(names) ? names : []).forEach((n) => m.set(String(n), swCatLabel(c))));
  return m;
}

export function mentionCounts(names: string[], findings: any[]): Map<string, number> {
  const out = new Map<string, number>();
  if (!findings.length) return out;
  const hay = findings.map((v) => [v.title, v.cve_id, v.vuln_id, v.affected_component, v.affected_port].map((x) => (x == null ? '' : String(x).toLowerCase())));
  // shorter names ("at", "go") match half the titles by accident
  const keyed = Array.from(new Set(names)).map((name) => ({ name, n: String(name ?? '').trim().toLowerCase() })).filter((k) => k.n.length >= 4);
  for (const h of hay) {
    const hit = keyed.filter((k) => h.some((x) => x.includes(k.n)));
    // a finding counts once, for the most specific package it names: "PostgreSQL 18" inside
    // "Bluefin 1.7.0 - PostgreSQL 18" is the same finding, credited to the Bluefin bundle only
    for (const k of hit) if (!hit.some((o) => o.n !== k.n && o.n.includes(k.n))) out.set(k.name, (out.get(k.name) ?? 0) + 1);
  }
  return out;
}

const ago = (iso: any): number | null => { const t = iso ? new Date(iso).getTime() : NaN; return Number.isFinite(t) ? Math.floor((Date.now() - t) / 86400000) : null; };

/** One definition per searchable list of the asset. `tab` / `ov` say where the list lives (for the jump). */
export type AssetList = ListDef & { title: string; tab: string; ov?: string; label: (r: any) => string; sub?: (r: any) => string };

export const LISTS = {
  packages: {
    key: 'packages', title: 'Installed packages', scope: 'installed packages on this asset', tab: 'overview', ov: 'software',
    fields: [{ key: 'name', label: 'Package', get: (p) => p.name }, { key: 'version', label: 'Version', get: (p) => p.version }, { key: 'source', label: 'Source', get: (p) => p.source }],
    facets: [
      { key: 'source', label: 'Source', type: 'enum', get: (p) => p.source },
      { key: 'tracked', label: 'Tracked as its own asset', type: 'bool', trueLabel: 'Tracked as its own asset', falseLabel: 'Not tracked as an asset', get: (p) => !!p.tracked && p.tracked !== '—' && /^Asset/.test(p.tracked) },
    ],
    label: (p) => p.name, sub: (p) => p.version,
  },
  services: {
    key: 'services', title: 'Services', scope: 'services on this asset', tab: 'overview', ov: 'software',
    fields: [{ key: 'name', label: 'Service', get: (s) => s.name }, { key: 'display_name', label: 'Display name', get: (s) => s.display_name }, { key: 'account', label: 'Account', get: (s) => s.account }, { key: 'path', label: 'Binary path', get: (s) => s.path }],
    facets: [
      { key: 'running', label: 'Running', type: 'bool', trueLabel: 'Running services', falseLabel: 'Stopped services', get: isRunning },
      { key: 'state', label: 'State', type: 'enum', get: (s) => s.state },
      { key: 'start_mode', label: 'Start mode', type: 'enum', get: (s) => s.start_mode },
      { key: 'account', label: 'Runs as account', type: 'enum', get: (s) => s.account },
    ],
    label: (s) => s.name, sub: (s) => s.display_name || s.state,
  },
  nics: {
    key: 'nics', title: 'Network adapters', scope: 'network adapters of this asset', tab: 'overview', ov: 'hardware',
    fields: [
      { key: 'name', label: 'Adapter', get: (n) => [n.description, n.name] }, { key: 'ipv4', label: 'IPv4', get: (n) => list(n.ipv4) }, { key: 'ipv6', label: 'IPv6', get: (n) => list(n.ipv6) },
      { key: 'mac', label: 'MAC', get: (n) => n.mac }, { key: 'gateway', label: 'Gateway', get: (n) => list(n.gateway) }, { key: 'dns', label: 'DNS', get: (n) => list(n.dns) },
    ],
    facets: [
      { key: 'status', label: 'Status', type: 'enum', get: nicStatus },
      { key: 'has_ipv4', label: 'Has an IPv4 address', type: 'bool', trueLabel: 'Adapters with IPv4', falseLabel: 'Adapters without IPv4', get: (n) => list(n.ipv4).length > 0 },
      { key: 'has_ipv6', label: 'Has an IPv6 address', type: 'bool', trueLabel: 'Adapters with IPv6', falseLabel: 'Adapters without IPv6', get: (n) => list(n.ipv6).length > 0 },
      { key: 'dhcp', label: 'Addressing', type: 'bool', trueLabel: 'DHCP', falseLabel: 'Static', get: (n) => !!n.dhcp_enabled },
      { key: 'virtual', label: 'Virtual (by adapter name)', type: 'bool', trueLabel: 'Virtual adapters (by name)', falseLabel: 'Physical adapters (by name)', get: (n) => VIRTUAL_NIC.test(`${n.description || ''} ${n.name || ''}`) },
    ],
    label: nicName, sub: (n) => [list(n.ipv4)[0], n.mac].filter(Boolean).join(' · '),
  },
  dimms: {
    key: 'dimms', title: 'Memory', scope: 'memory modules of this asset', tab: 'overview', ov: 'hardware',
    fields: [{ key: 'slot', label: 'Slot', get: (d) => d.slot }, { key: 'manufacturer', label: 'Manufacturer', get: (d) => d.manufacturer }, { key: 'part_number', label: 'Part number', get: (d) => d.part_number }, { key: 'serial', label: 'Serial', get: (d) => d.serial }],
    facets: [
      { key: 'type', label: 'Type', type: 'enum', get: (d) => MEM_TYPE[String(d.type)] || d.type },
      { key: 'capacity_gb', label: 'Size', type: 'range', unit: 'GB', get: (d) => d.capacity_gb },
      { key: 'speed_mhz', label: 'Speed', type: 'range', unit: 'MHz', get: (d) => d.speed_mhz },
    ],
    label: (d) => d.slot || 'DIMM', sub: (d) => [d.manufacturer, d.part_number].filter(Boolean).join(' · '),
  },
  storage: {
    key: 'storage', title: 'Storage', scope: 'disks and volumes of this asset', tab: 'overview', ov: 'hardware',
    fields: [{ key: 'name', label: 'Device / mount', get: (r) => r.name }, { key: 'model', label: 'Model', get: (r) => r.model }, { key: 'serial', label: 'Serial', get: (r) => r.serial }, { key: 'fs', label: 'Filesystem', get: (r) => r.fs }, { key: 'media', label: 'Media / bus', get: (r) => r.media }],
    facets: [
      { key: 'kind', label: 'Kind', type: 'enum', options: [{ value: 'Disk', label: 'Physical disks' }, { value: 'Volume', label: 'Volumes / mounts' }], get: (r) => r.kind },
      { key: 'fs', label: 'Filesystem', type: 'enum', get: (r) => r.fs },
      { key: 'pct', label: 'Volume usage', type: 'range', unit: '%', options: [{ value: '80..', label: '80 % full or more' }, { value: '90..', label: '90 % full or more' }, { value: '..50', label: '50 % full or less' }], get: (r) => (r.kind === 'Volume' ? (r.pct ?? NaN) : NaN) },
    ],
    label: (r) => r.model || r.name || r.kind, sub: (r) => [r.kind, r.fs, r.serial && `S/N ${r.serial}`].filter(Boolean).join(' · '),
  },
  users: {
    key: 'users', title: 'Local users', scope: 'local accounts on this asset', tab: 'overview', ov: 'security',
    fields: [{ key: 'name', label: 'Account', get: (u) => u.name }, { key: 'full_name', label: 'Full name', get: (u) => u.full_name }, { key: 'sid', label: 'SID / UID', get: (u) => u.sid ?? u.uid }, { key: 'shell', label: 'Shell', get: (u) => u.shell }],
    facets: [
      { key: 'disabled', label: 'Disabled', type: 'bool', trueLabel: 'Disabled accounts', falseLabel: 'Enabled accounts', get: (u) => !!u.disabled },
      { key: 'lockout', label: 'Locked out', type: 'bool', trueLabel: 'Locked-out accounts', falseLabel: 'Not locked out', get: (u) => !!u.lockout },
      { key: 'shell', label: 'Login shell', type: 'enum', get: (u) => u.shell },
      { key: 'login', label: 'Can log in (shell is not nologin/false)', type: 'bool', trueLabel: 'Accounts with a login shell', falseLabel: 'Accounts without a login shell', get: (u) => !!u.shell && !/nologin|\/false$|\/sync$/.test(String(u.shell)) },
    ],
    label: (u) => u.name, sub: (u) => u.full_name || u.shell || '',
  },
  vulns: {
    key: 'vulns', title: 'Vulnerabilities', scope: 'findings linked to this asset', tab: 'vulnerabilities',
    fields: [
      { key: 'title', label: 'Title', get: (v) => v.title }, { key: 'cve_id', label: 'CVE', get: (v) => v.cve_id }, { key: 'vuln_id', label: 'Finding ID', get: (v) => v.vuln_id },
      { key: 'affected_component', label: 'Component', get: (v) => v.affected_component }, { key: 'affected_port', label: 'Port', get: (v) => v.affected_port },
    ],
    facets: [
      { key: 'severity', label: 'Severity', type: 'enum', options: ['critical', 'high', 'medium', 'low', 'info'].map((s) => ({ value: s, label: s[0].toUpperCase() + s.slice(1) })), get: (v) => String(v.severity || '').toLowerCase() },
      { key: 'status', label: 'Status', type: 'enum', get: (v) => String(v.status || '').toLowerCase() },
      { key: 'source', label: 'Link source', type: 'enum', get: (v) => v.link_source || 'manual' },
      { key: 'has_cve', label: 'Has a CVE', type: 'bool', trueLabel: 'Findings with a CVE', falseLabel: 'Findings without a CVE', get: (v) => !!v.cve_id },
      { key: 'has_port', label: 'Attached to a port', type: 'bool', trueLabel: 'Findings on a port', falseLabel: 'Findings without a port', get: (v) => v.affected_port != null },
      { key: 'cvss', label: 'CVSS score', type: 'range', options: [{ value: '9..', label: '9.0 or higher' }, { value: '7..', label: '7.0 or higher' }], get: (v) => v.cvss_score ?? NaN },
      { key: 'age', label: 'Age (days since first detected)', type: 'range', unit: 'days', options: [{ value: '..7', label: '7 days or newer' }, { value: '8..30', label: '8–30 days' }, { value: '31..90', label: '31–90 days' }, { value: '91..', label: 'Older than 90 days' }], get: (v) => ago(v.discovered_at) ?? NaN },
    ],
    label: (v) => v.title || v.vuln_id, sub: (v) => [v.cve_id, v.severity].filter(Boolean).join(' · '),
  },
  advisories: {
    key: 'advisories', title: 'Advisories', scope: 'advisories affecting this asset', tab: 'advisories',
    fields: [{ key: 'advisory_title', label: 'Advisory', get: (a) => a.advisory_title }, { key: 'cve_id', label: 'CVE', get: (a) => a.cve_id }, { key: 'region', label: 'Region', get: (a) => a.region }],
    facets: [
      { key: 'advisory_severity', label: 'Advisory severity', type: 'enum', get: (a) => String(a.advisory_severity || '').toLowerCase() },
      { key: 'cve_severity', label: 'CVE severity', type: 'enum', get: (a) => String(a.cve_severity || '').toLowerCase() },
      { key: 'region', label: 'Region', type: 'enum', get: (a) => a.region },
    ],
    label: (a) => a.advisory_title, sub: (a) => a.cve_id,
  },
} satisfies Record<string, AssetList>;
export type ListKey = keyof typeof LISTS;

/* ── asset-wide search text, marked wherever a card shows a value ─────────── */

export const AssetQ = createContext('');
/** A value with the asset-wide search text highlighted (plain for non-text values). */
export function Hl({ children }: { children: any }) {
  const q = useContext(AssetQ);
  return typeof children === 'string' || typeof children === 'number' ? <Mark text={children} q={q} /> : children ?? null;
}

/* ── a specification value as a control ───────────────────────────────────── */

export type SpecRef = { kind: SpecKind; value?: any; version?: string };

/** Jump inside the asset page: tab, telemetry page, list, with that list's search pre-filled. */
export function jumpInAsset(to: { tab?: string; ov?: string; list?: string; q?: string }) {
  updateUrl((p) => {
    if (to.tab) p.set('tab', to.tab);
    if (to.ov) p.set('a.ov', to.ov);
    if (to.list) { p.set('a.card', to.list); writeNs(p, `c.${to.list}`, to.q ? { q: to.q } : {}); }
  });
  // the page keeps the active tab in local state (useTabParam reads ?tab= only on mount)
  if (to.tab) window.dispatchEvent(new CustomEvent(ASSET_TAB_EVENT, { detail: to.tab }));
  // lists inside a tab sit below its summary: bring the list (with its pre-filled search) into view once the tab has rendered
  if (to.list && to.tab && to.tab !== 'overview') window.setTimeout(() => document.querySelector(`[data-list="${to.list}"]`)?.scrollIntoView({ block: 'start', behavior: 'smooth' }), 450);
}
export const ASSET_TAB_EVENT = 'asset:tab';

export function Spec({ spec, children, className = '' }: { spec: SpecRef; children: React.ReactNode; className?: string }) {
  const overlays = useOverlays();
  const router = useRouter();
  const value = String(spec.value ?? '').trim();
  if (!value || value === '—') return <>{children}</>;
  const what = SPEC_LABEL[spec.kind];
  const shown = spec.version ? `${value} ${spec.version}` : value;
  const open = (e: React.MouseEvent | React.KeyboardEvent, x?: number, y?: number) => {
    e.preventDefault(); e.stopPropagation();
    const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
    overlays.showMenu(x ?? r.left, y ?? r.bottom + 4, [
      { label: `Assets with this ${what}`, hint: 'Search', onSelect: () => router.push(assetsWithHref(spec.kind, value, spec.version)) },
      ...(spec.version ? [{ label: 'Assets with any version of it', hint: 'Search', onSelect: () => router.push(assetsWithHref(spec.kind, value)) }] : []),
      { label: 'Open findings where it is installed', hint: 'Search', onSelect: () => router.push(findingsOnAssetsWithHref(spec.kind, value, spec.version)) },
      ...(['pkg', 'os', 'vendor', 'model', 'service', 'cpu', 'gpu'].includes(spec.kind) ? [{ label: 'Advisories that name it', hint: 'Search', onSelect: () => router.push(advisoriesNamingHref(value)) }] : []),
      { separator: true },
      { label: 'Findings on this asset that mention it', hint: 'here', onSelect: () => jumpInAsset({ tab: 'vulnerabilities', list: 'vulns', q: value }) },
      { label: 'Search this asset for it', hint: 'here', onSelect: () => updateUrl((p) => { p.set('a.q', value); p.set('a.open', '1'); }) },
      { label: 'Assets matching this text', hint: 'Search', onSelect: () => router.push(searchEverywhereHref(value)) },
      { label: 'Search everywhere', hint: 'every module', onSelect: () => searchEverywhere(value) },
      { separator: true },
      { label: 'Copy value', onSelect: () => { void navigator.clipboard?.writeText(shown); } },
    ], `${what}: ${shown}`.slice(0, 80));
  };
  return (
    <button type="button" data-spec={spec.kind} data-spec-value={shown} onClick={open} onContextMenu={(e) => open(e, e.clientX, e.clientY)}
      aria-haspopup="menu" aria-label={`${what} ${shown}: relate to other assets and findings`} title={`${what}: ${shown} — click to relate it to other assets and findings`}
      className={'inline max-w-full cursor-pointer rounded-[4px] border-0 bg-transparent p-0 text-left font-[inherit] text-inherit decoration-[#9cc0dd] decoration-dotted underline-offset-[3px] hover:bg-[#EFF5FA] hover:underline outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96] ' + className}
      style={{ fontSize: 'inherit', fontWeight: 'inherit', color: 'inherit' }}>
      {children}
    </button>
  );
}
