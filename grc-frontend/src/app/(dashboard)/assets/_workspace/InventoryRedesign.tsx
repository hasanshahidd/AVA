'use client';

/**
 * IT Asset Inventory register — redesign (Redesign project kickoff).
 * Faithful reproduction of "IT Asset Inventory.dc.html" in the real stack:
 * insight ribbon (3-col) + smart-view rail + Register/Insights tabs, with the
 * design's own clean table (real assets + selection + row actions) so there is
 * no DataTable chrome mismatch. Score/counts from GET /assets/inventory-overview
 * and the live assets array. No new libraries (per CLAUDE.md).
 */

import { useEffect, useMemo, useState } from 'react';
import { useSearchParams, useRouter } from 'next/navigation';
import { registrableDomain } from '@/lib/domains';
import { useQuery } from '@tanstack/react-query';
import apiClient, { entityExtrasApi } from '@/lib/api';
import { SCORECARD_QUERY_KEYS } from '@/components/dashboard/scorecard-query-keys';
import InventoryScorecard from '@/components/dashboard/InventoryScorecard';
import { RowActionsMenu } from './RowActionsMenu';
import { UntrackedSoftwareRows } from './UntrackedSoftwareRows';
import { FilterSelect } from './FilterSelect';
import { FilterField, FilterGrid } from './FilterGrid';
import { StickyTable } from './StickyTable';
import { BrandLogo } from '@/components/ui/BrandLogo';
import { brandLogoFile, type BrandKind } from '@/components/ui/brandLogos';
import type { ITAsset } from '@/types';
import { Search, Download, Plus, AlertTriangle, Eye, Pencil, Trash2, Plug, X } from 'lucide-react';
import '../inventory-redesign.css';
import { Drill, FilterChips, LegendRows, SavedViews, SmartSearch, StackBar, TileMenu, merge, updateUrl, usePageFilters, useUrlFilters, useUrlSmartSearch, type Filters } from '@/components/interactive';
import { matches } from '@/lib/interactive/mark';
import { LANE_LABEL, agentManaged, applyAssetFilters, critOf, fetchEstateTags, fetchRiskBands, hasCia, laneOf, modeOf, withTags } from '@/lib/interactive/assetBasis';
import { writeNs } from '@/lib/interactive/filters';
import { NotApplied, notAppliedKeys } from '@/components/interactive/NotApplied';
import AssetCompare, { COMPARE_MAX } from '@/components/assets/AssetCompare';

interface Props {
  assets: ITAsset[];
  loading?: boolean;
  canCreate?: boolean; canEdit?: boolean; canDelete?: boolean;
  onView: (a: ITAsset) => void;
  onEdit: (a: ITAsset) => void;
  onDelete: (a: ITAsset) => void;
  onConnect: (a: ITAsset) => void;
  onBulkConnect?: (ids: number[]) => void;
  onBulkDelete?: (ids: number[]) => void;
  onBulkUpdate?: (ids: number[], patch: Record<string, unknown>) => void;
  /** Ticking an asset INTO PCI scope opens the edit sidebar at its PCI attributes instead of a bare flag flip. */
  onMarkPci?: (a: ITAsset) => void;
  /** Same for HIPAA: ticking INTO ePHI scope opens the edit sidebar at its HIPAA attributes. */
  onMarkHipaa?: (a: ITAsset) => void;
  onAdd?: () => void;
  /** Parent renders the common title+toggle header; skip the local one. */
  hideHead?: boolean;
}

/** Which logo a register row shows: tracked software by its product, a cloud asset by its provider, anything with an OS by it. */
function logoOf(a: ITAsset): { kind: BrandKind; id: string | null; name: string } | null {
  const x = a as any;
  // a host named for the product it runs ("CAIVA production PostgreSQL") shows that product
  if (String(a.asset_type || '').toLowerCase() !== 'application' && brandLogoFile('software', null, a.name)) return { kind: 'software', id: null, name: a.name || '' };
  if (String(a.asset_type || '').toLowerCase() === 'application') return { kind: 'software', id: x.software_key ?? x.os_normalized ?? null, name: String(a.name || '').split(' @ ')[0] };
  if (/cloud/.test(String(a.asset_type || '').toLowerCase())) return { kind: 'cloud', id: x.vendor ?? x.cloud_provider ?? null, name: a.name || '' };
  const os = [x.os_family, x.os_version, x.os_normalized].filter(Boolean).join(' ');
  return os ? { kind: 'os', id: os, name: os } : null;
}
const typeKey = (a: ITAsset) => (a.asset_type || '').toLowerCase().replace(/[ _-]/g, '');
// a tracked software asset (nested under its host) reads "Software · <kind>"; display only, its lane is unchanged
const SW_KIND: [RegExp, string][] = [
  [/chrome|\bedge\b|firefox|safari|opera|brave|browser/i, 'Browser'],
  [/postgres|mysql|mariadb|sql server|mssql|oracle|mongo|redis|sqlite|db2/i, 'Database'],
  [/nginx|apache|iis|tomcat|httpd|jboss|weblogic/i, 'Web server'],
  [/\bgit\b|python|node\.?js|java|jdk|visual studio|vs ?code|docker|npm/i, 'Developer tool'],
];
const laneLabel = (a: ITAsset): string => {
  if (String(a.asset_type || '').toLowerCase() === 'application' && (a as any).parent_asset_id) {
    const k = `${(a as any).os_normalized || ''} ${a.name || ''}`;
    return `Software · ${SW_KIND.find(([re]) => re.test(k))?.[1] ?? 'App'}`;
  }
  const l = laneOf(a);
  if (l !== 'host') return LANE_LABEL[l];
  // agents run on Windows, Linux and macOS — label from the reported OS, not the agent
  const os = String((a as any).os_family || '').toLowerCase();
  if (os.includes('win')) return 'Host · Windows';
  if (os.includes('linux') || os.includes('ubuntu') || os.includes('rhel')) return 'Host · Linux';
  if (os.includes('mac') || os.includes('darwin')) return 'Host · macOS';
  if (a.platform_kind === 'server') return 'Host · Server';
  return 'Host';
};
const canConnect = (a: ITAsset) => !!a.host_name && a.discovery_state !== 'unmanaged';
// Scan lane, discovery mode (easm / credential / uncredential) and agent-managed come from
// @/lib/interactive/assetBasis — the ONE rule set the register, its tiles and the drill drawer share.
/** Headline numbers count on the rolled-up basis: one registrable domain = one asset. */
const R: Filters = { rollup: '1' };
const MIX = [['Critical', 'critical', '#C2453F'], ['High', 'high', '#DB7B45'], ['Medium', 'medium', '#E0AF33'], ['Low', 'low', '#005B96']] as const;
/** A headline number: click = the assets behind it, Ctrl+click = filter the page, right-click = menu, hover = peek. */
function Num({ f, n, label, color, small }: { f: Filters; n: number; label: string; color?: string; small?: boolean }) {
  return (
    <Drill entity="assets" filters={f} count={n} label={label} variant="text" className="border-0 bg-transparent p-0"
      style={small ? { font: 'inherit', color: 'inherit' } : { fontSize: 17, fontWeight: 600, color: color ?? 'var(--ink)' }}>
      <span className="num">{n}</span>
    </Drill>
  );
}
/** A "needs attention" chip — same control, styled as the ribbon's amber pill. */
function Att({ f, n, label, hot, children }: { f: Filters; n: number; label: string; hot?: boolean; children: React.ReactNode }) {
  return (
    <Drill entity="assets" filters={f} count={n} label={label} variant="none" className="att"
      style={hot ? { background: '#FBD5D5', borderColor: '#E7A3A3', color: '#B42318' } : undefined}>
      {n} {children}
    </Drill>
  );
}
const MODE_LABEL: Record<'all' | 'easm' | 'credential' | 'uncredential' | 'agent' | 'pci', string> = { all: 'All', easm: 'EASM', credential: 'Credential', uncredential: 'Uncredential', agent: 'Agent', pci: 'PCI' };

const TILE: Record<string, { bg: string; fg: string }> = {
  application: { bg: '#DBE8FA', fg: '#28578F' }, infrastructure: { bg: '#CFF2E7', fg: '#014A81' },
  data: { bg: '#F6E7C2', fg: '#8A5A0C' }, cloud: { bg: '#E0DAF6', fg: '#5A45B5' }, thirdparty: { bg: '#F6E7C2', fg: '#8A5A0C' },
  repository: { bg: '#D9E7E3', fg: '#0B6B4F' },
};
const CRIT: Record<string, { bg: string; fg: string }> = {
  critical: { bg: '#F7D8D8', fg: '#A32B2B' }, high: { bg: '#F6E7C2', fg: '#8A5A0C' },
  medium: { bg: '#E4E9ED', fg: '#55606D' }, low: { bg: '#D3EEE1', fg: '#186A49' },
};
const CRIT_ORDER: Record<string, number> = { critical: 4, high: 3, medium: 2, low: 1 };

// Uniform pill — nowrap + flex:none so a row's tag line never wraps and every
// row stays the same height (was: verbose tags wrapping unevenly).
const chip = (bg: string, fg: string): React.CSSProperties => ({ background: bg, color: fg, borderRadius: 999, padding: '1px 7px', fontSize: 9, fontWeight: 600, whiteSpace: 'nowrap', flex: 'none' });
const td: React.CSSProperties = { padding: '9px 10px', borderBottom: '1px solid #F0F3F5', color: '#3A4653', verticalAlign: 'middle' };
// Empty cell — quiet, so sparse ownership columns don't shout across the row.
const none = (t = '—') => <span style={{ color: '#C4CCD3', fontWeight: 400 }}>{t}</span>;
// The ownership/context group sits at the end, set off by a hairline.
const ctxTd: React.CSSProperties = { ...td, borderLeft: '1px solid #EEF1F3' };
// Prominent header bar — brand blue, bold white (owner ask). Sticky over the body.
const th: React.CSSProperties = { textAlign: 'left', padding: '9px 10px', borderBottom: '1px solid #0A4C84', fontSize: 11, textTransform: 'uppercase', letterSpacing: '.04em', color: '#fff', fontWeight: 700, position: 'sticky', top: 0, background: '#005B96', zIndex: 1, whiteSpace: 'nowrap' };
// Clamp wide free-text cells so all columns fit one view without a right-scroll.
const clip: React.CSSProperties = { maxWidth: 128, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' };
// Sortable columns — click a header to sort by it (replaces the old Sort select).
const HEADS: { key: string; label: string; sortable: boolean }[] = [
  { key: 'name', label: 'Asset', sortable: true },
  { key: 'type', label: 'Type', sortable: true },
  { key: 'crit', label: 'Criticality', sortable: true },
  { key: 'cia', label: 'CIA', sortable: false },
  { key: 'scan', label: 'Last scan', sortable: true },
  { key: 'value', label: 'Value', sortable: true },
  { key: 'status', label: 'Status', sortable: true },
  { key: 'changes', label: 'Changes', sortable: false },
];
// Owner · Department · Data Class · Business Function share ONE column at the end —
// mostly unset on discovered assets, so four empty columns became one quiet cell.
const HEAD_OWN = { key: 'owner', label: 'Ownership', sortable: true };
const SORTERS: Record<string, (a: ITAsset, b: ITAsset) => number> = {
  name: (a, b) => (a.name || '').localeCompare(b.name || ''),
  type: (a, b) => laneLabel(a).localeCompare(laneLabel(b)),
  owner: (a, b) => (a.owner_name || '').localeCompare(b.owner_name || ''),
  crit: (a, b) => (CRIT_ORDER[critOf(a)] || 0) - (CRIT_ORDER[critOf(b)] || 0),
  scan: (a, b) => new Date(a.last_seen_at || 0).getTime() - new Date(b.last_seen_at || 0).getTime(),
  value: (a, b) => (a.valuation || a.purchase_cost || 0) - (b.valuation || b.purchase_cost || 0),
  status: (a, b) => (a.status || '').localeCompare(b.status || ''),
};
const TEXT_SORTS = new Set(['name', 'type', 'owner', 'status']);

// ── EASM subdomain roll-up ──────────────────────────────────────────────────
// registrableDomain (apex) is the full Public Suffix List, imported from @/lib/domains.
const dnsName = (a: any) => (a.fqdn || a.host_name || a.name || '').toLowerCase().replace(/\.$/, '').trim();
const isExternalRow = (a: any) => !!(a.internet_facing || a.origin_source === 'easm' || a.last_seen_source === 'external');

export default function InventoryRedesign(p: Props) {
  const assets = p.assets || [];
  // Everything that filters or sorts the register lives in the URL (shareable, Back/Forward work):
  //   ?f.<facet>=  the assets entity's filters — what "Open in register" and other pages send
  //   ?f.q= ?f.match=  search text + "Match on" fields      ?r.sort= ?r.view=  this page's own controls
  // The page cross-filter (?pf.*, Ctrl+click on a tile) applies on top.
  const sp = useSearchParams();
  const f = useUrlFilters('f');
  const r = useUrlFilters('r');
  const pf = usePageFilters();
  const [search, setSearch] = useUrlSmartSearch('f');
  const tab: 'reg' | 'ins' = r.text('view') === 'ins' ? 'ins' : 'reg';
  const setTab = (v: 'reg' | 'ins') => r.set('view', v === 'ins' ? 'ins' : null);
  const sortRaw = r.text('sort') || '-crit';
  const sort = sortRaw.replace(/^-/, ''), dir: 1 | -1 = sortRaw.startsWith('-') ? -1 : 1;
  // Legacy deep links (?view=stale, ?scan_mode=easm, ?scan_depth=surface) -> the f.* filter they meant.
  useEffect(() => {
    const view = sp?.get('view') || '', sm = sp?.get('scan_mode') || '', depth = sp?.get('scan_depth') || '';
    if (!view && !sm && !depth) return;
    const legacy: Filters = {
      ...(LANE_LABEL[view] ? { lane: view } : {}),
      ...(['critical', 'high', 'medium', 'low'].includes(view) ? { criticality: view } : {}),
      ...(view === 'external' || view === 'internal' ? { side: view } : {}),
      ...({ internet: { internet_facing: '1' }, cde: { pci: '1' }, unowned: { owned: '0' }, needcia: { assessed: '0' }, stale: { stale: '1' }, vulns: { has_findings: '1' } } as Record<string, Filters>)[view],
      ...(['easm', 'credential', 'uncredential'].includes(sm) ? { scan_mode: sm } : sm === 'agent' ? { agent: '1' } : sm === 'agentless' ? { scan_mode: 'credential', agent: '0' } : {}),
      ...(depth === 'surface' ? { scan_mode: 'uncredential' } : {}),
    };
    updateUrl((p) => { ['view', 'scan_mode', 'scan_depth'].forEach((k) => p.delete(k)); writeNs(p, 'f', { ...legacy, ...f.filters }); }, 'replace');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // The toolbar selects are views of f.* (one value each); `mode` folds scan_mode + agent into the old five options.
  const one = (k: string) => (f.list(k).length === 1 && !f.list(k)[0].startsWith('!') ? f.list(k)[0] : '');
  const fType = one('lane'), fCrit = one('criticality'), fStatus = one('status'), fRep = one('reported_by');
  const mode = f.bool('agent') === true ? 'agent' : one('scan_mode') === 'credential' && f.bool('agent') === false ? 'agentless' : one('scan_mode') || 'all';
  const setMode = (v: string) => f.patch({
    scan_mode: v === 'agentless' ? 'credential' : ['easm', 'credential', 'uncredential'].includes(v) ? v : null,
    agent: v === 'agent' ? '1' : v === 'agentless' ? '0' : null,
  });
  const [sel, setSel] = useState<Set<number>>(new Set());
  const openApex = useMemo(() => new Set(r.list('open')), [r]);
  const setOpenApex = (fn: (s: Set<string>) => Set<string>) => { const n = fn(new Set(openApex)); r.set('open', n.size ? Array.from(n).join(',') : null, 'replace'); };

  const ov = useQuery({
    queryKey: [...SCORECARD_QUERY_KEYS.assets],
    queryFn: async () => { try { return (await apiClient.get('/assets/inventory-overview')).data as any; } catch { return null; } },
  });
  const router = useRouter();
  // Per-asset recent-change counts (30d) for the Changes column → click-through to history.
  const changeSummaryQ = useQuery({
    queryKey: ['asset-change-summary', 30],
    queryFn: async () => { try { return (await entityExtrasApi.assetChangeSummary(30)).data.items; } catch { return {} as Record<string, { count: number; last_at: string | null }>; } },
  });
  const changeSummary: Record<string, { count: number; last_at: string | null }> = changeSummaryQ.data || {};

  const score: number | null = ov.data?.performance?.score ?? null;
  const grade: string | null = ov.data?.performance?.grade ?? null;
  const openVulns: number = ov.data?.counts?.open_vulnerabilities ?? 0;

  // Advisory exposure — assets matched to a security advisory CVE (verdict=affected).
  // Read-only: no scanning, just the durable applicability rows. [[ava backend owns the data]]
  const adv = useQuery({
    queryKey: ['advisories', 'affected-assets'],
    queryFn: async () => { try { return (await apiClient.get('/advisories/affected-assets')).data as any; } catch { return null; } },
  });
  const affected = useMemo(() => {
    const m = new Map<number, number>();
    for (const g of (adv.data?.assets || [])) m.set(g.asset_id, (g.items || []).length);
    return m;
  }, [adv.data]);

  // Rows = the page's own asset list (so optimistic edits show at once) joined with the estate tags.
  const tagsQ = useQuery({ queryKey: ['assets', 'estate-tags'], queryFn: fetchEstateTags, staleTime: 30_000 });
  const all = useMemo(() => withTags(assets, tagsQ.data, affected), [assets, tagsQ.data, affected]);
  // owner 2026-12-07: deleting an apex domain deletes the subdomains folded under it (from every row, not only the
  // filtered ones), so they never resurface as top-level rows
  const subsOf = (a: ITAsset): number[] => {
    const n = dnsName(a);
    if (!n || !isExternalRow(a) || registrableDomain(n) !== n) return [];
    return all.filter((x) => x.id !== a.id && isExternalRow(x) && dnsName(x) !== n && registrableDomain(dnsName(x)) === n).map((x) => x.id);
  };
  const deleteRow = (a: ITAsset) => {
    const subs = subsOf(a);
    if (!subs.length || !p.onBulkDelete) { p.onDelete(a); return; }
    if (confirm(`Delete ${a.name} and its ${subs.length} subdomain${subs.length > 1 ? 's' : ''}? This can't be undone.`)) p.onBulkDelete([a.id, ...subs]);
  };
  const deleteSelected = (ids: number[]) => {
    const subs = Array.from(new Set(ids.flatMap((id) => { const a = all.find((x) => x.id === id); return a ? subsOf(a) : []; }))).filter((id) => !ids.includes(id));
    if (confirm(`Delete ${ids.length} asset(s)${subs.length ? ` and ${subs.length} subdomain(s) under them` : ''}? This can't be undone.`)) p.onBulkDelete!([...ids, ...subs]);
  };
  // The count rule: a number = the rows the shared basis returns for (page cross-filter, overridden by
  // that number's own datum) — exactly what its drill opens. Headline numbers are on the rolled-up
  // basis (one registrable domain = one asset), so their datum carries rollup=1.
  // "Reported by" choices = the connectors that actually report something here, with their asset counts.
  const reporterOpts = useMemo(() => {
    const m = new Map<string, { label: string; n: number }>();
    for (const a of all) for (const r of a.reported_by ?? []) {
      const k = String(r.provider).toLowerCase();
      m.set(k, { label: r.label || r.provider, n: (m.get(k)?.n ?? 0) + 1 });
    }
    return [...m.entries()].sort((x, y) => y[1].n - x[1].n).map(([value, { label, n }]) => ({ value, label: `${label} (${n})` }));
  }, [all]);
  const c = useMemo(() => {
    const n = (datum: Filters) => applyAssetFilters(all, merge(pf.filters, { ...R, ...datum })).length;
    return {
      total: n({}), external: n({ side: 'external' }), internal: n({ side: 'internal' }),
      critical: n({ criticality: 'critical' }), cde: n({ pci: '1' }), internet: n({ internet_facing: '1' }),
      unowned: n({ owned: '0' }), needcia: n({ assessed: '0' }), stale: n({ stale: '1' }),
      easmN: n({ scan_mode: 'easm' }), credN: n({ scan_mode: 'credential' }), agentlessN: n({ scan_mode: 'credential', agent: '0' }),
      uncredN: n({ scan_mode: 'uncredential' }), agentN: n({ agent: '1' }),
      byLane: (k: string) => n({ lane: k }), withVulns: n({ has_findings: '1' }), advisory: n({ advisory: '1' }),
      mix: { critical: n({ criticality: 'critical' }), high: n({ criticality: 'high' }), medium: n({ criticality: 'medium' }), low: n({ criticality: 'low' }) },
    };
  }, [all, pf.filters]);

  const eff = useMemo(() => merge(pf.filters, f.filters), [pf.filters, f.filters]);
  // a risk-band filter (it travels here from Risk Posture) needs the risk engine's bands: loaded only then
  const bandsQ = useQuery({ queryKey: ['assets', 'risk-bands'], queryFn: fetchRiskBands, enabled: !!eff.band, staleTime: 60_000 });
  const rows = useMemo(() => {
    const cmp = SORTERS[sort] || SORTERS.crit;
    return [...applyAssetFilters(all, eff)].sort((a, b) => cmp(a, b) * dir);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- bandsQ.data: re-filter when the bands arrive
  }, [all, eff, sort, dir, bandsQ.data]);
  // Click a header: same column flips direction, a new column sorts text A→Z and
  // metrics high→low by default.
  const sortBy = (k: string) => r.set('sort', sort === k ? (dir === 1 ? `-${k}` : k) : TEXT_SORTS.has(k) ? k : `-${k}`);
  const headCell = (h: { key: string; label: string; sortable: boolean }, divider = false) => (
    <th key={h.key} style={{ ...th, cursor: h.sortable ? 'pointer' : 'default', userSelect: 'none', ...(divider ? { borderLeft: '1px solid rgba(255,255,255,.22)' } : null) }}
      onClick={h.sortable ? () => sortBy(h.key) : undefined}
      title={h.sortable ? `Sort by ${h.label}` : undefined}>
      {h.label}{sort === h.key ? <span style={{ marginLeft: 4 }}>{dir === -1 ? '▾' : '▴'}</span> : null}
    </th>
  );

  // Nest external subdomains under their apex, and software tracked as an asset under its host (parent_asset_id;
  // key "host:<id>"). A parent row gets a ▸ toggle + an "N subs" / "N software" badge; children are inserted right
  // after it only when it's expanded. Children are still register rows: every count and filter is unchanged.
  // a search that hits a host's installed software opens that host's software list, filtered to the hits
  const swQ = search.matchOn.length && !search.matchOn.includes('software') ? '' : search.q.trim();
  const { orderedRows, subCount, childApexOf, hiddenSubs } = useMemo(() => {
    const present = new Map<string, any>();
    for (const a of rows) { const n = dnsName(a); if (n && isExternalRow(a)) present.set(n, a); }
    const kids = new Map<string, any[]>();
    const childOf = new Map<number, string>();
    for (const a of rows) {
      if (!isExternalRow(a)) continue;
      const name = dnsName(a); const apex = registrableDomain(name);
      if (!apex || name === apex || !present.has(apex)) continue;
      const arr = kids.get(apex) ?? []; arr.push(a); kids.set(apex, arr); childOf.set(a.id, apex);
    }
    const ids = new Set(rows.map((a) => a.id));
    for (const a of rows) {
      const pid = (a as any).parent_asset_id;
      if (childOf.has(a.id) || !pid || !ids.has(pid) || String(a.asset_type || '').toLowerCase() !== 'application') continue;
      const k = `host:${pid}`;
      const arr = kids.get(k) ?? []; arr.push(a); kids.set(k, arr); childOf.set(a.id, k);
    }
    const counts = new Map<string, number>();
    kids.forEach((arr, apex) => counts.set(apex, arr.length));
    const display: any[] = [];
    let hidden = 0;
    for (const a of rows) {
      if (childOf.has(a.id)) continue;
      display.push(a);
      for (const g of [dnsName(a), `host:${a.id}`]) {
        if (!kids.has(g)) continue;
        if (openApex.has(g)) for (const k of kids.get(g)!) display.push(k);
        else if (!g.startsWith('host:')) hidden += kids.get(g)!.length;
      }
      // software on the host that is not an asset yet: listed under it at once, never counted (owner 2026-12-07)
      const swHit = !!swQ && ((a as any).software_names ?? []).some((n: string) => matches(swQ, n));
      if ((openApex.has(`host:${a.id}`) || swHit) && ((a as any).software_untracked ?? 0) > 0) display.push({ __untracked: a, q: swHit ? swQ : '' });
    }
    return { orderedRows: display, subCount: counts, childApexOf: childOf, hiddenSubs: hidden };
  }, [rows, openApex, swQ]);

  const sColor = score == null ? '#78838F' : score >= 80 ? '#186A49' : score >= 55 ? '#8A5A0C' : '#A32B2B';
  const sBg = score == null ? '#E4E9ED' : score >= 80 ? '#D3EEE1' : score >= 55 ? '#F6E7C2' : '#F7D8D8';
  // Bar fill grades with the score (bold, saturated), instead of one fixed
  // mustard for every grade — a "poor" score reads red, "fair" amber, "strong" green.
  const sGrad = score == null ? 'linear-gradient(90deg,#C3CBD3,#D3DAE0)'
    : score >= 80 ? 'linear-gradient(90deg,#1B6E4B,#26A56E)'
    : score >= 55 ? 'linear-gradient(90deg,#B77712,#E8A21C)'
    : 'linear-gradient(90deg,#A32B2B,#DB4A4A)';
  const gradeLbl = grade || (score == null ? '—' : score >= 80 ? 'STRONG' : score >= 55 ? 'FAIR' : 'WEAK');
  const scorePct = score == null ? 0 : Math.round(score);

  const toggle = (id: number) => setSel((prev) => { const n = new Set(prev); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const allChecked = rows.length > 0 && rows.every((r) => sel.has(r.id));
  const selIds = Array.from(sel);


  const lastScan = (a: ITAsset) => {
    if (!a.last_seen_at) return <span className="mono" style={{ color: '#A32B2B', fontWeight: 600 }}>Never</span>;
    const d = Math.floor((Date.now() - new Date(a.last_seen_at).getTime()) / 864e5);
    const l = d <= 0 ? 'today' : d < 365 ? `${d}d ago` : `${Math.floor(d / 365)}y ago`;
    return <span className="mono" style={{ color: d > 30 ? '#A32B2B' : '#3A4653' }}>{l}</span>;
  };
  const val = (a: ITAsset) => {
    const v = a.valuation || a.purchase_cost;
    if (!v) return <span style={{ color: '#B4BDC6' }}>—</span>;
    return <span className="num">{v >= 1e6 ? `$${(v / 1e6).toFixed(1)}M` : v >= 1e3 ? `$${Math.round(v / 1e3)}K` : `$${Math.round(v)}`}</span>;
  };

  // zoom 0.8 matches the Vulnerability Register's house-compact scale.
  return (
    <div className="inv2 fade" style={{ fontSize: 13.5, zoom: 0.8 }}>
      {/* PAGE HEAD — parent now renders the common title + toggle header, so this
          is skipped when embedded (hideHead) to avoid a duplicate heading. */}
      {!p.hideHead && (
        <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 16, marginBottom: 18, flexWrap: 'wrap' }}>
          <div>
            <h1 style={{ fontSize: 19, letterSpacing: '-.025em' }}>IT Asset Inventory</h1>
            <div style={{ fontSize: 12.5, color: 'var(--muted)', marginTop: 5, display: 'flex', alignItems: 'center', gap: 7 }}><span style={{ width: 6, height: 6, borderRadius: '50%', background: 'var(--ac)' }} />Authoritative ownership, valuation &amp; assurance coverage · {c.total} assets</div>
          </div>
          <div style={{ display: 'flex', gap: 9, alignItems: 'center', flexWrap: 'wrap' }}>
            <select className="sel"><option>Last 30 days</option><option>Last 7 days</option><option>This quarter</option></select>
            <button className="btn"><Download size={15} />Export</button>
            {p.canCreate && <button className="btn btn-pri" onClick={p.onAdd}><Plus size={15} />Add asset</button>}
          </div>
        </div>
      )}

      {/* INSIGHT RIBBON — 3-column grid */}
      <section className="card ribbon">
        <div className="rib-score">
          <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, marginBottom: 5 }}><span style={{ fontSize: 12, color: 'var(--muted)', fontWeight: 500 }}>Inventory score</span><b className="num" style={{ fontSize: 15, fontWeight: 600 }}>{score == null ? '—' : <Drill entity="scoreGaps" scope="none" filters={{ section: 'all' }} label="Inventory score: the assets pulling it down, with the reason per asset" variant="text" as="span">{scorePct}</Drill>}</b><span style={{ fontSize: 10.5, color: '#8A95A1' }}>/ 100</span><span style={{ fontSize: 10, fontWeight: 700, letterSpacing: '.09em', padding: '2px 9px', borderRadius: 999, background: sBg, color: sColor }}>{gradeLbl}</span></div>
          <div style={{ position: 'relative', height: 9, borderRadius: 999, background: '#EAEEF1' }}><i className="grow" style={{ display: 'block', height: '100%', width: scorePct + '%', borderRadius: 999, background: sGrad }} /><span style={{ position: 'absolute', top: -4, left: '85%', width: 2, height: 17, background: '#0F1F2B', borderRadius: 2 }} /></div>
          <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 10.5, color: 'var(--faint)', marginTop: 6 }}><span>Weighted across 7 dimensions</span><span>target 85</span></div>
        </div>
        <div className="rib-tot">
          <div><div style={{ fontSize: 11.5, color: 'var(--muted)', fontWeight: 500 }}>Total assets</div><div style={{ margin: '3px 0' }}><Num f={R} n={c.total} label="All assets" /></div>
            <div style={{ fontSize: 10.5, color: 'var(--faint)' }}><Num small f={{ ...R, side: 'internal' }} n={c.internal} label="Internal assets" /> internal · <Num small f={{ ...R, side: 'external' }} n={c.external} label="External assets" /> external</div></div>
          <div><div style={{ fontSize: 11.5, color: 'var(--muted)', fontWeight: 500 }}>Critical</div><div style={{ margin: '3px 0' }}><Num f={{ ...R, criticality: 'critical' }} n={c.critical} label="Critical assets" color="#A32B2B" /></div><div style={{ fontSize: 10.5, color: 'var(--faint)' }}>highest tier</div></div>
          <div><div style={{ fontSize: 11.5, color: 'var(--muted)', fontWeight: 500 }}>PCI scope</div><div style={{ margin: '3px 0' }}><Num f={{ ...R, pci: '1' }} n={c.cde} label="Assets in PCI scope" color="#28578F" /></div><div style={{ fontSize: 10.5, color: 'var(--faint)' }}>marked PCI</div></div>
        </div>
        <div className="rib-att">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}><AlertTriangle size={16} style={{ color: '#8A5A0C' }} /><span style={{ fontSize: 12, color: '#7A4E0A', fontWeight: 500 }}>Needs attention</span><span style={{ marginLeft: 'auto' }}><TileMenu entity="assets" filters={R} title="Assets needing attention" /></span></div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 6 }}>
            <Att f={{ ...R, has_findings: '1' }} n={c.withVulns} label="Domains with open findings (one row per domain, like every count in this ribbon)">domains with vulns</Att>
            <Att f={{ ...R, owned: '0' }} n={c.unowned} label="Assets without an owner">unowned</Att>
            <Att f={{ ...R, assessed: '0' }} n={c.needcia} label="Assets without a CIA assessment">unassessed</Att>
            <Att f={{ ...R, stale: '1' }} n={c.stale} label="Assets not seen for 30+ days">stale</Att>
            <Att f={{ ...R, advisory: '1' }} n={c.advisory} label="Assets hit by at least one published advisory (each row's tag counts the advisories on that asset)" hot={c.advisory > 0}>{c.advisory === 1 ? 'asset' : 'assets'} hit by advisories</Att>
          </div>
        </div>
      </section>

      {/* WORKSPACE */}
      {/* Sidebar removed — its View/Type filters moved to the top bar dropdown
          below so the register gets the full width. */}
      <div>
        <div style={{ minWidth: 0 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 14, flexWrap: 'wrap' }}>
            <div className="segwrap">
              <button className={'seg' + (tab === 'reg' ? ' on' : '')} onClick={() => setTab('reg')}>Register</button>
              <button className={'seg' + (tab === 'ins' ? ' on' : '')} onClick={() => setTab('ins')}>Insights</button>
            </div>
            {/* owner 2026-12-07: ONE Filters button. Type, criticality, status and scan (unchanged dropdowns) sit at the top of
                the search bar's Filters panel, above its other facets; its count includes them. Internet-facing and PCI stay chips. */}
            <SmartSearch entity="assets" value={search} onChange={setSearch} placeholder="Search assets…  ( / )" chips={false} className="min-w-[260px] flex-1"
              panelTopActive={[fType, fCrit, fStatus, fRep].filter(Boolean).length + (mode !== 'all' ? 1 : 0)}
              panelTop={<FilterGrid active={[fType, fCrit, fStatus, fRep].filter(Boolean).length + (mode !== 'all' ? 1 : 0) > 0}
                onClear={() => { updateUrl((u) => { for (const k of ['lane', 'criticality', 'status', 'reported_by']) u.delete(`f.${k}`); }); setMode('all'); setSel(new Set()); }}>
              <FilterField label="Type">
                <FilterSelect title="Filter by type (scan lane)" value={fType} onChange={(v) => f.set('lane', v || null)}
              options={[
                { value: '', label: `All types (${c.total})` },
                { value: 'web', label: `External / Web (${c.byLane('web')})` },
                { value: 'host', label: `Host (${c.byLane('host')})` },
                { value: 'database', label: `Database (${c.byLane('database')})` },
                { value: 'ad', label: `Active Directory (${c.byLane('ad')})` },
                { value: 'cloud', label: `Cloud (${c.byLane('cloud')})` },
                { value: 'repo', label: `Code / Repo (${c.byLane('repo')})` },
                { value: 'container', label: `Container / K8s (${c.byLane('container')})` },
              ]} />
              </FilterField>
              <FilterField label="Criticality">
                <FilterSelect title="Filter by criticality" value={fCrit} onChange={(v) => f.set('criticality', v || null)}
              options={[
                { value: '', label: 'All criticality' },
                { value: 'critical', label: `Critical (${c.mix.critical})` },
                { value: 'high', label: `High (${c.mix.high})` },
                { value: 'medium', label: `Medium (${c.mix.medium})` },
                { value: 'low', label: `Low (${c.mix.low})` },
              ]} />
              </FilterField>
              <FilterField label="Status">
                <FilterSelect title="Filter by status" value={fStatus} onChange={(v) => f.set('status', v || null)}
              options={[
                { value: '', label: 'All status' },
                { value: 'active', label: 'Active' },
                { value: 'inactive', label: 'Inactive' },
                { value: 'decommissioned', label: 'Decommissioned' },
              ]} />
              </FilterField>
              <FilterField label="Reported by">
                <FilterSelect title="Filter by the connector that reports the asset" value={fRep} onChange={(v) => f.set('reported_by', v || null)}
              options={[{ value: '', label: 'Any source' }, ...reporterOpts]} />
              </FilterField>
              <FilterField label="Scan">
                <FilterSelect title="Filter by scan posture" value={mode} onChange={(v) => { setMode(v); setSel(new Set()); }}
              options={[
                { value: 'all', label: `All scans (${c.total})` },
                { value: 'easm', label: `EASM · external (${c.easmN})` },
                { value: 'credential', label: `Credentialed (${c.credN})` },
                { value: 'agentless', label: `Agentless (${c.agentlessN})` },
                { value: 'agent', label: `Agent (${c.agentN})` },
                { value: 'uncredential', label: `Uncredentialed (${c.uncredN})` },
              ]} />
              </FilterField>
              </FilterGrid>} />
            <button type="button" className={'fchip' + (f.bool('internet_facing') ? ' on' : '')} onClick={() => f.set('internet_facing', f.bool('internet_facing') ? null : '1')} title="Internet-facing only">Internet-facing ({c.internet})</button>
            <button type="button" className={'fchip' + (f.bool('pci') ? ' on' : '')} onClick={() => f.set('pci', f.bool('pci') ? null : '1')} title="PCI scope only">PCI scope ({c.cde})</button>
            <SavedViews scope="assets.register" current={{ f: f.filters, r: r.filters }}
              onApply={(v) => updateUrl((u) => { writeNs(u, 'f', (v.f ?? {}) as Filters); writeNs(u, 'r', (v.r ?? {}) as Filters); })} />
          </div>

          {/* compare mode lives in the URL (?r.compare=<ids>), so a copied link reopens the same comparison */}
          {r.list('compare').length >= 2 && <AssetCompare assets={r.list('compare').map((id) => all.find((a) => String(a.id) === id)).filter((a): a is typeof all[number] => !!a)} onClose={() => r.set('compare', null)} />}
          <FilterChips entity="assets" label="Page filtered by" floating />
          {Object.keys(f.filters).length > 0 && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, margin: '-6px 0 8px', fontSize: 12, color: 'var(--muted)' }}>
              <FilterChips entity="assets" filters={Object.fromEntries(Object.entries(f.filters).filter(([k]) => !notAppliedKeys('assets', f.filters).includes(k)))} onRemove={(k) => f.set(k, null)} onClear={() => f.clear()} />
              <NotApplied entity="assets" filters={f.filters} onRemove={(k) => f.set(k, null)} />
            </div>
          )}
          {tab === 'reg' ? (
            <div className="card fade" style={{ display: 'flex', flexDirection: 'column' }}>
              {selIds.length > 0 && (
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '10px 16px', background: '#22303B', color: '#fff', fontSize: 12 }}>
                  <b style={{ marginRight: 6 }}>{selIds.length} selected</b>
                  {selIds.length >= 2 && <button className="bulkb" data-compare-open title={`Key figures side by side (up to ${COMPARE_MAX})`} onClick={() => r.set('compare', selIds.slice(0, COMPARE_MAX).join(','))}>Compare</button>}
                  {p.onBulkConnect && <button className="bulkb" onClick={() => p.onBulkConnect!(rows.filter((r) => sel.has(r.id) && canConnect(r)).map((r) => r.id))}>Connect</button>}
                  {p.onBulkUpdate && p.canEdit && (['critical', 'high', 'medium', 'low'] as const).map((k) => <button key={k} className="bulkb" onClick={() => p.onBulkUpdate!(selIds, { criticality: k })}>Set {k[0].toUpperCase() + k.slice(1)}</button>)}
                  {p.onBulkUpdate && p.canEdit && <button className="bulkb" onClick={() => p.onBulkUpdate!(selIds, { cde_environment: true })}>Mark PCI</button>}
                  {p.onBulkUpdate && p.canEdit && <button className="bulkb" onClick={() => p.onBulkUpdate!(selIds, { cde_environment: false })}>Remove PCI</button>}
                  {p.onBulkUpdate && p.canEdit && <button className="bulkb" onClick={() => p.onBulkUpdate!(selIds, { ephi_environment: true })}>Mark HIPAA</button>}
                  {p.onBulkUpdate && p.canEdit && <button className="bulkb" onClick={() => p.onBulkUpdate!(selIds, { ephi_environment: false })}>Remove HIPAA</button>}
                  {p.onBulkDelete && p.canDelete && <button className="bulkb danger" onClick={() => deleteSelected(selIds)}>Delete</button>}
                  <span style={{ flex: 1 }} /><button className="bulkb" onClick={() => setSel(new Set())}>Deselect all</button>
                </div>
              )}
              <div>
                {mode === 'uncredential' ? (
                  <UncredentialView rows={rows} onOpen={p.onView} />
                ) : (
                <StickyTable tableStyle={{ width: '100%', borderCollapse: 'collapse', fontSize: 12, tableLayout: 'auto' }} head={<tr>
                    <th style={{ ...th, width: 34 }}><input type="checkbox" checked={allChecked} onChange={(e) => setSel(e.target.checked ? new Set(rows.map((r) => r.id)) : new Set())} style={{ accentColor: '#fff', width: 15, height: 15 }} /></th>
                    {HEADS.map((h) => headCell(h))}
                    <th style={{ ...th, width: 34 }}>PCI</th>
                    <th style={{ ...th, width: 44 }}>HIPAA</th>
                    {headCell(HEAD_OWN, true)}
                    <th style={{ ...th, width: 34 }}></th>
                  </tr>}>
                    {p.loading ? (
                      <tr><td colSpan={13} style={{ ...td, textAlign: 'center', color: '#78838F', padding: 26 }}>Loading…</td></tr>
                    ) : rows.length === 0 ? (
                      <tr><td colSpan={13} style={{ ...td, textAlign: 'center', color: '#78838F', padding: 26 }}>No assets match this view.</td></tr>
                    ) : orderedRows.map((a) => {
                      if (a.__untracked) return <UntrackedSoftwareRows key={`untracked-${a.__untracked.id}`} host={a.__untracked} cols={13} canTrack={!!p.canCreate} q={a.q} />;
                      const tl = TILE[typeKey(a)] || { bg: '#E4E9ED', fg: '#78838F' };
                      const ck = CRIT[critOf(a)];
                      const st = (a.status || '').toLowerCase();
                      const stMap: Record<string, { c: string; l: string }> = { active: { c: '#005B96', l: 'Active' }, inactive: { c: '#AEB6BF', l: 'Inactive' }, decommissioned: { c: '#C2542E', l: 'Decommissioned' } };
                      const gKey = subCount.has(dnsName(a)) ? dnsName(a) : `host:${a.id}`;
                      const nTracked = subCount.get(gKey) || 0;
                      const isHost = gKey.startsWith('host:');
                      const nUntracked = isHost ? ((a as any).software_untracked ?? 0) : 0;
                      const nSubs = nTracked + nUntracked;
                      const isChild = childApexOf.has(a.id);
                      const apexOpen = openApex.has(gKey);
                      return (
                        <tr key={a.id} style={{ cursor: 'pointer' }} className="rrow" data-group-child={childApexOf.get(a.id)} onClick={() => p.onView(a)}>
                          <td style={td} onClick={(e) => e.stopPropagation()}><input type="checkbox" checked={sel.has(a.id)} onChange={() => toggle(a.id)} style={{ accentColor: '#014A81', width: 15, height: 15 }} /></td>
                          <td style={td}>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 11, paddingLeft: isChild ? 24 : 0 }}>
                              {nSubs > 0 ? (
                                <button type="button" title={(apexOpen ? 'Collapse' : 'Expand') + (isHost ? ' the software on this host' : ' subdomains')}
                                  aria-label={(apexOpen ? 'Collapse' : 'Expand') + (isHost ? ` the software on ${a.name}` : ` the subdomains of ${a.name}`)} aria-expanded={apexOpen} data-group-toggle={gKey}
                                  onClick={(e) => { e.stopPropagation(); setOpenApex((s) => { const n = new Set(s); if (n.has(gKey)) n.delete(gKey); else n.add(gKey); return n; }); }}
                                  style={{ width: 18, height: 18, flex: 'none', border: 'none', background: 'transparent', cursor: 'pointer', color: '#78838F', fontSize: 12, lineHeight: 1, transform: apexOpen ? 'rotate(90deg)' : 'none', transition: 'transform .12s' }}>▸</button>
                              ) : <span aria-hidden style={{ width: 18, flex: 'none', color: '#C4CCD3', textAlign: 'center' }}>{isChild ? '└' : ''}</span>}{/* every row keeps the arrow slot, so icons and names line up in one column */}
                              {(() => {
                                const lg = logoOf(a);
                                return lg && brandLogoFile(lg.kind, lg.id, lg.name)
                                  ? <BrandLogo kind={lg.kind} id={lg.id} name={lg.name} decorative />
                                  : <span style={{ width: 26, height: 26, borderRadius: 7, fontSize: 12, background: tl.bg, color: tl.fg, display: 'grid', placeItems: 'center', fontWeight: 600, flex: 'none' }}>{(a.name || '?').match(/[a-z0-9]/i)?.[0]?.toUpperCase() || '?'}</span>;
                              })()}
                              <div style={{ minWidth: 0 }}>
                                <span style={{ fontWeight: 600, color: '#0F1F2B' }}>{a.name}</span>
                                <span style={{ display: 'flex', flexWrap: 'nowrap', gap: 4, marginTop: 3 }}>
                                  {(a as any).software_way
                                    // tracked software: how it is read itself, not the host's way
                                    ? ((a as any).software_way === 'agent' || (a as any).software_way === 'host_agent'
                                      ? <span title={(a as any).software_way === 'host_agent' ? "Read by its host's CAIVA agent (no login, nothing installed for it)" : 'Its own CAIVA software agent reports it'} style={chip('#CFF2E7', '#0B6B4F')} data-software-way={(a as any).software_way}>Agent</span>
                                      : <span title={(a as any).software_way === 'agentless' ? 'Read without an agent, with its own saved login' : "Tracked without an agent or a login: its version goes through the installed-software CVE matcher, and the host's scans"}
                                          style={chip('#EEF1F3', '#6B7787')} data-software-way={(a as any).software_way}>{(a as any).software_way === 'agentless' ? 'Agentless' : 'Agentless · no login'}</span>)
                                    : agentManaged(a)
                                    ? <span title="Managed by an installed CAIVA agent (local collector)" style={chip('#CFF2E7', '#0B6B4F')}>Agent</span>
                                    : (a as any).agent_coverage
                                    ? <span title={`Same machine as the installed agent on ${(a as any).agent_coverage.name} — covered, not agentless`} onClick={(e) => { e.stopPropagation(); router.push(`/assets/${(a as any).agent_coverage.asset_id}`); }} style={{ ...chip('#CFF2E7', '#0B6B4F'), cursor: 'pointer' }}>Agent: {(a as any).agent_coverage.name}</span>
                                    : a.scan_depth === 'surface'
                                      ? <span title="Found by network discovery — no credentials" style={chip('#EEF1F3', '#6B7787')}>Agentless</span>
                                      : a.scan_depth === 'credentialed'
                                        ? <span title="Credentialed remote scan (deep)" style={chip('#E7F0F8', '#28578F')}>Credentialed</span>
                                        : null /* manual / imported, no login: no depth claim */}
                                  {nTracked > 0 ? <span style={chip('#E4EDF6', '#3A5A80')} data-group-count={gKey} title={isHost ? 'Software tracked as its own asset' : undefined}>{isHost ? `${nTracked} software` : `${nTracked} sub${nTracked > 1 ? 's' : ''}`}</span> : null}
                                  {nUntracked > 0 ? <span style={chip('#EEF1F3', '#6B7787')} data-untracked-count={a.id} title="Software on this host that is not an asset yet: open the arrow to see it. Not counted until tracked.">{nUntracked} not tracked</span> : null}
                                  {a.internet_facing ? <span title="Internet-facing" style={chip('#DBE8FA', '#28578F')}>Internet</span> : null}
                                  {a.cde_environment ? <span title="In PCI scope" style={chip('#F7D8D8', '#A32B2B')}>PCI</span> : null}
                                  {(a.open_findings ?? 0) > 0 ? (
                                    <Drill as="span" variant="none" scope="none" entity="assetFindings" filters={{ asset: String(a.id) }} count={a.open_findings} label={`Open findings on ${a.name}`} title={`Open findings on ${a.name}`} style={chip('#F2D3C6', '#6B2412')}>
                                      {a.open_findings} vuln{(a.open_findings ?? 0) > 1 ? 's' : ''}
                                    </Drill>
                                  ) : null}
                                  {affected.has(a.id) ? <span title="Affected by a published security advisory (advisory CVE matches this asset)" style={chip('#FBD5D5', '#B42318')}>{affected.get(a.id)} advisor{(affected.get(a.id) || 0) > 1 ? 'ies' : 'y'}</span> : null}
                                </span>
                                {a.environment ? <span style={{ display: 'block', fontSize: 10.5, color: '#78838F', textTransform: 'capitalize' }}>{a.environment}</span> : null}
                              </div>
                            </div>
                          </td>
                          <td style={{ ...td, ...clip }} title={laneLabel(a)}>{laneLabel(a)}</td>
                          <td style={td}>{ck ? <span style={{ background: ck.bg, color: ck.fg, borderRadius: 999, padding: '2px 9px', fontSize: 11, fontWeight: 600, textTransform: 'capitalize' }}>{a.criticality}</span> : none()}</td>
                          <td style={td}>{hasCia(a) ? <span className="mono">{a.confidentiality_rating}·{a.integrity_rating}·{a.availability_rating}</span> : <span title="CIA not assessed yet" style={{ color: '#B0894A', fontSize: 11 }}>assess</span>}</td>
                          <td style={td}>{lastScan(a)}</td>
                          <td style={td}>{val(a)}</td>
                          <td style={td}>{st && stMap[st] ? <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, color: '#3A4653' }}><i style={{ width: 7, height: 7, borderRadius: '50%', background: stMap[st].c }} />{stMap[st].l}</span> : none()}</td>
                          <td style={{ ...td, textAlign: 'center' }} onClick={(e) => e.stopPropagation()}>
                            {(() => { const chg = changeSummary[String(a.id)]; const n = chg?.count || 0; return n > 0 ? (
                              <button type="button" onClick={() => router.push(`/assets/${a.id}/history`)}
                                title={`${n} change${n > 1 ? 's' : ''} in the last 30 days${chg?.last_at ? ' · last ' + new Date(chg.last_at).toLocaleDateString() : ''} — view full history`}
                                style={{ display: 'inline-flex', alignItems: 'center', gap: 4, border: 'none', cursor: 'pointer', background: '#E7F4FB', color: '#015B96', borderRadius: 999, padding: '2px 8px', fontSize: 10.5, fontWeight: 700 }}>
                                <i style={{ width: 6, height: 6, borderRadius: '50%', background: '#19A8E6' }} />{n}
                              </button>
                            ) : (
                              <button type="button" onClick={() => router.push(`/assets/${a.id}/history`)} title="View change history"
                                style={{ border: 'none', background: 'transparent', color: '#C4CCD3', cursor: 'pointer', fontSize: 11 }}>—</button>
                            ); })()}
                          </td>
                          <td style={{ ...td, textAlign: 'center' }} onClick={(e) => e.stopPropagation()}>
                            {p.onBulkUpdate && p.canEdit ? (
                              <input type="checkbox" checked={!!a.cde_environment}
                                onChange={() => (!a.cde_environment && p.onMarkPci ? p.onMarkPci(a) : p.onBulkUpdate!([a.id], { cde_environment: !a.cde_environment }))}
                                title={a.cde_environment ? 'In PCI scope — click to remove' : 'Mark this asset in PCI scope'}
                                style={{ accentColor: '#A32B2B', width: 15, height: 15, cursor: 'pointer' }} />
                            ) : (
                              <span title={a.cde_environment ? 'In PCI scope' : 'Not in PCI scope'} style={{ color: a.cde_environment ? '#A32B2B' : '#C4CCD3' }}>{a.cde_environment ? '✓' : '—'}</span>
                            )}
                          </td>
                          <td style={{ ...td, textAlign: 'center' }} onClick={(e) => e.stopPropagation()}>
                            {p.onBulkUpdate && p.canEdit ? (
                              <input type="checkbox" checked={!!a.ephi_environment}
                                onChange={() => (!a.ephi_environment && p.onMarkHipaa ? p.onMarkHipaa(a) : p.onBulkUpdate!([a.id], { ephi_environment: !a.ephi_environment }))}
                                title={a.ephi_environment ? 'In HIPAA scope — click to remove' : 'Mark this asset in HIPAA (ePHI) scope'}
                                style={{ accentColor: '#4F46E5', width: 15, height: 15, cursor: 'pointer' }} />
                            ) : (
                              <span title={a.ephi_environment ? 'In HIPAA scope' : 'Not in HIPAA scope'} style={{ color: a.ephi_environment ? '#4F46E5' : '#C4CCD3' }}>{a.ephi_environment ? '✓' : '—'}</span>
                            )}
                          </td>
                          <td style={ctxTd} title={[`Owner: ${a.owner_name || 'not set'}`, `Department: ${a.department || 'not set'}`, `Data class: ${a.data_classification || 'not set'}`, `Business function: ${a.business_function || 'not set'}`].join('\n')}>
                            {a.owner_name || a.department || a.data_classification || a.business_function ? (
                              <div style={{ maxWidth: 220, lineHeight: 1.35 }}>
                                <div style={{ ...clip, maxWidth: 220, color: a.owner_name ? '#0F1F2B' : '#B98585', fontWeight: a.owner_name ? 500 : 400, fontStyle: a.owner_name ? 'normal' : 'italic' }}>{a.owner_name || 'No owner'}</div>
                                <div style={{ ...clip, maxWidth: 220, fontSize: 10.5, color: '#78838F' }}>{[a.department, a.data_classification && a.data_classification.charAt(0).toUpperCase() + a.data_classification.slice(1), a.business_function].filter(Boolean).join(' · ')}</div>
                              </div>
                            ) : p.canEdit ? (
                              <button type="button" onClick={(e) => { e.stopPropagation(); p.onEdit(a); }} title="Set owner, department, data class and business function"
                                style={{ border: '1px dashed #C9D3DC', background: 'transparent', color: '#78838F', borderRadius: 999, padding: '2px 10px', fontSize: 10.5, cursor: 'pointer', whiteSpace: 'nowrap' }}>+ Assign owner</button>
                            ) : none('Not assigned')}
                          </td>
                          <td style={{ ...td, textAlign: 'center' }} onClick={(e) => e.stopPropagation()}>
                            <RowActionsMenu actions={[
                              { key: 'view', label: 'View', icon: Eye, onClick: () => p.onView(a) },
                              { key: 'connect', label: 'Connect', icon: Plug, onClick: () => p.onConnect(a), hidden: !canConnect(a) },
                              { key: 'edit', label: 'Edit', icon: Pencil, onClick: () => p.onEdit(a), hidden: !p.canEdit },
                              { key: 'delete', label: 'Delete', icon: Trash2, onClick: () => deleteRow(a), variant: 'danger', hidden: !p.canDelete },
                            ]} />
                          </td>
                        </tr>
                      );
                    })}
                </StickyTable>
                )}
              </div>
              <div style={{ padding: '12px 16px', fontSize: 11.5, color: 'var(--muted2)', borderTop: '1px solid var(--bd2)' }}>{mode === 'uncredential' ? 'Credential-free discovery view — click a device for the captured detail; Apply credentials to pull full richness.' : <>Empty cells are honest — <b style={{ color: '#55606D' }}>Assign owner</b>, <b style={{ color: '#55606D' }}>—</b> and <b style={{ color: '#55606D' }}>Never</b> mean the fact isn&rsquo;t set.</>}</div>
            </div>
          ) : (
            <div className="fade" style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
              <article className="card" data-tile>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '15px 18px', borderBottom: '1px solid var(--bd2)' }}><div><h3 style={{ fontSize: 14 }}>Criticality mix</h3><span style={{ display: 'block', fontSize: 11, color: 'var(--muted2)', marginTop: 2 }}>assets by criticality · {c.total} total</span></div><TileMenu entity="assets" filters={R} title="Assets by criticality" /></div>
                <div style={{ padding: '20px 18px' }}>
                  <StackBar entity="assets" label="Assets by criticality" parts={MIX.map(([lbl, k, col]) => ({ key: k, label: lbl, n: c.mix[k], c: col, filters: { ...R, criticality: k } }))} />
                  <div style={{ marginTop: 14 }}><LegendRows entity="assets" total={c.total} parts={MIX.map(([lbl, k, col]) => ({ key: k, label: lbl, n: c.mix[k], c: col, filters: { ...R, criticality: k } }))} /></div>
                </div>
              </article>
              <InventoryScorecard />
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

// ── Uncredential mode — swept hosts grouped by the CIDR they were discovered on.
// Credential-free: we show only what the sweep captured; clicking a device opens
// the detail pop-up. Promotion to full richness happens via the Connect Wizard.
function UncredentialView({ rows, onOpen }: { rows: ITAsset[]; onOpen: (a: ITAsset) => void }) {
  const router = useRouter();
  const groups = useMemo(() => {
    const m = new Map<string, ITAsset[]>();
    for (const a of rows) { const k = a.network_segment || 'Unknown subnet'; const arr = m.get(k) ?? []; arr.push(a); m.set(k, arr); }
    return Array.from(m.entries()).sort((x, y) => x[0].localeCompare(y[0], undefined, { numeric: true }));
  }, [rows]);
  const [closed, setClosed] = useState<Set<string>>(() => new Set());
  if (rows.length === 0) {
    return <div style={{ padding: 28, textAlign: 'center', color: '#78838F', fontSize: 12.5 }}>No uncredentialed assets yet. Run network discovery from Asset Discovery — discovered hosts land here automatically, no credentials needed.</div>;
  }
  return (
    <div>
      {groups.map(([cidr, devs]) => {
        const isClosed = closed.has(cidr);
        return (
          <div key={cidr} style={{ borderBottom: '1px solid #F0F3F5' }}>
            <button type="button"
              onClick={() => setClosed((s) => { const n = new Set(s); if (n.has(cidr)) n.delete(cidr); else n.add(cidr); return n; })}
              style={{ display: 'flex', alignItems: 'center', gap: 9, width: '100%', border: 'none', background: '#F7F9FA', padding: '9px 16px', cursor: 'pointer', textAlign: 'left' }}>
              <span style={{ color: '#78838F', fontSize: 12, display: 'inline-block', transform: isClosed ? 'none' : 'rotate(90deg)', transition: 'transform .12s' }}>&#9656;</span>
              <span className="mono" style={{ fontWeight: 700, color: '#0F1F2B', fontSize: 12.5 }}>{cidr}</span>
              <span style={{ fontSize: 11, color: '#78838F' }}>swept subnet</span>
              <span style={{ marginLeft: 'auto', fontSize: 11, color: '#78838F' }}><b className="num" style={{ color: '#005B96' }}>{devs.length}</b> device{devs.length > 1 ? 's' : ''}</span>
            </button>
            {!isClosed && (
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12.5 }}>
                <tbody>
                  {devs.map((a) => (
                    <tr key={a.id} className="rrow" style={{ cursor: 'pointer' }} onClick={() => onOpen(a)}>
                      <td style={{ ...td, paddingLeft: 42 }}>
                        <span style={{ fontWeight: 600, color: '#0F1F2B' }}>{a.host_name || a.name || a.ip_address || 'Unknown host'}</span>
                        {a.device_type ? <span style={{ marginLeft: 8, fontSize: 9, fontWeight: 600, color: '#55606D', background: '#EEF1F3', borderRadius: 999, padding: '1px 7px', textTransform: 'capitalize' }}>{a.device_type}</span> : null}
                        {(a as any).agent_coverage ? <span title={`Same machine as the installed agent on ${(a as any).agent_coverage.name} — covered, not just agentless`} onClick={(e) => { e.stopPropagation(); router.push(`/assets/${(a as any).agent_coverage.asset_id}`); }} style={{ marginLeft: 8, fontSize: 9, fontWeight: 600, color: '#0B6B4F', background: '#CFF2E7', borderRadius: 999, padding: '1px 7px', cursor: 'pointer' }}>Agent: {(a as any).agent_coverage.name}</span> : null}
                      </td>
                      <td style={{ ...td, width: 150 }}><span className="mono" style={{ color: '#3A4653' }}>{a.ip_address || '—'}</span></td>
                      <td style={td}>
                        {a.open_ports && a.open_ports.length ? (
                          <span style={{ display: 'inline-flex', gap: 4, flexWrap: 'wrap' }}>
                            {a.open_ports.slice(0, 8).map((pt) => <span key={pt} className="mono" style={{ fontSize: 10, color: '#28578F', background: '#E7F0F8', borderRadius: 4, padding: '1px 5px' }}>{pt}</span>)}
                            {a.open_ports.length > 8 ? <span style={{ fontSize: 10, color: '#78838F' }}>+{a.open_ports.length - 8}</span> : null}
                          </span>
                        ) : <span style={{ color: '#B4BDC6' }}>no open ports</span>}
                      </td>
                      <td style={{ ...td, width: 86, textAlign: 'right', color: '#78838F', fontSize: 11 }}>details &rarr;</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        );
      })}
    </div>
  );
}

// Detail pop-up for an uncredential (sweep) device — only the fields the sweep
// captured. "Apply credentials" routes to the Connect Wizard (contract: credit
// via Connect, NOT the old promote-from-unclaimed flow).
function UncredPopup({ asset, onClose, onConnect }: { asset: ITAsset; onClose: () => void; onConnect: (a: ITAsset) => void }) {
  const Row = ({ k, v }: { k: string; v: React.ReactNode }) => (
    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 16, padding: '7px 0', borderBottom: '1px solid #F0F3F5', fontSize: 12.5 }}>
      <span style={{ color: '#78838F' }}>{k}</span><span style={{ color: '#0F1F2B', fontWeight: 500, textAlign: 'right', maxWidth: '62%' }}>{v}</span>
    </div>
  );
  return (
    <div onClick={onClose} style={{ position: 'fixed', inset: 0, background: 'rgba(15,31,43,.28)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 60, padding: 16 }}>
      <div onClick={(e) => e.stopPropagation()} style={{ width: '100%', maxWidth: 440, background: '#fff', borderRadius: 14, boxShadow: '0 18px 50px rgba(16,24,40,.22)' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '13px 18px', borderBottom: '1px solid #EEF1F3' }}>
          <div style={{ minWidth: 0 }}>
            <h3 style={{ fontSize: 14, color: '#0F1F2B', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{asset.host_name || asset.name || asset.ip_address || 'Swept device'}</h3>
            <span style={{ fontSize: 11, color: '#78838F' }}>What credential-free discovery captured</span>
          </div>
          <button onClick={onClose} style={{ border: 'none', background: 'transparent', cursor: 'pointer', color: '#78838F', flex: 'none' }}><X size={18} /></button>
        </div>
        <div style={{ padding: '6px 18px 14px' }}>
          <Row k="IP address" v={<span className="mono">{asset.ip_address || '—'}</span>} />
          <Row k="Hostname" v={asset.host_name || '—'} />
          <Row k="Device type" v={<span style={{ textTransform: 'capitalize' }}>{asset.device_type || asset.platform_kind || '—'}</span>} />
          <Row k="Subnet (CIDR)" v={<span className="mono">{asset.network_segment || '—'}</span>} />
          <Row k="Open ports" v={asset.open_ports && asset.open_ports.length ? <span className="mono">{asset.open_ports.join(', ')}</span> : 'none detected'} />
          <Row k="Scan mode" v="Agentless (discovery)" />
          <Row k="Depth" v={asset.scan_depth === 'credentialed' ? 'Credentialed' : 'Surface / agentless'} />
        </div>
        <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end', padding: '12px 18px', borderTop: '1px solid #EEF1F3', background: '#FAFBFC', borderRadius: '0 0 14px 14px' }}>
          <button onClick={onClose} style={{ border: '1px solid #D7DDE2', background: '#fff', borderRadius: 9, padding: '7px 13px', fontSize: 12.5, fontWeight: 600, color: '#3A4653', cursor: 'pointer' }}>Close</button>
          {canConnect(asset) && <button onClick={() => { onConnect(asset); onClose(); }} style={{ border: 'none', background: '#005B96', color: '#fff', borderRadius: 9, padding: '7px 13px', fontSize: 12.5, fontWeight: 600, cursor: 'pointer', display: 'inline-flex', alignItems: 'center', gap: 6 }}><Plug size={14} />Apply credentials</button>}
        </div>
      </div>
    </div>
  );
}
