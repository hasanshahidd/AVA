'use client';

/**
 * VulnsWorkspace — Vulnerability Register, redesigned to the handoff mock
 * ("Vulnerabilities.mock.html") 1:1: a contextual-priority ribbon, a triage-view
 * rail, an Overview / Register toggle, and a clean findings table.
 *
 * Still purely presentational — ALL data, filter state + setters, permissions
 * and handlers arrive as props from VulnerabilitiesPage. The triage rail applies
 * a LOCAL view filter on top of the page's already-filtered `filteredVulns`;
 * search stays wired to the page. Priority · Ctx is the real `composite_priority`
 * (0–10) ×10 — the same number the server dashboard bands at 55 / 25.
 */

import { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { Search, Download, Plus, Upload, FileSpreadsheet, Loader2, Building2, Clock, Target, LayoutDashboard, ChevronDown, Server, Ticket, ScanLine, Trash2, ArrowUpDown, Check, X, List } from 'lucide-react';
import { shortenVulnTitle, deBrandDomain, PriorityRawCell, PriorityContextualCell, enrichmentPriority, type Vulnerability } from './lib';
import RowActionsMenu from '../../assets/_workspace/RowActionsMenu';
import CtemScopesRedesign from '../ctem-scopes/CtemScopesRedesign';
import VulnCommandCenter from './VulnCommandCenter';
import ScanWorkspace from './ScanWorkspace';
import { ColumnFilter, type ColSection } from './ColumnFilter';
import { Drill, FilterChips, SavedViews } from '@/components/interactive';
import { writeNs, type Filters } from '@/lib/interactive/filters';
import { updateUrl, useUrlFilters } from '@/lib/interactive/useUrlFilters';
import { useSearchParams } from 'next/navigation';
import { OneWindow } from '@/components/interactive/OneWindow';

// Sentinels for the two "absence" column-filter choices (no real value collides).
const NO_ASSET = '__none__', UNASSIGNED_OWNER = '__unassigned__';

// ── mock palette (kept literal so the register reads exactly like the mock) ──
const AC = '#005B96', ACS = '#014A81', ACSOFT = '#EFF5FA';
const MUTED = '#8A95A1', FAINT = '#AEB8C2', BORDER = '#E8ECEE', BORDER2 = '#F0F3F5', INK = '#0F1F2B', SEC = '#3A4653';
const SEV = {
  critical: { pillC: '#C2453F', pillBg: '#FBEAEA', label: 'Critical', dot: '#C2453F' },
  high: { pillC: '#C0682F', pillBg: '#FCEEE2', label: 'High', dot: '#DB7B45' },
  medium: { pillC: '#9A6410', pillBg: '#FBF2DF', label: 'Medium', dot: '#E0AF33' },
  low: { pillC: '#1F7A54', pillBg: '#E7F5EE', label: 'Low', dot: '#005B96' },
  info: { pillC: '#6B7787', pillBg: '#EEF1F3', label: 'Info', dot: '#AEB8C2' },
} as const;
type SevKey = keyof typeof SEV;
const MONO = 'ui-monospace,Consolas,monospace';

const normSev = (s?: string): SevKey => {
  const k = (s || '').toLowerCase();
  return (k in SEV ? k : k === 'informational' ? 'info' : 'info') as SevKey;
};
const hasExploit = (v: Vulnerability) => (v.public_exploit_count ?? 0) > 0 || (v.exploitdb_count ?? 0) > 0 || !!v.kev_flag;
const ctxScore = (v: Vulnerability) => Math.round((v.composite_priority ?? 0) * 10); // 0–100
const band = (score: number) => (score >= 55 ? 'urgent' : score >= 25 ? 'moderate' : 'low');
const BAND_META = { urgent: { c: '#C2453F', label: 'Urgent' }, moderate: { c: '#9A6410', label: 'Mod' }, low: { c: '#1F7A54', label: 'Low' } } as const;
const isUnassigned = (v: Vulnerability) => !v.assigned_to && !(v as any).assignee_name && !((v as any).assigned_departments?.length);
const isExposed = (v: Vulnerability) => !!(v as any).internet_facing || !!(v as any).internet_exposed;
// MUST mirror the backend domains bucket (null plugin_family => "Uncategorized"): the sidebar
// counts come from the backend while the row filter runs here, so any divergence (e.g. the old
// affected_component/'General' fallback) made "Uncategorized" count 1 but show 0.
const domainOf = (v: Vulnerability) => v.plugin_family || 'Uncategorized';
const OPEN_ISH = new Set(['open', 'in_progress', 'remediated', 'verified']);
const dueLabel = (v: Vulnerability) => {
  if (!v.due_date) return null;
  const d = Math.ceil((new Date(v.due_date).getTime() - Date.now()) / 864e5);
  return d < 0 ? { t: `${-d}d overdue`, c: '#B23A3A' } : { t: `due ${d}d`, c: d <= 7 ? '#B23A3A' : SEC };
};

interface VulnDashboard {
  total_vulnerabilities?: number; by_severity?: Record<string, number>; by_status?: Record<string, number>;
  overdue_count?: number; sla_compliance?: Record<string, { total: number; resolved: number; on_time: number; compliance_rate: number }>;
  kev_count?: number; exploit_count?: number; no_exploit_count?: number; with_cve_count?: number;
  high_tactics_count?: number; high_tactics_with_exploit_count?: number; high_epss_count?: number;
  internet_exposed_count?: number; patch_count?: number; mttr_days?: number;
  contextual_priority?: { urgent?: number; moderate?: number; low?: number };
}

export interface VulnsWorkspaceProps {
  vulns: Vulnerability[]; filteredVulns: Vulnerability[]; dashboard: VulnDashboard | undefined; scoped?: boolean;
  domains?: { family: string; total: number; worst_severity: string }[]; loading?: boolean;
  /** only the newest rows are loaded so far; the whole register is still on its way */
  partial?: boolean;
  registerType: 'standard' | 'nca'; setRegisterType: (v: 'standard' | 'nca') => void; renderNcaRegister: () => React.ReactNode;
  searchTerm: string; setSearchTerm: (v: string) => void;
  statusFilter: string; setStatusFilter: (v: string) => void;
  severityFilter: string; setSeverityFilter: (v: string) => void;
  showClosed: boolean; setShowClosed: (v: boolean) => void;
  exploitFilter: string; setExploitFilter: (v: string) => void;
  tacticsFilter: string; setTacticsFilter: (v: string) => void;
  assetFilter?: string; setAssetFilter?: (v: string) => void; assetItems?: { value: string; label: string }[];
  canCreate: boolean; canEdit: boolean; canDelete: boolean;
  onView: (vuln: Vulnerability) => void; onEdit?: (vuln: Vulnerability) => void; onAssign?: (vuln: Vulnerability) => void;
  onChangeStatus?: (vuln: Vulnerability) => void; onDelete?: (vuln: Vulnerability) => void;
  onBulkAssign?: (ids: number[]) => void; onOpenFull: (id: number) => void;
  /** Create Help Desk tickets for a set of findings (passed the currently-shown ids). Omitted → button hidden. */
  onBulkCreateTickets?: (ids: number[]) => void;
  onTemplate: () => void; onBulkUpload: () => void; onImport: () => void; onAdd: () => void;
  bulkUploadState?: 'idle' | 'uploading' | 'done' | 'error'; bulkUploadMsg?: string | null;
}

type TriageView = 'all' | 'kev' | 'exploit' | 'cve' | 'epss' | 'exposed' | 'unassigned' | 'linked' | 'unlinked' | `sev-${SevKey}` | `dom-${string}`;

// Prominent header bar — brand blue, bold white (owner ask). Sticky over the body.
const th: React.CSSProperties = { textAlign: 'left', fontSize: 13, letterSpacing: '.03em', textTransform: 'uppercase', color: '#fff', fontWeight: 700, padding: '10px 8px', borderBottom: '1px solid #0A4C84', whiteSpace: 'normal', lineHeight: 1.2, position: 'sticky', top: 0, background: '#005B96', zIndex: 1 };
const td: React.CSSProperties = { padding: '9px 8px', borderBottom: `1px solid ${BORDER2}`, verticalAlign: 'middle', whiteSpace: 'nowrap', fontSize: 12 };
const SEV_ORDER: Record<SevKey, number> = { critical: 5, high: 4, medium: 3, low: 2, info: 1 };
// Click a header to sort by it (replaces the old Sort select). Metrics sort high→low, text A→Z.
const HEADS: { key: string; label: string; sortable: boolean }[] = [
  { key: 'id', label: 'ID', sortable: true }, { key: 'title', label: 'Title', sortable: true },
  { key: 'asset', label: 'Linked asset', sortable: true }, { key: 'cve', label: 'CVE', sortable: true },
  { key: 'sev', label: 'Severity', sortable: true }, { key: 'cvss', label: 'CVSS', sortable: true },
  { key: 'epss', label: 'EPSS', sortable: true }, { key: 'exploit', label: 'Exploit', sortable: true },
  { key: 'before', label: 'Priority before', sortable: true }, { key: 'after', label: 'Priority after', sortable: true },
  { key: 'status', label: 'Status', sortable: true },
  { key: 'due', label: 'SLA / Due', sortable: true }, { key: 'owner', label: 'Assigned to', sortable: true },
];
const _ownerOf = (v: Vulnerability) => ((v as any).assignee_name || v.assigned_to || '') as string;
const SORTERS: Record<string, (a: Vulnerability, b: Vulnerability) => number> = {
  id: (a, b) => (a.id || 0) - (b.id || 0),
  title: (a, b) => (a.title || '').localeCompare(b.title || ''),
  asset: (a, b) => (a.linked_assets?.[0] || '').localeCompare(b.linked_assets?.[0] || ''),
  cve: (a, b) => (a.cve_id || '').localeCompare(b.cve_id || ''),
  sev: (a, b) => SEV_ORDER[normSev(a.severity)] - SEV_ORDER[normSev(b.severity)],
  cvss: (a, b) => (a.cvss_score ?? 0) - (b.cvss_score ?? 0),
  epss: (a, b) => (a.epss_score ?? 0) - (b.epss_score ?? 0),
  exploit: (a, b) => (hasExploit(a) ? 1 : 0) - (hasExploit(b) ? 1 : 0),
  before: (a, b) => enrichmentPriority(a).before - enrichmentPriority(b).before,
  after: (a, b) => ctxScore(a) - ctxScore(b),
  status: (a, b) => (a.status || '').localeCompare(b.status || ''),
  due: (a, b) => new Date(a.due_date || '2999-01-01').getTime() - new Date(b.due_date || '2999-01-01').getTime(),
  owner: (a, b) => _ownerOf(a).localeCompare(_ownerOf(b)),
};
const TEXT_SORTS = new Set(['title', 'asset', 'cve', 'status', 'owner']);
// Short labels for the Sort menu button/list (HEADS labels are too long for a button).
const SORT_LABEL: Record<string, string> = { id: 'ID', title: 'Title', asset: 'Linked asset', cve: 'CVE', sev: 'Severity', cvss: 'CVSS', epss: 'EPSS', exploit: 'Exploit', before: 'Priority (before)', after: 'Priority (after)', status: 'Status', due: 'SLA / Due', owner: 'Assigned to' };
const btn: React.CSSProperties = { border: `1px solid #E4E8EC`, background: '#fff', color: SEC, borderRadius: 9, padding: '7px 12px', fontSize: 12, fontWeight: 500, display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' };
const btnGreen: React.CSSProperties = { ...btn, background: AC, borderColor: AC, color: '#fff', fontWeight: 600 };
const pill = (c: string, bg: string): React.CSSProperties => ({ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 11, fontWeight: 600, padding: '2px 9px', borderRadius: 999, whiteSpace: 'nowrap', color: c, background: bg });

const SevPill = ({ s }: { s?: string }) => { const m = SEV[normSev(s)]; return <span style={pill(m.pillC, m.pillBg)}>{m.label}</span>; };

// One row of the "Import ▾" overflow menu — the three data-import actions live
// here instead of as three scattered toolbar buttons.
function ImportItem({ Icon, label, hint, onClick }: { Icon: typeof Plus; label: string; hint: string; onClick: () => void }) {
  return (
    <button role="menuitem" onClick={onClick} className="imp-item" style={{ display: 'flex', alignItems: 'center', gap: 10, width: '100%', border: 0, background: 'none', borderRadius: 9, padding: '8px 9px', cursor: 'pointer', textAlign: 'left' }}>
      <span style={{ width: 28, height: 28, borderRadius: 8, background: ACSOFT, color: AC, display: 'grid', placeItems: 'center', flex: 'none' }}><Icon size={15} /></span>
      <span style={{ minWidth: 0 }}>
        <span style={{ display: 'block', fontSize: 12.5, fontWeight: 600, color: INK }}>{label}</span>
        <span style={{ display: 'block', fontSize: 10.5, color: MUTED }}>{hint}</span>
      </span>
    </button>
  );
}

type Pane = 'cmd' | 'reg' | 'scan' | 'ctem';
const PANE_META: { key: Pane; label: string; Icon?: typeof Target }[] = [
  { key: 'cmd', label: 'Overview', Icon: LayoutDashboard },
  { key: 'reg', label: 'Register', Icon: List },
  { key: 'scan', label: 'Scan', Icon: ScanLine },
  { key: 'ctem', label: 'CTEM Scopes', Icon: Target },
];
// The 4 panes (Overview / Register / Scan / CTEM) now live inside a single "Menu ▾"
// dropdown in the header, so they no longer occupy a dedicated top rail row.

export function VulnsWorkspace(props: VulnsWorkspaceProps) {
  const {
    vulns, filteredVulns, dashboard, domains = [], loading = false, partial = false, scoped = false,
    registerType, setRegisterType, renderNcaRegister,
    searchTerm, setSearchTerm, canCreate, canDelete, onDelete, onView, onOpenFull, onTemplate, onBulkUpload, onImport, onAdd,
    bulkUploadState = 'idle', bulkUploadMsg, onBulkCreateTickets, onBulkAssign,
    assetItems = [],
    assetFilter = 'all', setAssetFilter,
  } = props;

  // Independent filter axes, AND-combined — each surfaced as a column-header funnel
  // (Excel / Airtable style). Every dimension lives on a column; '' means "all".
  // FILTERS LIVE IN THE URL (docs/interactive/KIT.md), so a copied link reopens the same view:
  //   ?f.<facet>=  drill filters carried by "Open in register" — applied by the server on the dashboard
  //                counting basis (page.tsx); shown as removable chips above the table.
  //   ?r.<key>=    this register's own column funnels + sort — applied here, in the browser.
  const fUrl = useUrlFilters('f');
  const rUrl = useUrlFilters('r');
  const rv = (k: string) => rUrl.filters[k] ?? '';
  const setR = (k: string) => (v: string) => rUrl.set(k, v || null, 'replace');
  const fSev = rv('sev'), setFSev = setR('sev');             // Severity column
  const fDom = rv('dom'), setFDom = setR('dom');             // folded into the CVE column funnel (pen-test domain)
  const fStatus = rv('status'), setFStatus = setR('status'); // Status column
  const fAsset = rv('asset');                                // Linked-asset column ('' | asset name | NO_ASSET)
  const fExposed = rv('exposed'), setFExposed = setR('exposed'); // folded into Linked-asset funnel ('' | 'yes')
  const fCve = rv('cve'), setFCve = setR('cve');             // CVE column ('' | 'has' | 'no')
  const fExploit = rv('exploit'), setFExploit = setR('exploit'); // Exploit column ('' | 'exploit' | 'kev' | 'none')
  const fEpss = rv('epss'), setFEpss = setR('epss');         // EPSS column ('' | 'high' | 'low')
  const fOwner = rv('owner'), setFOwner = setR('owner');     // Assigned-to column ('' | owner | UNASSIGNED_OWNER)
  // Scan provenance — surface (unauthenticated) vs authenticated. Folded into the Title
  // column funnel (where the Surface / Auth pills render). Client-side only.
  const scanMode = (rv('mode') || 'all') as 'all' | 'surface' | 'credentialed';
  const setScanMode = (v: 'all' | 'surface' | 'credentialed') => rUrl.set('mode', v === 'all' ? null : v, 'replace');
  const [importOpen, setImportOpen] = useState(false); // "Import ▾" overflow menu
  // Overview ("Command") is the default landing pane — the act-now worklist —
  // with the register one click away. When scoped to a CTEM scope the register
  // itself is the point, so land there instead (the Overview reads the whole list).
  // The pane lives in the URL (?pane=reg) so "Back" from a finding returns to the register, not Overview.
  // It FOLLOWS the URL (not a copy read once), and a pane switch is a history entry: Back steps through the panes.
  const paneSp = useSearchParams();
  const paneRaw = paneSp?.get('pane') ?? null;
  // a legacy link without ?pane= that carries register filters means the register; the choice is then written
  // back, so from there on the pane is explicit and a filter never decides which pane Back returns to
  const pane: Pane = PANE_META.some((m) => m.key === paneRaw) ? (paneRaw as Pane)
    : scoped || Array.from(paneSp?.keys() ?? []).some((k) => k.startsWith('f.') || k.startsWith('r.')) ? 'reg' : 'cmd';
  useEffect(() => { if (!paneRaw) updateUrl((sp) => { sp.set('pane', pane); }, 'replace'); }, [paneRaw, pane]);
  const setPane = (p: Pane) => {
    // Through the kit's updateUrl: a replaceState that carries Next's own history state is not seen by
    // useSearchParams, and the register would not pick the filters up.
    updateUrl((sp) => {
      sp.set('pane', p);
      // A page filter chosen on the Overview travels to the register as its f.* filters (shown there as chips).
      if (p === 'reg') for (const [k, val] of Array.from(sp.entries())) {
        if (k.startsWith('pf.')) { sp.set(`f.${k.slice(3)}`, val); sp.delete(k); }
      }
    }, 'push');
  };
  const sort = rv('sort') || 'after';
  const setSort = (k: string) => rUrl.set('sort', k === 'after' ? null : k, 'replace');
  const dir: 1 | -1 = rv('dir') === 'asc' ? 1 : -1; // -1 = desc (highest priority / newest first)
  const setDir = (d: 1 | -1) => rUrl.set('dir', d === 1 ? 'asc' : null, 'replace');
  const [sortOpen, setSortOpen] = useState(false); // sort field/direction menu
  const isNca = registerType === 'nca';

  // Esc closes the sort menu (outside-click handled by its backdrop; column funnels
  // own their own Esc / outside-click handling in ColumnFilter).
  useEffect(() => {
    if (!sortOpen) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setSortOpen(false); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [sortOpen]);

  const all = vulns ?? [];
  const count = (f: (v: Vulnerability) => boolean) => all.filter(f).length;

  // Contextual-priority band tally (real composite_priority) — prefer server, else derive.
  const agg = useMemo(() => {
    const d = dashboard ?? {};
    return {
      distinct: d.total_vulnerabilities ?? null,   // distinct findings (dedup_key), the number every dashboard shows
      mttr: d.mttr_days,
      // severities with nothing met or breached yet (compliance_rate null) do not pull the mean to 0
      slaRate: (() => { const r = Object.values(d.sla_compliance ?? {}).map((x) => x.compliance_rate).filter((x): x is number => x != null); return r.length ? Math.round(r.reduce((s, x) => s + x, 0) / r.length) : null; })(),
    };
  }, [dashboard, all]);

  // De-brand engine/tool names → assessment type, then MERGE families that
  // collapse to the same label (so the rail shows one "Penetration test", not five).
  const SEV_RANK: Record<SevKey, number> = { critical: 5, high: 4, medium: 3, low: 2, info: 1 };
  const domGroups = new Map<string, { n: number; worst: SevKey }>();
  for (const d of domains ?? []) {
    const label = deBrandDomain(d.family); const ws = normSev(d.worst_severity);
    const e = domGroups.get(label) || { n: 0, worst: 'info' as SevKey };
    e.n += d.total; if (SEV_RANK[ws] > SEV_RANK[e.worst]) e.worst = ws;
    domGroups.set(label, e);
  }
  const DOM_RAIL = Array.from(domGroups.entries()).sort((a, b) => b[1].n - a[1].n).slice(0, 6)
    .map(([label, e]) => ({ key: `dom-${label}` as TriageView, label, n: e.n, sw: SEV[e.worst].dot }));

  const fBand = rv('band');                                  // ribbon: contextual-priority band ('' | urgent | moderate | low)
  // One predicate for the table AND the ribbon counts: a ribbon number is counted with every other filter
  // applied and its own lifted, so clicking it shows exactly that many rows.
  const passes = (v: Vulnerability, skip: '' | 'band' | 'exploit' = '') =>
      (skip === 'band' || !fBand || band(ctxScore(v)) === fBand) &&
      (!fSev || normSev(v.severity) === fSev) &&
      (!fDom || deBrandDomain(domainOf(v)) === fDom) &&
      (!fStatus || (v.status || 'open').toLowerCase() === fStatus) &&
      (scanMode === 'all' || (v.scan_mode ?? null) === scanMode) &&
      (!fAsset || (fAsset === NO_ASSET ? !((v.linked_assets?.length ?? 0) > 0) : (v.linked_assets ?? []).includes(fAsset))) &&
      (!fExposed || isExposed(v)) &&
      (!fCve || (fCve === 'has' ? !!v.cve_id : !v.cve_id)) &&
      (skip === 'exploit' || !fExploit || (fExploit === 'exploit' ? hasExploit(v) : fExploit === 'kev' ? !!v.kev_flag : !hasExploit(v))) &&
      (!fEpss || (fEpss === 'high' ? (v.epss_score ?? 0) >= 0.1 : (v.epss_score ?? 0) < 0.1)) &&
      (!fOwner || (fOwner === UNASSIGNED_OWNER ? isUnassigned(v) : _ownerOf(v) === fOwner));
  const rows = useMemo(() => {
    const r = (filteredVulns ?? []).filter((v) => passes(v));
    const cmp = SORTERS[sort] || SORTERS.after;
    return [...r].sort((a, b) => cmp(a, b) * dir);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filteredVulns, fBand, fSev, fDom, fStatus, scanMode, fAsset, fExposed, fCve, fExploit, fEpss, fOwner, sort, dir]);
  const ribbon = useMemo(() => {
    const list = filteredVulns ?? [];
    const inBand = list.filter((v) => passes(v, 'band'));
    const n = (k: string) => inBand.filter((v) => band(ctxScore(v)) === k).length;
    return { records: list.length, urgent: n('urgent'), moderate: n('moderate'), low: n('low'), bandTotal: inBand.length, kev: list.filter((v) => passes(v, 'exploit') && !!v.kev_flag).length };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filteredVulns, fBand, fSev, fDom, fStatus, scanMode, fAsset, fExposed, fCve, fExploit, fEpss, fOwner]);
  const clearLocal = () => rUrl.patch({ band: null, sev: null, dom: null, status: null, asset: null, exposed: null, cve: null, exploit: null, epss: null, owner: null, mode: null }, 'replace');
  const ribbonBtn: React.CSSProperties = { all: 'unset', cursor: 'pointer', display: 'inline-flex', alignItems: 'center', gap: 7, borderRadius: 6, padding: '1px 5px' };
  // Click a header: same column flips direction; a new column sorts text A→Z, metrics high→low.
  const sortBy = (k: string) => { if (sort === k) setDir(dir === 1 ? -1 : 1); else rUrl.patch({ sort: k === 'after' ? null : k, dir: TEXT_SORTS.has(k) ? 'asc' : null }, 'replace'); };

  const assetActive = !!assetFilter && assetFilter !== 'all';
  const anyFilter = !!(fBand || fSev || fDom || fStatus || assetActive || fExposed || fCve || fExploit || fEpss || fOwner) || scanMode !== 'all';
  const activeCount = (fBand ? 1 : 0) + (fSev ? 1 : 0) + (fDom ? 1 : 0) + (fStatus ? 1 : 0) + (assetActive ? 1 : 0) + (fExposed ? 1 : 0) + (fCve ? 1 : 0) + (fExploit ? 1 : 0) + (fEpss ? 1 : 0) + (fOwner ? 1 : 0) + (scanMode !== 'all' ? 1 : 0);

  // Distinct column values + counts, computed once over the fetched list (`all`). Every option
  // counts the same population, so the numbers stay internally consistent within a funnel.
  const colOpts = useMemo(() => {
    const list = all;
    const sev = (['critical', 'high', 'medium', 'low', 'info'] as SevKey[])
      .map((k) => ({ value: k as string, label: SEV[k].label, count: list.filter((v) => normSev(v.severity) === k).length }))
      .filter((o) => o.count > 0);

    // Asset options from the COMPLETE inventory (assetItems), NOT the capped page — otherwise only the
    // newest-scanned host shows (the fetch is newest-first, limit 500). value = asset_id so selecting one
    // refetches server-side (assetFilter); counts are folded from the loaded page where present.
    const loadedByName = new Map<string, number>();
    for (const v of list) for (const name of Array.from(new Set(v.linked_assets ?? []))) loadedByName.set(name, (loadedByName.get(name) || 0) + 1);
    const asset = (assetItems ?? []).map((a) => ({ value: a.value, label: a.label, count: loadedByName.get(a.label) }))
      .sort((x, y) => ((y.count || 0) - (x.count || 0)) || x.label.localeCompare(y.label));

    const hasCve = list.filter((v) => !!v.cve_id).length;
    const cve = [{ value: 'has', label: 'Has CVE', count: hasCve }, { value: 'no', label: 'No CVE', count: list.length - hasCve }].filter((o) => o.count > 0);

    const expPub = list.filter(hasExploit).length; const kev = list.filter((v) => !!v.kev_flag).length;
    const exploit = [
      { value: 'exploit', label: 'Public exploit', count: expPub },
      { value: 'kev', label: 'KEV · actively exploited', count: kev },
      { value: 'none', label: 'No known exploit', count: list.length - expPub },
    ].filter((o) => o.count > 0);

    const hiEpss = list.filter((v) => (v.epss_score ?? 0) >= 0.1).length;
    const epss = [{ value: 'high', label: 'High EPSS (≥10%)', count: hiEpss }, { value: 'low', label: 'Lower EPSS', count: list.length - hiEpss }].filter((o) => o.count > 0);

    const statusMap = new Map<string, number>();
    for (const v of list) { const s = (v.status || 'open').toLowerCase(); statusMap.set(s, (statusMap.get(s) || 0) + 1); }
    const status = Array.from(statusMap.entries()).sort((x, y) => x[0].localeCompare(y[0]))
      .map(([s, c]) => ({ value: s, label: s.replace(/_/g, ' '), count: c }));

    const ownerMap = new Map<string, number>(); let unassigned = 0;
    for (const v of list) { if (isUnassigned(v)) unassigned++; const o = _ownerOf(v); if (o) ownerMap.set(o, (ownerMap.get(o) || 0) + 1); }
    const owner = Array.from(ownerMap.entries()).sort((x, y) => y[1] - x[1] || x[0].localeCompare(y[0]))
      .map(([name, c]) => ({ value: name, label: name, count: c }));
    if (unassigned) owner.push({ value: UNASSIGNED_OWNER, label: 'Unassigned', count: unassigned });

    const exposed = [{ value: 'yes', label: 'Internet-exposed', count: list.filter(isExposed).length }].filter((o) => o.count > 0);
    const provenance = [
      { value: 'credentialed', label: 'Authenticated', count: list.filter((v) => (v.scan_mode ?? null) === 'credentialed').length },
      { value: 'surface', label: 'Surface / Unauthenticated', count: list.filter((v) => (v.scan_mode ?? null) === 'surface').length },
    ].filter((o) => o.count > 0);

    return { sev, asset, cve, exploit, epss, status, owner, exposed, provenance };
  }, [all, assetItems]);

  const domainOpts = DOM_RAIL.map((r) => ({ value: r.label, label: r.label, count: r.n }));

  // Column-header funnel wiring. Each column gets zero or more independent sections;
  // the three dimensions with no namesake column fold in as a labeled section:
  // Scan provenance → Title, Internet-exposed → Linked asset, pen-test Domain → CVE.
  const colFilters: Record<string, { sections: ColSection[]; align?: 'left' | 'right' }> = {
    title: { sections: [{ key: 'prov', title: 'Scan provenance', value: scanMode === 'all' ? '' : scanMode, onChange: (v) => setScanMode((v || 'all') as 'all' | 'surface' | 'credentialed'), options: colOpts.provenance }] },
    asset: { sections: [
      { key: 'asset', title: 'By linked asset', value: (assetFilter && assetFilter !== 'all') ? assetFilter : '', onChange: (v) => setAssetFilter?.(v || 'all'), options: colOpts.asset },
      { key: 'exposed', title: 'Exposure', value: fExposed, onChange: setFExposed, options: colOpts.exposed },
    ] },
    cve: { sections: [
      { key: 'cve', title: 'CVE', value: fCve, onChange: setFCve, options: colOpts.cve },
      { key: 'dom', title: 'Domain', value: fDom, onChange: setFDom, options: domainOpts },
    ] },
    sev: { sections: [{ key: 'sev', value: fSev, onChange: setFSev, options: colOpts.sev }] },
    epss: { sections: [{ key: 'epss', value: fEpss, onChange: setFEpss, options: colOpts.epss }] },
    exploit: { sections: [{ key: 'exploit', value: fExploit, onChange: setFExploit, options: colOpts.exploit }] },
    status: { sections: [{ key: 'status', value: fStatus, onChange: setFStatus, options: colOpts.status }], align: 'right' },
    owner: { sections: [{ key: 'owner', value: fOwner, onChange: setFOwner, options: colOpts.owner }], align: 'right' },
  };

  const clearAll = () => {
    rUrl.replaceAll({ ...(rv('sort') ? { sort: rv('sort') } : {}), ...(rv('dir') ? { dir: rv('dir') } : {}) }, 'replace');  // keep the sort
    setAssetFilter?.('all');
  };
  // Saved views: this register's whole filter state (drill filters + column funnels + sort) under a name.
  const applyView = (payload: Record<string, unknown>) =>
    updateUrl((p) => { writeNs(p, 'f', (payload.f ?? {}) as Filters); writeNs(p, 'r', (payload.r ?? {}) as Filters); });

  // Overview (cmd) flows at natural height so the whole page scrolls with the
  // shell's <main> — like every other page, no contained inner scrollbar.
  // Register/CTEM keep their own bounded-height inner table scroll.
  const pageScroll = pane === 'cmd' && !isNca;

  // Pane nav folded into one "Menu ▾" dropdown (was a full top rail row). Placed in the header's
  // right group on cmd/reg; a slim standalone copy sits above Scan/CTEM (which carry their own
  // headers) so those panes stay navigable. Current pane is check-marked.
  const paneMenu = !isNca ? (
    <RowActionsMenu label="Menu" actions={PANE_META.map((m) => ({
      key: m.key, label: m.label, icon: (m.Icon ?? List) as React.ElementType,
      onClick: () => setPane(m.key as Pane), active: pane === m.key,
    }))} />
  ) : null;

  return (
    // zoom:0.8 is the SAME density knob the Performance page uses (page at 80%) — it scales
    // the header AND the VulnCommandCenter dashboard (which renders inside this root) uniformly.
    // Bounded panes (register/CTEM/NCA) are height:100%, which would only fill 80% once zoomed,
    // so they compensate to 100%/0.8 = 125% layout height → exactly one viewport after zoom.
    <div data-vulns-window style={pageScroll ? undefined : { height: '100%', overflow: 'hidden' }}>
    <div className="inv2" style={{ background: '#F4F6F7', zoom: 0.8, height: pageScroll ? 'auto' : 'calc(100% / 0.8)', minHeight: 0, display: 'flex', flexDirection: 'column', overflowY: pageScroll ? 'visible' : 'auto', overflowX: pageScroll ? 'visible' : 'hidden', padding: '10px 10px 0', fontSize: 13.5, color: INK }}>
      {/* header — hidden on the CTEM/Scan panes (they carry their own) */}
      {pane !== 'ctem' && pane !== 'scan' && (
      <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 16, marginBottom: 10, flexWrap: 'wrap', flexShrink: 0 }}>
        <div>
          <h1 style={{ fontSize: 19, letterSpacing: '-.025em', margin: 0 }}>{isNca ? 'NCA Vulnerability Register' : 'Vulnerability Register'}</h1>
          <div style={{ fontSize: 12.5, color: MUTED, marginTop: 3, display: 'flex', alignItems: 'center', gap: 7 }}>
            <span style={{ width: 6, height: 6, borderRadius: '50%', background: AC }} />
            {/* The register lists stored RECORDS (one per finding per scan lane); dashboards count DISTINCT findings.
                Both numbers are shown and each opens its own list. */}
            <button type="button" data-register-records={ribbon.records} onClick={clearLocal} title="Every record in this register: clears the column and ribbon filters" style={{ all: 'unset', cursor: 'pointer', fontWeight: 600, color: SEC }}>{ribbon.records.toLocaleString()} records</button>
            {!isNca && !scoped && !fUrl.active && agg.distinct != null && <>· <Drill as="span" variant="text" scope="none" entity="findings" filters={{ state: 'all' }} count={agg.distinct} label="Distinct findings, every state" title="Distinct findings (one per finding, however many scans recorded it)" style={{ fontWeight: 600, color: SEC }}>{agg.distinct.toLocaleString()} distinct findings</Drill></>}
            <span>· triage by real-world priority, not raw CVSS</span>
          </div>
        </div>
        {/* Two clean zones: [ which register ] │ [ import ▾ ] [ + Add (primary) ].
            Choke points removed; the three import actions collapse into one menu. */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          {paneMenu}
          <select value={registerType} onChange={(e) => setRegisterType(e.target.value as 'standard' | 'nca')} style={{ ...btn, cursor: 'pointer' }} title="Switch register">
            <option value="standard">Standard register</option><option value="nca">NCA Template</option>
          </select>
          {canCreate && (
            <>
              <span aria-hidden style={{ width: 1, height: 22, background: BORDER, flex: 'none' }} />
              <div style={{ position: 'relative' }}>
                <button style={btn} onClick={() => setImportOpen((o) => !o)} aria-haspopup="menu" aria-expanded={importOpen} title="Import findings">
                  {bulkUploadState === 'uploading' ? <Loader2 size={15} className="animate-spin" /> : <Upload size={15} />}Import<ChevronDown size={14} style={{ marginLeft: 1, opacity: 0.55 }} />
                </button>
                {importOpen && (
                  <>
                    {/* transparent backdrop = lazy, reliable click-outside-to-close */}
                    <div onClick={() => setImportOpen(false)} style={{ position: 'fixed', inset: 0, zIndex: 40 }} />
                    <div role="menu" style={{ position: 'absolute', top: 'calc(100% + 6px)', right: 0, zIndex: 41, minWidth: 214, background: '#fff', border: `1px solid ${BORDER}`, borderRadius: 12, boxShadow: '0 14px 34px -10px rgba(16,24,40,.32)', padding: 5 }}>
                      <ImportItem Icon={Download} label="Download template" hint="CSV starter file" onClick={() => { setImportOpen(false); onTemplate(); }} />
                      <ImportItem Icon={Upload} label="Bulk upload" hint="Fill the template, upload it" onClick={() => { setImportOpen(false); onBulkUpload(); }} />
                      <ImportItem Icon={FileSpreadsheet} label="Smart import" hint="Map any spreadsheet" onClick={() => { setImportOpen(false); onImport(); }} />
                    </div>
                  </>
                )}
              </div>
            </>
          )}
          {canCreate && <button style={btnGreen} onClick={onAdd}><Plus size={15} />{isNca ? 'Add NCA Entry' : 'Add Vulnerability'}</button>}
        </div>
      </div>
      )}

      {pane !== 'ctem' && pane !== 'scan' && bulkUploadMsg && <div style={{ marginBottom: 12, borderRadius: 9, padding: '9px 14px', fontSize: 12.5, fontWeight: 500, background: bulkUploadState === 'error' ? '#FBEAEA' : '#E7F5EE', color: bulkUploadState === 'error' ? '#B23A3A' : '#1F7A54' }}>{bulkUploadMsg}</div>}

      {isNca ? (
        <div style={{ background: '#fff', border: `1px solid ${BORDER}`, borderRadius: 14, flex: 1, minHeight: 0, overflow: 'auto' }}>{renderNcaRegister()}</div>
      ) : (
        <>
          {pane === 'scan' ? (
            <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
              {/* Scan carries its own header, so a lone Menu keeps the pane nav reachable. */}
              <div style={{ marginBottom: 8, flexShrink: 0 }}>{paneMenu}</div>
              <div style={{ flex: 1, minHeight: 0 }}><ScanWorkspace vulns={all} assetItems={assetItems.filter((a: any) => a.scan_mode !== 'uncredential')} /></div>
            </div>
          ) : pane === 'ctem' ? (
            <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
              <div style={{ marginBottom: 8, flexShrink: 0 }}>{paneMenu}</div>
              <div style={{ flex: 1, minHeight: 0 }}><CtemScopesRedesign /></div>
            </div>
          ) : pane === 'cmd' ? (
            <div style={{ flexShrink: 0, display: 'flex', flexDirection: 'column' }}>
              <OneWindow><VulnCommandCenter vulns={all} dashboard={dashboard} onView={onView} /></OneWindow>
            </div>
          ) : (
          <>
          {/* contextual-priority ribbon */}
          <section style={{ background: '#fff', border: `1px solid ${BORDER}`, borderRadius: 14, boxShadow: '0 1px 2px rgba(16,24,40,.04)', display: 'flex', alignItems: 'stretch', flexWrap: 'wrap', marginBottom: 10, flexShrink: 0 }}>
            <div style={{ padding: '10px 16px', flex: 1, minWidth: 320 }}>
              <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, marginBottom: 5 }}><span style={{ fontSize: 12, color: MUTED, fontWeight: 500 }}>Contextual priority</span><span style={{ fontSize: 10.5, color: FAINT }}>raw severity ≠ real priority</span></div>
              <div style={{ display: 'flex', height: 9, borderRadius: 999, overflow: 'hidden', background: '#EAEEF1' }}>
                {([['urgent', ribbon.urgent, '#C2453F'], ['moderate', ribbon.moderate, '#E0AF33'], ['low', ribbon.low, '#005B96']] as [string, number, string][]).map(([k, n, c]) => <i key={k} style={{ width: `${(n / Math.max(1, ribbon.bandTotal)) * 100}%`, background: c, opacity: fBand && fBand !== k ? 0.3 : 1 }} />)}
              </div>
              <div style={{ display: 'flex', gap: 10, marginTop: 6, flexWrap: 'wrap', fontSize: 12 }}>
                {/* each band is a filter (?r.band=): click to show exactly those records, click again to clear */}
                {([['urgent', 'Urgent', ribbon.urgent, '#C2453F'], ['moderate', 'Moderate', ribbon.moderate, '#E0AF33'], ['low', 'Low', ribbon.low, '#005B96']] as [string, string, number, string][]).map(([k, label, n, c]) => (
                  <button key={k} type="button" data-ribbon={k} data-ribbon-count={n} aria-pressed={fBand === k} onClick={() => rUrl.set('band', fBand === k ? null : k)}
                    title={`${n} ${n === 1 ? 'record' : 'records'} at ${label.toLowerCase()} contextual priority — click to ${fBand === k ? 'clear the filter' : 'show them'}`}
                    style={{ ...ribbonBtn, background: fBand === k ? ACSOFT : 'transparent', boxShadow: fBand === k ? `inset 0 0 0 1px ${AC}55` : 'none', opacity: fBand && fBand !== k ? 0.55 : 1 }}>
                    <span style={{ width: 8, height: 8, borderRadius: 2, background: c }} />{label} <b className="num" style={{ color: INK }}>{n}</b>
                  </button>
                ))}
                <span style={{ color: FAINT, fontSize: 11 }}>most &ldquo;critical-looking&rdquo; findings are internal, unexploited, low-EPSS</span>
              </div>
            </div>
            <div style={{ width: 1, background: BORDER2, margin: '10px 0' }} />
            <div style={{ display: 'flex', alignItems: 'center', gap: 22, padding: '10px 18px', flexWrap: 'wrap' }}>
              <button type="button" data-ribbon="total" data-ribbon-count={ribbon.records} onClick={clearLocal} title="Every record in this register — click to clear the column and ribbon filters" style={{ all: 'unset', cursor: 'pointer' }}><div style={{ fontSize: 11.5, color: MUTED }}>Total records</div><b className="num" style={{ fontSize: 17, fontWeight: 600 }}>{ribbon.records}</b></button>
              <button type="button" data-ribbon="kev" data-ribbon-count={ribbon.kev} aria-pressed={fExploit === 'kev'} onClick={() => setFExploit(fExploit === 'kev' ? '' : 'kev')} title="Records on the CISA KEV list (actively exploited) — click to show them" style={{ all: 'unset', cursor: 'pointer', borderRadius: 6, boxShadow: fExploit === 'kev' ? `inset 0 0 0 1px ${AC}55` : 'none' }}><div style={{ fontSize: 11.5, color: MUTED }}>Actively exploited</div><b className="num" style={{ fontSize: 17, fontWeight: 600, color: ribbon.kev > 0 ? '#B23A3A' : INK }}>{ribbon.kev}</b></button>
              <div><div style={{ fontSize: 11.5, color: MUTED }}>MTTR</div><b className="num" style={{ fontSize: 17, fontWeight: 600 }}>{agg.mttr != null ? `${agg.mttr}d` : '—'}</b></div>
              <Link href="/vulnerabilities/sla" title="SLA compliance by severity - open the SLA breakdown" style={{ color: 'inherit', textDecoration: 'none' }}><div style={{ fontSize: 11.5, color: MUTED }}>SLA</div><b className="num" style={{ fontSize: 17, fontWeight: 600, color: agg.slaRate != null && agg.slaRate < 80 ? '#B23A3A' : INK }}>{agg.slaRate != null ? `${agg.slaRate}%` : '—'}</b></Link>
            </div>
          </section>

          {/* Full width — the left triage rail was cut; its Triage views / By severity / By domain
              filters now live in the single top-bar <select> below (same `view` state). */}
          <div style={{ display: 'flex', flexDirection: 'column', minHeight: 0, height: '100%', flexShrink: 0, overflow: 'hidden' }}>
            <div style={{ minWidth: 0, display: 'flex', flexDirection: 'column', minHeight: 0, flex: 1 }}>
              {/* Clean one-row toolbar: Search · [N filters · Clear] chip · Sort (menu) · Create tickets.
                  Every filter now lives in a column-header funnel (see the table), so there's no
                  Filters drawer or More button — only a running count + Clear-all chip here. */}
              {/* Drill filters carried in the URL (?f.*) — removable chips + the exact row count they produce. */}
              {fUrl.active && (
                <FilterChips entity="findings" filters={fUrl.filters} onRemove={(k) => fUrl.set(k, null)} onClear={() => fUrl.clear()} label="Filtered by" className="mb-2.5 shrink-0">
                  <span style={{ marginLeft: 'auto', fontSize: 12, color: MUTED }} aria-live="polite">
                    <b className="num" data-register-total={loading || partial ? undefined : rows.length} data-loading={loading || undefined} style={{ color: INK, fontWeight: 600 }}>{loading ? '…' : rows.length.toLocaleString()}</b> {rows.length === 1 ? 'finding' : 'findings'}{partial && <span style={{ color: '#9BA6B2', fontWeight: 400 }}> (newest shown, loading the rest…)</span>}
                  </span>
                </FilterChips>
              )}
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 10, flexShrink: 0 }}>
                <div style={{ position: 'relative', flex: 1, minWidth: 200 }}>
                  <Search size={16} style={{ position: 'absolute', left: 11, top: 10, color: FAINT }} />
                  <input value={searchTerm} onChange={(e) => setSearchTerm(e.target.value)} placeholder="Search vulnerabilities in this register: title, CVE ID…" style={{ width: '100%', height: 34, border: `1px solid #E4E8EC`, borderRadius: 9, padding: '0 12px 0 34px', fontSize: 12.5, color: SEC, background: '#fff' }} />
                </div>
                {anyFilter && (
                  <button type="button" onClick={clearAll} title="Clear every column filter"
                    style={{ ...btn, height: 34, cursor: 'pointer', borderColor: AC, color: AC, background: ACSOFT, fontWeight: 600 }}>
                    <span style={{ minWidth: 18, height: 18, padding: '0 5px', borderRadius: 999, background: AC, color: '#fff', fontSize: 10.5, fontWeight: 700, display: 'inline-grid', placeItems: 'center' }}>{activeCount}</span>
                    {activeCount === 1 ? 'filter' : 'filters'}<X size={13} style={{ marginLeft: 1 }} />
                  </button>
                )}
                <div style={{ position: 'relative' }}>
                  <button type="button" onClick={() => setSortOpen((o) => !o)} aria-haspopup="menu" aria-expanded={sortOpen} title="Change sort field and direction"
                    style={{ ...btn, height: 34, cursor: 'pointer' }}>
                    <ArrowUpDown size={14} />Sort: {SORT_LABEL[sort] || 'Priority'} {dir === -1 ? '↓' : '↑'}
                  </button>
                  {sortOpen && (
                    <>
                      <div onClick={() => setSortOpen(false)} style={{ position: 'fixed', inset: 0, zIndex: 40 }} />
                      <div role="menu" style={{ position: 'absolute', top: 'calc(100% + 6px)', left: 0, zIndex: 41, minWidth: 224, background: '#fff', border: `1px solid ${BORDER}`, borderRadius: 12, boxShadow: '0 14px 34px -10px rgba(16,24,40,.32)', padding: 6 }}>
                        <div style={{ display: 'flex', gap: 4, padding: '2px 4px 8px' }}>
                          {([[1, 'Ascending', '↑'], [-1, 'Descending', '↓']] as const).map(([d, lbl, ar]) => (
                            <button key={d} type="button" onClick={() => setDir(d)}
                              style={{ flex: 1, height: 30, border: `1px solid ${dir === d ? AC : '#E4E8EC'}`, background: dir === d ? AC : '#fff', color: dir === d ? '#fff' : SEC, borderRadius: 8, fontSize: 11.5, fontWeight: 600, cursor: 'pointer' }}>{ar} {lbl}</button>
                          ))}
                        </div>
                        <div style={{ borderTop: `1px solid ${BORDER2}`, paddingTop: 4 }}>
                          {HEADS.filter((h) => h.sortable).map((h) => {
                            const on = sort === h.key;
                            return (
                              <button key={h.key} role="menuitemradio" aria-checked={on} type="button" onClick={() => { setSort(h.key); setSortOpen(false); }}
                                style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', width: '100%', border: 0, background: on ? ACSOFT : 'none', color: on ? ACS : SEC, borderRadius: 8, padding: '7px 9px', fontSize: 12, fontWeight: on ? 600 : 500, cursor: 'pointer', textAlign: 'left' }}>
                                {SORT_LABEL[h.key] || h.label}{on && <Check size={14} />}
                              </button>
                            );
                          })}
                        </div>
                      </div>
                    </>
                  )}
                </div>
                <SavedViews scope="findings.register" current={{ f: fUrl.filters, r: rUrl.filters }} onApply={applyView} />
                <span aria-hidden style={{ width: 1, height: 20, background: BORDER, flex: 'none' }} />
                <Link href="/vulnerabilities/departments" title="Manage department routing" style={{ ...btn, height: 34, color: SEC, textDecoration: 'none' }}><Building2 size={14} />Departments</Link>
                {onBulkAssign && !partial && rows.length > 0 && (
                  <button data-route-department style={{ ...btn, height: 34, color: SEC }} onClick={() => onBulkAssign(rows.map((v) => v.id))}
                    title={`Route the ${rows.length} record(s) shown in this view to a department (filter or search first to narrow them)`}>
                    <Building2 size={14} />Route shown ({rows.length})
                  </button>
                )}
                <Link href="/vulnerabilities/sla" title="SLA policies & compliance" style={{ ...btn, height: 34, color: SEC, textDecoration: 'none' }}><Clock size={14} />SLA</Link>
                {onBulkCreateTickets && !partial && rows.length > 0 && (
                  <button
                    style={{ ...btnGreen, height: 34 }}
                    title="Open a Help Desk ticket for every finding shown in this view (idempotent — findings that already have a ticket are skipped)"
                    onClick={() => {
                      const ids = rows.map((v) => v.id);
                      if (window.confirm(`Create Help Desk tickets for the ${ids.length} finding(s) shown? Findings that already have a ticket are skipped.`)) {
                        onBulkCreateTickets(ids);
                      }
                    }}
                  >
                    <Ticket size={14} /> Create Help Desk tickets
                  </button>
                )}
              </div>

              {(
                <div style={{ background: '#fff', border: `1px solid ${BORDER}`, borderRadius: 14, boxShadow: '0 1px 2px rgba(16,24,40,.04)', overflow: 'hidden', flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
                  <div style={{ overflow: 'auto', flex: 1, minHeight: 0 }}>
                    {/* The dashboard shell's global `.governance-light thead th` repaints headers light/muted
                        and overrides our inline blue, so force the brand-blue header bar with a scoped rule. */}
                    <style dangerouslySetInnerHTML={{ __html: '.inv2 .vreg-tbl thead th{background:#005B96!important;color:#fff!important;border-bottom-color:#0A4C84!important;font-weight:700!important}' }} />
                    <table className="vreg-tbl" style={{ width: '100%', borderCollapse: 'collapse', tableLayout: 'auto' }}>
                      <thead><tr>{HEADS.map((h) => {
                        const cf = colFilters[h.key];
                        return (
                        <th key={h.key} style={{ ...th, cursor: h.sortable ? 'pointer' : 'default', userSelect: 'none' }}
                          onClick={h.sortable ? () => sortBy(h.key) : undefined}
                          title={h.sortable ? `Sort by ${h.label}` : undefined}>
                          <span style={{ display: 'inline-flex', alignItems: 'center' }}>
                            <span>{h.label}{sort === h.key ? <span style={{ marginLeft: 5, fontWeight: 800 }} title={dir === -1 ? 'Descending' : 'Ascending'}>{dir === -1 ? '↓' : '↑'}</span> : null}</span>
                            {cf && <ColumnFilter columnLabel={h.label} sections={cf.sections} align={cf.align} />}
                          </span>
                        </th>
                        );
                      })}{canDelete && <th style={th}></th>}</tr></thead>
                      <tbody>
                        {loading ? (
                          <tr><td colSpan={canDelete ? 14 : 13} style={{ ...td, textAlign: 'center', color: '#9BA6B2', padding: 28 }}>Loading…</td></tr>
                        ) : rows.length === 0 ? (
                          <tr><td colSpan={canDelete ? 14 : 13} style={{ ...td, textAlign: 'center', color: '#9BA6B2', padding: 28 }}>No findings match this view.</td></tr>
                        ) : rows.map((v) => {
                          const sev = normSev(v.severity); const sm = SEV[sev];
                          const exp = hasExploit(v); const due = dueLabel(v);
                          const owner = (v as any).assignee_name as string | undefined;
                          const depts = (v as any).assigned_departments as string[] | undefined;
                          const assets = v.linked_assets || [];
                          return (
                            /* the opened row stays in the URL (?r.sel): Back from the finding returns to it, highlighted and in view */
                            <tr key={v.id} data-selected-row={rv('sel') === String(v.id) || undefined} aria-selected={rv('sel') === String(v.id) || undefined}
                              ref={rv('sel') === String(v.id) ? (el) => { if (el && !el.dataset.seen) { el.dataset.seen = '1'; el.scrollIntoView({ block: 'center' }); } } : undefined}
                              onClick={() => { rUrl.set('sel', String(v.id), 'replace'); onView(v); }}
                              style={{ cursor: 'pointer', ...(rv('sel') === String(v.id) ? { background: '#EFF5FA', boxShadow: `inset 3px 0 0 ${AC}` } : null) }} className="vrow">
                              <td style={{ ...td, fontFamily: MONO }}>VULN-{v.id}</td>
                              <td style={{ ...td, maxWidth: 170, overflow: 'hidden', textOverflow: 'ellipsis' }} title={v.title}>{shortenVulnTitle(v.title)}{v.kev_flag && <span style={{ ...pill('#C2453F', '#FBEAEA'), fontSize: 9, marginLeft: 6 }}>KEV</span>}{v.scan_mode === 'surface' && <span style={{ ...pill(MUTED, '#EEF1F3'), fontSize: 9, marginLeft: 6 }} title="Surface / Unauthenticated scan">Surface</span>}{v.scan_mode === 'credentialed' && <span style={{ ...pill(ACS, '#EFF5FA'), fontSize: 9, marginLeft: 6 }} title="Authenticated scan">Auth</span>}</td>
                              {/* LINKED ASSET — promoted to a prominent lead field so "this finding → this asset" reads at a glance */}
                              <td style={{ ...td, maxWidth: 160 }}>
                                {assets.length ? (
                                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7, maxWidth: 160 }} title={assets.join(', ')}>
                                    <span style={{ width: 22, height: 22, borderRadius: 6, background: ACSOFT, color: AC, display: 'grid', placeItems: 'center', flex: 'none' }}><Server size={12} /></span>
                                    <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}><b style={{ fontWeight: 600, color: INK }}>{assets[0]}</b>{assets.length > 1 && <span style={{ color: FAINT, fontWeight: 500 }}> +{assets.length - 1}</span>}</span>
                                  </span>
                                ) : <span style={{ color: FAINT, fontStyle: 'italic' }}>— no linked asset</span>}
                              </td>
                              <td style={{ ...td, fontFamily: MONO, color: v.cve_id ? SEC : FAINT }}>{v.cve_id || '—'}</td>
                              <td style={td}><SevPill s={v.severity} /></td>
                              <td style={{ ...td, fontFamily: MONO, color: sm.pillC }}>{v.cvss_score ?? '—'}</td>
                              <td style={{ ...td, fontFamily: MONO, color: FAINT }}>{v.epss_score != null ? `${(v.epss_score * 100).toFixed(1)}%` : '—'}</td>
                              <td style={{ ...td, color: exp ? '#C0682F' : FAINT }}>{exp ? 'Public' : 'None'}</td>
                              <td style={td}><PriorityRawCell v={v} /></td>
                              <td style={td}><PriorityContextualCell v={v} /></td>
                              <td style={td}><span style={{ ...pill('#B23A3A', '#fff'), border: '1px solid #F3D3DA', textTransform: 'capitalize' }}>{(v.status || 'open').replace(/_/g, ' ')}</span></td>
                              <td style={td}>{due ? <b style={{ fontWeight: 600, color: due.c }}>{due.t}</b> : <span style={{ color: FAINT }}>—</span>}</td>
                              <td style={{ ...td, whiteSpace: 'normal', maxWidth: 150 }}>{/* wraps: the register never scrolls sideways at 1366 */}
                                {depts && depts.length ? (
                                  <span style={{ display: 'inline-flex', flexDirection: 'column', lineHeight: 1.25 }} title={[...depts, owner].filter(Boolean).join(' · ')}>
                                    <span style={{ color: SEC }}>{depts[0]}{depts.length > 1 && <span style={{ color: FAINT }}> +{depts.length - 1}</span>}</span>
                                    {owner && <span style={{ fontSize: 10.5, color: FAINT }}>{owner}</span>}
                                  </span>
                                ) : owner ? <span style={{ color: SEC }}>{owner}</span> : <span style={{ color: FAINT }}>Unassigned</span>}
                              </td>
                              {canDelete && (
                                <td style={{ ...td, textAlign: 'center' }} onClick={(e) => e.stopPropagation()}>
                                  <button onClick={() => onDelete?.(v)} title="Delete from register"
                                    style={{ border: 'none', background: 'none', cursor: 'pointer', color: '#B23A3A', padding: 4, borderRadius: 6, display: 'inline-flex' }}>
                                    <Trash2 size={14} />
                                  </button>
                                </td>
                              )}
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                  <div style={{ padding: '7px 16px', fontSize: 11, color: MUTED }}>Row → full finding detail · click a column header or the <b>Sort</b> button to reorder · <b>Priority·Contextual</b> = composite of exposure, exploit, EPSS &amp; asset criticality on top of CVSS.</div>
                </div>
              )}
            </div>
          </div>
          </>
          )}
        </>
      )}
      <style>{`.inv2 .vrow:hover{background:#F7FBFA}.inv2 .imp-item:hover{background:#F2F7FB}.inv2 .colf-opt:hover{background:#F2F7FB}`}</style>
    </div>
    </div>
  );
}


export default VulnsWorkspace;
