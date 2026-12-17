'use client';

/*
 * VulnerabilitiesPanel — the asset-detail "Vulnerabilities" tab (activeTab === 'vulnerabilities'),
 * restyled to the approved mint-teal mock (asset-record-mocks/Vulnerabilities.html): 4 severity
 * tiles + a stacked severity bar, a by-status legend, a search/severity filter row, and a dense
 * paginated findings table. Palette/type: mint-teal (--ac #005B96 / --ac-strong #014A81) + Poppins
 * 13.5px base — same approach as the sibling _overview-design.tsx restyle (Tailwind arbitrary
 * values, no dependency on inventory-redesign.css since that file isn't loaded on this route).
 *
 * PRESENTATION ONLY. Every real data source is unchanged: props, the linked_vulnerabilities list,
 * the allVulnerabilities catalogue, loading state, and the link/unlink handlers are all preserved
 * verbatim — this component fetches nothing and mutates nothing itself, the parent still owns the
 * react-query keys and mutations. Search / severity-filter / pagination are new LOCAL UI state over
 * the same already-fetched list (the mock's filter row + pager), not new data fetching.
 *
 * The mock's table has CVSS / Age / First-seen columns; LinkedVulnerabilityRow carries none of
 * those fields, so the table keeps the real columns instead (ID, Title, Severity, Status, Source,
 * Actions) rather than fabricating backend data the API doesn't return.
 *
 * AlertsPanel is a SHARED component (used across entities) that fetches its own data from its
 * assetId/canEdit props — it is rendered unchanged, exactly as the tab does today.
 */

import { useMemo, useState, useEffect, useRef } from 'react';
import { useQuery, useQueryClient, useMutation } from '@tanstack/react-query';
import { Bug, Search, X, ChevronLeft } from 'lucide-react';
import { InlineLinkPicker } from '@/components/ui';
import { assetsApi, vulnManagementApi } from '@/lib/api';
import { AlertsPanel } from '@/components/shared/EntityExtras';
// Reuse the register's full contextual finding detail verbatim (risk scoring +
// pentest exploit-intel) so opening a linked finding here shows the SAME summary
// the Vulnerabilities register does — one component, no duplication.
import FindingDetail from '@/app/(dashboard)/vulnerabilities/[id]/_redesign/FindingDetail';
// Register-parity analyst cells — the SAME components the Vulnerabilities register
// renders, so CVSS / EPSS / Exploit / Priority Before→After / SLA / Assigned show
// identical values here (Priority is a pure derivation from cvss/severity/composite,
// so it can never drift from the register).
import {
  CvssCell, EpssCell, ExploitCell, SlaCell,
  PriorityRawCell, PriorityContextualCell, OwnerCell,
} from '@/app/(dashboard)/vulnerabilities/_workspace/lib';
import { ListBar, ListEmpty, SortBtn, useListSearch } from '@/lib/interactive/cardSearch';
import { Mark } from '@/lib/interactive/mark';
import { FindingsNum } from '@/components/interactive/FindingsNum';
import { LISTS, Spec, distinctFindings, jumpInAsset } from '../_card-defs';

/* eslint-disable @typescript-eslint/no-explicit-any */

/** Statuses that mean a finding is no longer an open item on this asset — the same closed-set
 *  page.tsx uses (register / alerts agree), duplicated here only to count "open" for the header. */
const CLOSED_VULN_STATUSES = new Set([
  'remediated', 'verified', 'closed', 'resolved', 'accepted', 'false_positive', 'auto_closed_decommissioned', 'auto_closed_fixed',
]);
const isOpenVuln = (v: { status?: string | null }) =>
  !CLOSED_VULN_STATUSES.has((v.status || '').toLowerCase());

export interface LinkedVulnerabilityRow {
  link_id?: number;
  vulnerability_id: number;
  vuln_id?: string | null;
  title?: string | null;
  severity?: string | null;
  status?: string | null;
  link_source?: string | null;
  auto_linked?: boolean | null;
  source_label?: string | null; // the connector that reported the finding, e.g. "Microsoft Defender for Endpoint"
  dedup_key?: string | null;
  // Register-parity analyst fields (backend now sends these on each linked finding).
  cve_id?: string | null;
  affected_component?: string | null;
  affected_port?: number | string | null;
  cvss_score?: number | null;
  epss_score?: number | null;
  epss_percentile?: number | null;
  kev_flag?: boolean | null;
  composite_priority?: number | null;
  public_exploit_count?: number | null;
  exploitdb_count?: number | null;
  due_date?: string | null;
  vuln_created_at?: string | null;
  assigned_to?: number | null;
  assignee_name?: string | null;
}

export interface VulnerabilitiesPanelProps {
  /** For the shared AlertsPanel (self-fetching) at the top of the tab. */
  assetId: number;
  canEdit: boolean;
  /** The asset — only linked_vulnerabilities is read here. */
  asset: { linked_vulnerabilities?: LinkedVulnerabilityRow[] };
  /** The full vulnerability catalogue for the "Link" picker. */
  allVulnerabilities: Array<{ id: number; vuln_id?: string; title?: string; severity?: string; status?: string }>;
  vulnsLoading: boolean;
  onLinkVulnerability: (vulnId: number) => void;
  isLinking: boolean;
  onUnlinkVulnerability: (vulnId: number) => void;
  isUnlinking: boolean;
}

const PAGE_SIZE = 10;

// mock-matched palette (asset-record-mocks/Vulnerabilities.html :root) — severity → {tile text, chip}
const SEV: Record<string, { text: string; chip: string }> = {
  critical: { text: 'text-[#B23A3A]', chip: 'text-[#B23A3A] bg-[#FBEAEA]' },
  high: { text: 'text-[#C0682F]', chip: 'text-[#C0682F] bg-[#FCEEE2]' }, // mock's own literal rust — no named var, used verbatim
  medium: { text: 'text-[#9A6410]', chip: 'text-[#9A6410] bg-[#FBF2DF]' },
  low: { text: 'text-[#AEB8C2]', chip: 'text-[#8A95A1] bg-[#F0F3F5]' },
};
const SEV_FALLBACK = { text: 'text-[#8A95A1]', chip: 'text-[#8A95A1] bg-[#F0F3F5]' };
const SEV_DOT: Record<string, string> = { critical: 'bg-[#B23A3A]', high: 'bg-[#C0682F]', medium: 'bg-[#9A6410]', low: 'bg-[#AEB8C2]' };

// status → {label, dot, chip}
const STATUS: Record<string, { label: string; dot: string; chip: string }> = {
  open: { label: 'Open', dot: 'bg-[#2E63A8]', chip: 'text-[#2E63A8] bg-[#E9F1FB]' },
  in_progress: { label: 'In progress', dot: 'bg-[#6A54C9]', chip: 'text-[#6A54C9] bg-[#EEEBFA]' },
  resolved: { label: 'Resolved', dot: 'bg-[#1F7A54]', chip: 'text-[#1F7A54] bg-[#E7F5EE]' },
  accepted: { label: 'Accepted', dot: 'bg-[#8A95A1]', chip: 'text-[#8A95A1] bg-[#F0F3F5]' },
  false_positive: { label: 'False positive', dot: 'bg-[#8A95A1]', chip: 'text-[#8A95A1] bg-[#F0F3F5]' },
};
const statusMeta = (key: string) =>
  STATUS[key] || { label: key ? key.replace(/_/g, ' ') : 'Unknown', dot: 'bg-[#8A95A1]', chip: 'text-[#8A95A1] bg-[#F0F3F5]' };

const MONO = "font-['ui-monospace','Cascadia_Code',Consolas,monospace] [font-variant-numeric:tabular-nums]";
const NUM = '[font-variant-numeric:tabular-nums]';
const CARD = 'bg-white border border-[#E8ECEE] rounded-[15px] shadow-[0_1px_2px_rgba(16,24,40,0.04)]';
const TH = 'text-left px-3.5 py-[9px] text-[9.5px] uppercase tracking-[0.04em] text-[#8A95A1] font-semibold bg-[#FAFBFC] border-b border-[#E8ECEE] whitespace-nowrap';
const TD = 'px-3.5 py-[9px] text-[11.8px] text-[#3A4653] border-b border-[#F0F3F5] align-middle';
// Compact variants for the Before→After averaged breakdown table (owner wanted that panel tighter).
const THC = 'text-left px-3 py-[3px] text-[9px] uppercase tracking-[0.04em] text-[#8A95A1] font-semibold bg-[#FAFBFC] border-b border-[#E8ECEE] whitespace-nowrap';
const TDC = 'px-3 py-[4px] text-[10.5px] text-[#3A4653] border-b border-[#F0F3F5] align-middle';
const SEV_RANK_DISTINCT: Record<string, number> = { critical: 0, high: 1, medium: 2, low: 3, info: 4 };
const BTN_PRI = 'inline-flex items-center gap-1.5 h-[33px] px-3.5 rounded-[10px] border border-[#005B96] bg-[#005B96] text-white text-[12px] font-semibold whitespace-nowrap hover:bg-[#014A81] hover:border-[#014A81]';
const FILTER_BTN = (on: boolean) =>
  `h-[33px] px-3 rounded-[10px] border text-[11.5px] whitespace-nowrap ${on ? 'border-[#005B96] bg-[#EFF5FA] text-[#014A81] font-semibold' : 'border-[#E8ECEE] bg-white text-[#3A4653] font-medium'}`;

function cap(s: string) {
  return s.charAt(0).toUpperCase() + s.slice(1);
}

// Compact page-number window with ellipsis: all pages when few, else 1,2 … cur-1,cur,cur+1 … last-1,last.
function pageWindow(cur: number, total: number): Array<number | '…'> {
  if (total <= 7) return Array.from({ length: total }, (_, i) => i + 1);
  const keep = Array.from(new Set([1, 2, cur - 1, cur, cur + 1, total - 1, total]))
    .filter((n) => n >= 1 && n <= total)
    .sort((a, b) => a - b);
  const out: Array<number | '…'> = [];
  let prev = 0;
  for (const n of keep) {
    if (prev && n - prev > 1) out.push('…');
    out.push(n);
    prev = n;
  }
  return out;
}

function Chip({ text, cls }: { text: string; cls: string }) {
  return <span className={`inline-flex items-center rounded-md px-2 py-0.5 text-[10.5px] font-semibold whitespace-nowrap ${cls}`}>{text}</span>;
}

/** A severity count: click filters the findings table below to that severity (click again to clear). */
function SevTile({ n, label, sub, colorCls, on, onClick }: { n: number; label: string; sub: string; colorCls: string; on?: boolean; onClick?: () => void }) {
  return (
    <button type="button" onClick={onClick} aria-pressed={!!on} data-sev-tile={label.toLowerCase()} data-count={n}
      title={`${n} ${label.toLowerCase()} finding${n === 1 ? '' : 's'} linked to this asset — click to ${on ? 'clear the filter' : 'filter the findings below'}`}
      className={`border rounded-[10px] px-2 py-[7px] text-center min-w-0 cursor-pointer bg-white hover:border-[#9cc0dd] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96] ${on ? 'border-[#005B96] bg-[#EFF5FA] ring-1 ring-[#005B96]/30' : 'border-[#E8ECEE]'}`}>
      <span className={`block text-[17px] font-semibold leading-none ${NUM} ${colorCls}`}>{n}</span>
      <span className="block text-[10px] text-[#8A95A1] mt-[3px] uppercase tracking-[0.03em]">{label}</span>
      <span className="block text-[9.5px] text-[#AEB8C2] mt-px">{sub}</span>
    </button>
  );
}

export default function VulnerabilitiesPanel({
  assetId,
  canEdit,
  asset,
  allVulnerabilities,
  vulnsLoading,
  onLinkVulnerability,
  isLinking,
  onUnlinkVulnerability,
  isUnlinking,
}: VulnerabilitiesPanelProps) {
  const linked = asset.linked_vulnerabilities ?? [];
  const linkedVulnIds = linked.map((v) => v.vulnerability_id);
  // Fold to DISTINCT findings by dedup_key (the backend's _fold_distinct truth —
  // keep the most-severe per group) so the tiles/status/bar/table all read the same
  // deduped count the panel shows up top, matching the register's "truth number".
  const linkedDistinct = useMemo(() => distinctFindings(linked), [linked]);   // shared with the asset-wide search, so both count the same rows

  // Picker items — same shape/derivation as the tab today (exclude already-linked).
  const vulnPickerItems = allVulnerabilities
    .filter((v) => !linkedVulnIds.includes(v.id))
    .map((v) => {
      const code = v.vuln_id || `VULN-${v.id}`;
      const title = v.title || 'Untitled vulnerability';
      const sev = v.severity ? ` · ${v.severity}` : '';
      return {
        value: String(v.id),
        label: `${code} — ${title}`,
        subLabel: `${(v.status || '').replace(/_/g, ' ')}${sev}`.trim() || undefined,
      };
    });

  const openCount = linkedDistinct.filter(isOpenVuln).length;
  const totalCount = linkedDistinct.length;
  const resolvedCount = totalCount - openCount;
  // High-priority exposure = critical/high findings still OPEN — the "fix first"
  // load the register's contextual ribbon leads with, scoped to this asset.
  const openHighPriority = linkedDistinct.filter(
    (v) => isOpenVuln(v) && ['critical', 'high'].includes((v.severity || '').toLowerCase()),
  ).length;
  const sevCount = (s: string) => linkedDistinct.filter((v) => (v.severity || '').toLowerCase() === s).length;
  const critN = sevCount('critical');
  const highN = sevCount('high');
  const medN = sevCount('medium');
  const lowN = sevCount('low');
  const otherN = totalCount - critN - highN - medN - lowN;   // info + unrated: no tile of their own
  const pct = (n: number) => (totalCount > 0 ? `${((n / totalCount) * 100).toFixed(1)}% of total` : '—');

  const statusCounts = linkedDistinct.reduce<Record<string, number>>((acc, v) => {
    const key = (v.status || 'unknown').toLowerCase();
    acc[key] = (acc[key] || 0) + 1;
    return acc;
  }, {});

  // Local UI state — filtering/paginating the same `linked` list above; no extra fetch.
  // Search + filters over the same distinct findings, in the URL (?c.vulns.q= &c.vulns.severity= ...).
  const L = useListSearch(LISTS.vulns, linkedDistinct);
  const sevFilter = L.s.filters.severity ?? null;
  const statusFilter = L.s.filters.status ?? null;
  const [page, setPage] = useState(1);
  const searchKey = JSON.stringify(L.s);
  useEffect(() => { setPage(1); }, [searchKey]);
  const toTable = () => window.setTimeout(() => document.querySelector('[data-list="vulns"]')?.scrollIntoView({ block: 'start', behavior: 'smooth' }), 60);
  // When a linked finding is opened, show the register's full contextual summary
  // inline (replacing the list) with a back control — not just the severity cards.
  const [openVulnId, setOpenVulnId] = useState<number | null>(null);
  // Which risk card's breakdown is open: Before (CVSS base metrics) or After
  // (contextual factors). Click a card to toggle — parity with the Overview.
  const [openRisk, setOpenRisk] = useState<'before' | 'after' | null>(null);

  // Asset-level Before→After risk, averaged across open findings (same 7-signal
  // model the finding detail uses), for the scoring table above the severity tiles.
  const { data: riskProfile } = useQuery<any>({
    queryKey: ['asset-vuln-risk-profile', assetId],
    queryFn: async () => (await assetsApi.vulnRiskProfile(assetId)).data,
  });

  // Poll the host's latest scan so this tab shows a "scanning" state (parity with the CIS
  // tab) while the enrolment CVE sweep — or a manual re-scan — runs, instead of a misleading
  // empty list. Only polls while a job is live; refetches the asset once it finishes.
  const queryClient = useQueryClient();
  const scanLatestQ = useQuery<any>({
    queryKey: ['asset-vuln-scan-latest', assetId],
    queryFn: async () => (await vulnManagementApi.scan.latest(assetId)).data,
    refetchInterval: (q: any) => {
      const s = String(q.state.data?.status || '').toLowerCase();
      return (s === 'running' || s === 'queued' || s === 'pending') ? 4000 : false;
    },
  });
  const scanRunning = ['running', 'queued', 'pending'].includes(
    String(scanLatestQ.data?.status || '').toLowerCase());
  const prevScanRunning = useRef(false);
  useEffect(() => {
    if (prevScanRunning.current && !scanRunning) {
      queryClient.invalidateQueries({ queryKey: ['asset-detail', assetId] });
    }
    prevScanRunning.current = scanRunning;
  }, [scanRunning, assetId, queryClient]);

  // Agent-managed hosts can't be remote-rescanned (data comes from agent telemetry) — detect via the
  // asset's matched credential (kind 'agent') so we show an SLA/posture link instead of a Rescan that
  // would just 409. Agentless hosts get a real Rescan that launches scan.start and shows the banner.
  const { data: matchedCred = {} } = useQuery<Record<string, { cred_kind?: string }>>({
    queryKey: ['asset-vuln-matched-cred', assetId],
    queryFn: async () => (await vulnManagementApi.scan.matchedCredentials([assetId])).data ?? {},
  });
  const isAgentManaged = String(matchedCred[String(assetId)]?.cred_kind || '') === 'agent';
  const rescan = useMutation({
    mutationFn: async () => isAgentManaged
      ? (await vulnManagementApi.agentVulnRescan(assetId)).data
      : (await vulnManagementApi.scan.start(assetId)).data,
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['asset-vuln-scan-latest', assetId] }); },
    onError: (e: any) => { window.alert(e?.response?.data?.detail || 'Could not start the rescan.'); },
  });
  const rescanButton = (
    <button type="button" onClick={() => rescan.mutate()} disabled={rescan.isPending || scanRunning}
      title={isAgentManaged ? "Re-run the CVE match on this agent host's latest telemetry" : 'Launch a fresh scan of this asset'}
      className="inline-flex items-center gap-1.5 h-[33px] px-3 rounded-[10px] border border-[#E8ECEE] bg-white text-[12px] font-semibold text-[#014A81] hover:bg-[#EFF5FA] disabled:opacity-60 whitespace-nowrap">
      {rescan.isPending || scanRunning ? 'Scanning…' : 'Rescan'}
    </button>
  );

  const filtered = L.rows;
  const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const curPage = Math.min(page, totalPages);
  const pageRows = filtered.slice((curPage - 1) * PAGE_SIZE, curPage * PAGE_SIZE);

  const setSevAndReset = (s: string | null) => {
    if (s) L.toggle('severity', s); else if (sevFilter) L.toggle('severity', sevFilter);
  };

  const picker = (label: string) => (
    <InlineLinkPicker
      triggerLabel={label}
      triggerClassName={BTN_PRI}
      items={vulnPickerItems}
      isLoading={vulnsLoading || isLinking}
      emptyText="No vulnerabilities available"
      searchPlaceholder="Search vulnerabilities"
      onSelect={(value: string) => onLinkVulnerability(Number(value))}
      popoverWidth={380}
    />
  );

  // Inline full contextual summary — the SAME FindingDetail the register opens,
  // reached by clicking a linked finding here instead of navigating away.
  if (openVulnId != null) {
    return (
      <div className="flex flex-col gap-2">
        <button
          onClick={() => setOpenVulnId(null)}
          className="self-start inline-flex items-center gap-1 h-[30px] px-2.5 rounded-[9px] border border-[#E8ECEE] bg-white text-[12px] font-semibold text-[#014A81] hover:bg-[#EFF5FA]"
        >
          <ChevronLeft size={15} strokeWidth={2.2} /> Back to findings
        </button>
        <FindingDetail vulnId={openVulnId} />
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-[14px]">
      {scanRunning && (
        <div className="flex items-center gap-2 rounded-[12px] border border-[#BFE0F0] bg-[#F3F9FC] px-3.5 py-2.5 text-[12.5px] text-[#014A81]">
          <svg className="h-4 w-4 animate-spin flex-none text-[#005B96]" viewBox="0 0 24 24" fill="none">
            <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
            <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.37 0 0 5.37 0 12h4z" />
          </svg>
          <span>Scanning host — collecting vulnerabilities. Results appear here when the scan finishes (usually a minute or two for a freshly enrolled host).</span>
        </div>
      )}
      {!scanRunning && scanLatestQ.data?.error && (
        <div role="status" data-scan-note className={`rounded-[12px] border px-3.5 py-2.5 text-[12.5px] ${String(scanLatestQ.data?.status).toLowerCase() === 'failed' ? 'border-[#F3C9C2] bg-[#FDF3F1] text-[#8A2B1D]' : 'border-[#F1DDA8] bg-[#FFF9EA] text-[#7A5600]'}`}>
          <b>Last scan{scanLatestQ.data?.finished_at ? ` (${String(scanLatestQ.data.finished_at).slice(0, 16).replace('T', ' ')} UTC)` : ''}:</b> {String(scanLatestQ.data.error)}
        </div>
      )}
      {/* Risk score + posture summary on top — the risk score matters most, so it is
          lifted above the alerts. Only renders when the asset has findings. */}
      {totalCount > 0 && (
          <div className={CARD}>
            {/* Asset-level Before→After risk score + per-parameter breakdown, averaged
                across the asset's open findings (same 7-signal model as the finding detail). */}
            <div className="border-b border-[#F0F3F5] px-3.5 pt-2.5 pb-2">
              <div className="flex items-center justify-between gap-3 flex-wrap mb-2">
                <span className="font-semibold text-[#0F1F2B] text-[12px]">Risk score · Before → After</span>
                <span className="text-[10.5px] text-[#AEB8C2]">
                  {riskProfile && riskProfile.count > 0
                    ? `averaged across ${riskProfile.count} open finding${riskProfile.count === 1 ? '' : 's'}`
                    : 'open findings on this asset'}
                </span>
              </div>

              {riskProfile && riskProfile.count > 0 ? (
                <>
                  {/* Before → After headline — click a card to open its breakdown */}
                  <div className="flex items-stretch gap-2 mb-2">
                    <button type="button" onClick={() => setOpenRisk(openRisk === 'before' ? null : 'before')}
                      className={`flex-1 text-left border rounded-[10px] px-3 py-1 min-w-0 cursor-pointer transition-colors ${openRisk === 'before' ? 'border-[#8A95A1] bg-[#FAFBFC]' : 'border-[#E8ECEE] hover:bg-[#FAFBFC]'}`}>
                      <div className="flex items-center justify-between gap-1">
                        <div className="text-[9.5px] text-[#8A95A1] uppercase tracking-[0.04em] font-semibold">Before</div>
                        <span className="text-[9px] text-[#AEB8C2]">{openRisk === 'before' ? '▴ hide' : '▾ params'}</span>
                      </div>
                      <div className="text-[10px] text-[#AEB8C2] mb-0.5">CVSS alone · the flaw in the abstract</div>
                      <div className="flex items-baseline gap-1">
                        <span className={`text-[15px] font-semibold leading-none text-[#8A95A1] ${NUM}`}>{riskProfile.raw ?? '—'}</span>
                        <span className="text-[10.5px] text-[#AEB8C2]">/ 100</span>
                      </div>
                    </button>
                    <div className="flex items-center text-[#AEB8C2] text-[15px]">→</div>
                    <button type="button" onClick={() => setOpenRisk(openRisk === 'after' ? null : 'after')}
                      className={`flex-1 text-left border border-[#005B96] rounded-[10px] px-3 py-1 min-w-0 cursor-pointer transition-colors ${openRisk === 'after' ? 'bg-[#EAF4FA]' : 'bg-[#F3F9FC] hover:bg-[#EAF4FA]'}`}>
                      <div className="flex items-center justify-between gap-1">
                        <div className="text-[9.5px] text-[#014A81] uppercase tracking-[0.04em] font-semibold">After</div>
                        <div className="flex items-center gap-1.5">
                          {riskProfile.raw != null && riskProfile.delta !== 0 && (
                            <span className={`rounded-md px-1.5 py-0.5 text-[10px] font-semibold ${riskProfile.delta > 0 ? 'text-[#1F7A54] bg-[#E7F5EE]' : 'text-[#B23A3A] bg-[#FBEAEA]'}`}>
                              {riskProfile.delta > 0 ? '↓' : '↑'}{Math.abs(riskProfile.delta)}
                            </span>
                          )}
                          <span className="text-[9px] text-[#4A7BA8]">{openRisk === 'after' ? '▴ hide' : '▾ factors'}</span>
                        </div>
                      </div>
                      <div className="text-[10px] text-[#8A95A1] mb-0.5">scored on this host</div>
                      <div className="flex items-baseline gap-1">
                        <span className={`text-[15px] font-semibold leading-none text-[#014A81] ${NUM}`}>{riskProfile.contextual}</span>
                        <span className="text-[10.5px] text-[#AEB8C2]">/ 100</span>
                      </div>
                    </button>
                  </div>

                  {/* per-parameter breakdown — shown only for the clicked card */}
                  {openRisk && (() => {
                    const rows = openRisk === 'before'
                      ? (riskProfile.before_groups || [])
                      : riskProfile.groups.flatMap((g: any) => g.rows);
                    return (
                      <div className="rounded-[10px] border border-[#E8ECEE] overflow-hidden">
                        <table className="w-full border-collapse">
                          <thead>
                            <tr>
                              <th className={THC}>Parameter</th>
                              <th className={THC}>{openRisk === 'before' ? 'Makeup · across findings' : 'Evidence · averaged'}</th>
                              <th className={THC + ' text-right'}>Score</th>
                            </tr>
                          </thead>
                          <tbody>
                            {rows.map((r: any) => (
                              <tr key={r.label} className="hover:bg-[#F7FBFA]">
                                <td className={TDC + ' font-medium text-[#0F1F2B]'}>{r.label}</td>
                                <td className={TDC + ' text-[#8A95A1]'}>{r.evidence}</td>
                                <td className={TDC + ' text-right whitespace-nowrap'}>
                                  <span className={`${NUM} font-semibold text-[#0F1F2B]`}>{r.pts}</span>
                                  <span className="text-[#AEB8C2] text-[10.5px]"> / {r.max}</span>
                                  <span className="inline-block align-middle ml-2 w-[44px] h-[5px] rounded-full bg-[#F0F3F5] overflow-hidden">
                                    <span className="block h-full bg-[#005B96]" style={{ width: `${Math.min(100, (r.pts / r.max) * 100)}%` }} />
                                  </span>
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    );
                  })()}
                </>
              ) : null}

              {/* quick open/resolved posture line */}
              <div className="flex flex-wrap items-center gap-x-5 gap-y-1 mt-2.5 text-[11.5px]">
                <span className="text-[#8A95A1]"><b className={`text-[#B23A3A] ${NUM}`}><FindingsNum n={openCount} filters={{ asset: String(assetId) }} label="Open findings on this asset" /></b> open of <b className={NUM}><FindingsNum n={totalCount} filters={{ asset: String(assetId), state: 'all' }} label="Findings on this asset, open and closed" /></b></span>
                <span className="text-[#8A95A1]"><b className={`text-[#C0682F] ${NUM}`}><FindingsNum n={openHighPriority} filters={{ asset: String(assetId), severity: 'critical,high' }} label="Open critical and high findings on this asset" /></b> critical/high to fix first</span>
                <span className="text-[#8A95A1]"><b className={`text-[#1F7A54] ${NUM}`}><FindingsNum n={resolvedCount} filters={{ asset: String(assetId), state: 'closed' }} label="Resolved findings on this asset" /></b> resolved</span>
              </div>
            </div>
            <div className="grid grid-cols-4 gap-[10px] px-4 py-[10px]">
              {([['critical', 'Critical', critN], ['high', 'High', highN], ['medium', 'Medium', medN], ['low', 'Low', lowN]] as const).map(([k, label, n]) => (
                <SevTile key={k} n={n} label={label} sub={pct(n)} colorCls={SEV[k].text} on={sevFilter === k} onClick={() => { L.toggle('severity', k); toTable(); }} />
              ))}
            </div>

            <div className="border-t border-[#F0F3F5] px-4 py-2.5">
              <div className="text-[11px] text-[#8A95A1] mb-1.5">Findings by severity · <FindingsNum n={totalCount} filters={{ asset: String(assetId), state: 'all' }} label="Findings on this asset, open and closed" /> total{otherN > 0 ? ` · ${otherN} informational or unrated (not coloured)` : ''}</div>
              <div className="flex h-[9px] rounded-full overflow-hidden bg-[#F0F3F5]">
                <span className={SEV_DOT.critical} style={{ width: `${(critN / totalCount) * 100}%` }} />
                <span className={SEV_DOT.high} style={{ width: `${(highN / totalCount) * 100}%` }} />
                <span className={SEV_DOT.medium} style={{ width: `${(medN / totalCount) * 100}%` }} />
                <span className={SEV_DOT.low} style={{ width: `${(lowN / totalCount) * 100}%` }} />
                {/* the rest of the bar (track colour) is informational / unrated findings: it used to be painted as "low" */}
              </div>
            </div>

            <div className="border-t border-[#F0F3F5] px-4 py-2">
              <div className="text-[11px] text-[#8A95A1] mb-1.5">By status</div>
              <div className="flex flex-wrap gap-x-[18px] gap-y-2.5">
                {Object.entries(statusCounts).map(([key, n]) => {
                  const meta = statusMeta(key);
                  return (
                    <button key={key} type="button" aria-pressed={statusFilter === key} data-status-count={key} data-count={n} onClick={() => { L.toggle('status', key); toTable(); }}
                      title={`${n} finding${n === 1 ? '' : 's'} with status ${meta.label} — click to ${statusFilter === key ? 'clear the filter' : 'filter the findings below'}`}
                      className={`flex items-center gap-1.5 text-[11.5px] text-[#3A4653] cursor-pointer rounded-md border px-1.5 py-[1px] bg-transparent hover:border-[#9cc0dd] ${statusFilter === key ? 'border-[#005B96] bg-[#EFF5FA]' : 'border-transparent'}`}>
                      <i className={`inline-block w-[7px] h-[7px] rounded-full ${meta.dot}`} />
                      {meta.label} · <b className={`text-[#0F1F2B] font-semibold ${NUM}`}>{n}</b>
                    </button>
                  );
                })}
              </div>
            </div>
          </div>
      )}

      {/* Alerts below the risk score — severity ranking of the list, shared self-fetching component. */}
      <AlertsPanel assetId={assetId} canEdit={canEdit} compact />

      {totalCount > 0 ? (
        <>
          {/* search / severity filter row */}
          <div className="flex flex-wrap items-center gap-[7px]">
            <ListBar def={LISTS.vulns} list={L} className="basis-full" views="asset.vulnerabilities" />
            <button onClick={() => setSevAndReset(null)} className={FILTER_BTN(sevFilter === null)}>
              All {totalCount}
            </button>
            {(['critical', 'high', 'medium', 'low', 'info'] as const).filter((s) => s !== 'info' || sevCount('info') > 0).map((s) => (
              <button key={s} onClick={() => setSevAndReset(s)} className={FILTER_BTN(sevFilter === s)}>
                {cap(s)} {sevCount(s)}
              </button>
            ))}
          </div>

          {/* findings table */}
          <div className={CARD + ' overflow-hidden'}>
            <div className="flex items-center gap-2.5 px-4 py-[13px] border-b border-[#F0F3F5] flex-wrap">
              <div className="flex-1 flex items-center gap-2 text-[12.5px] font-semibold text-[#0F1F2B] min-w-0">
                <Bug size={15} className="flex-none text-[#1F7A54]" strokeWidth={2} />
                Vulnerability findings
                <span className="text-[11px] font-medium text-[#8A95A1] whitespace-nowrap">
                  {openCount} open{totalCount !== openCount ? ` · ${totalCount} total` : ''}
                </span>
              </div>
              <div className="flex items-center gap-2">{rescanButton}{picker('Link Vulnerability')}</div>
            </div>

            {pageRows.length > 0 ? (
              <>
                <div className="overflow-x-auto">
                  <table className="border-collapse w-full min-w-[1160px]">
                    <thead>
                      <tr>
                        <th className={TH}><SortBtn list={L} k="vuln_id">CVE / ID</SortBtn></th>
                        <th className={TH}><SortBtn list={L} k="title">Title</SortBtn></th>
                        <th className={TH} title="What the finding attaches to on this asset: component and port, as the scanner reported them">Attached to</th>
                        <th className={TH}><SortBtn list={L} k="severity">Severity</SortBtn></th>
                        <th className={TH}><SortBtn list={L} k="cvss_score">CVSS</SortBtn></th>
                        <th className={TH} title="EPSS — probability of exploitation in the next 30 days">EPSS</th>
                        <th className={TH} title="A public exploit (GitHub PoC or Exploit-DB) exists">Exploit</th>
                        <th className={TH} title="Raw priority from CVSS / severity alone, before any context">Priority before</th>
                        <th className={TH} title="7-signal contextual composite — the same score the register shows">Priority after</th>
                        <th className={TH}><SortBtn list={L} k="status">Status</SortBtn></th>
                        <th className={TH} title="Remediation SLA horizon (derived from severity when no explicit due date)">SLA / Due</th>
                        <th className={TH}>Assigned</th>
                        <th className={TH}><SortBtn list={L} k="source">Source</SortBtn></th>
                        <th className={TH + ' text-right'}>Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {pageRows.map((vuln) => {
                        const sevKey = (vuln.severity || '').toLowerCase();
                        const stKey = (vuln.status || '').toLowerCase();
                        const sevTone = SEV[sevKey] || SEV_FALLBACK;
                        const stMeta = statusMeta(stKey);
                        return (
                          <tr key={`${vuln.vulnerability_id}-${vuln.link_id || 'link'}`} className="hover:bg-[#F7FBFA]">
                            <td className={TD + ' ' + MONO + ' text-[10.5px] text-[#8A95A1] whitespace-nowrap'}>
                              <Mark text={vuln.vuln_id || `VULN-${vuln.vulnerability_id}`} q={L.q} />
                              {vuln.cve_id && <div className="text-[#3A4653]"><Mark text={vuln.cve_id} q={L.q} /></div>}
                            </td>
                            <td className={TD + ' min-w-[220px] max-w-[340px]'}>
                              <button
                                onClick={() => setOpenVulnId(vuln.vulnerability_id)}
                                className="text-left font-semibold text-[#0F1F2B] text-[11.8px] hover:text-[#014A81] hover:underline break-words"
                              >
                                <Mark text={vuln.title || `Vulnerability #${vuln.vulnerability_id}`} q={L.q} />
                              </button>
                            </td>
                            <td className={TD + ' text-[11px] min-w-[150px]'}>
                              {vuln.affected_component && (
                                <button type="button" onClick={() => jumpInAsset({ tab: 'overview' , ov: 'software', list: 'packages', q: String(vuln.affected_component) })}
                                  title={`Component “${vuln.affected_component}” — open the installed packages of this asset searched for it`}
                                  className="mr-1 max-w-[180px] truncate align-middle cursor-pointer rounded-md border border-[#cfe0f0] bg-[#EFF5FA] px-1.5 py-[1px] text-[10.5px] font-semibold text-[#014A81] hover:border-[#005B96]">
                                  <Mark text={vuln.affected_component} q={L.q} />
                                </button>
                              )}
                              {vuln.affected_port != null && <span className={MONO + ' text-[10.5px]'}><Spec spec={{ kind: 'port', value: vuln.affected_port }}>port <Mark text={vuln.affected_port} q={L.q} /></Spec></span>}
                              {!vuln.affected_component && vuln.affected_port == null && <span className="text-[#AEB8C2]">—</span>}
                            </td>
                            <td className={TD}>
                              <Chip text={vuln.severity || 'unknown'} cls={sevTone.chip} />
                            </td>
                            <td className={TD + ' whitespace-nowrap'}><CvssCell score={vuln.cvss_score ?? undefined} /></td>
                            <td className={TD + ' whitespace-nowrap'}><EpssCell score={vuln.epss_score ?? undefined} percentile={vuln.epss_percentile ?? undefined} /></td>
                            <td className={TD + ' whitespace-nowrap'}><ExploitCell vuln={vuln} /></td>
                            <td className={TD + ' whitespace-nowrap'}><PriorityRawCell v={vuln} /></td>
                            <td className={TD + ' whitespace-nowrap'}><PriorityContextualCell v={vuln} /></td>
                            <td className={TD}>
                              <Chip text={stMeta.label} cls={stMeta.chip} />
                            </td>
                            <td className={TD + ' whitespace-nowrap'}>
                              <SlaCell vuln={{ due_date: vuln.due_date ?? undefined, severity: vuln.severity ?? '', status: vuln.status ?? '', created_at: vuln.vuln_created_at ?? '' }} />
                            </td>
                            <td className={TD + ' whitespace-nowrap'}><OwnerCell name={vuln.assignee_name} size="sm" /></td>
                            <td className={TD + ' whitespace-nowrap'}>
                              {vuln.source_label ? (
                                <span title="Reported by this connector" className="text-[11px] font-semibold text-[#014A81]">
                                  {vuln.source_label}
                                </span>
                              ) : vuln.auto_linked ? (
                                <span
                                  title="Linked automatically by scanner / sync / matcher — review for accuracy"
                                  className="text-[10px] font-semibold uppercase tracking-[0.04em] text-[#1F7A54]"
                                >
                                  Auto
                                </span>
                              ) : vuln.link_source && vuln.link_source !== 'manual' ? (
                                <span className="text-[11px] uppercase tracking-[0.04em] text-[#AEB8C2]">
                                  {vuln.link_source.replace(/_/g, ' ')}
                                </span>
                              ) : (
                                <span className="text-[11.8px] text-[#AEB8C2]">manual</span>
                              )}
                            </td>
                            <td className={TD + ' whitespace-nowrap text-right'}>
                              <button
                                onClick={() => setOpenVulnId(vuln.vulnerability_id)}
                                className="text-[11.8px] font-semibold text-[#014A81] hover:underline"
                              >
                                View
                              </button>
                              <button
                                onClick={() => onUnlinkVulnerability(vuln.vulnerability_id)}
                                disabled={isUnlinking}
                                title="Unlink Vulnerability"
                                className="ml-2.5 align-middle p-1 rounded-md bg-transparent border-none text-[#AEB8C2] disabled:opacity-50"
                                style={{ cursor: isUnlinking ? 'default' : 'pointer' }}
                              >
                                <X size={14} className="inline" />
                              </button>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>

                <div className="flex items-center justify-between gap-2.5 px-4 py-[11px] text-[11px] text-[#8A95A1] flex-wrap">
                  <span>
                    Showing{' '}
                    <b className={`text-[#3A4653] ${NUM}`}>
                      {(curPage - 1) * PAGE_SIZE + 1}–{Math.min(curPage * PAGE_SIZE, filtered.length)}
                    </b>{' '}
                    of <b className={`text-[#3A4653] ${NUM}`}>{filtered.length}</b> finding{filtered.length === 1 ? '' : 's'}
                  </span>
                  {totalPages > 1 && (
                    <div className="flex items-center gap-1">
                      <button
                        className="h-[26px] min-w-[26px] px-1.5 rounded-[7px] border border-[#E8ECEE] bg-white text-[#3A4653] text-[11px] disabled:text-[#AEB8C2]"
                        disabled={curPage === 1}
                        onClick={() => setPage(curPage - 1)}
                      >
                        ‹
                      </button>
                      {pageWindow(curPage, totalPages).map((p, i) =>
                        p === '…' ? (
                          <span key={`dots-${i}`} className="px-[3px] text-[#AEB8C2] text-[11px]">
                            …
                          </span>
                        ) : (
                          <button
                            key={p}
                            onClick={() => setPage(p)}
                            className={`h-[26px] min-w-[26px] px-1.5 rounded-[7px] border text-[11px] ${
                              p === curPage ? 'border-[#005B96] bg-[#005B96] text-white font-semibold' : 'border-[#E8ECEE] bg-white text-[#3A4653]'
                            }`}
                          >
                            {p}
                          </button>
                        )
                      )}
                      <button
                        className="h-[26px] min-w-[26px] px-1.5 rounded-[7px] border border-[#E8ECEE] bg-white text-[#3A4653] text-[11px] disabled:text-[#AEB8C2]"
                        disabled={curPage === totalPages}
                        onClick={() => setPage(curPage + 1)}
                      >
                        ›
                      </button>
                    </div>
                  )}
                </div>
              </>
            ) : (
              <div className="text-center px-5 py-8 text-[12.5px] text-[#8A95A1]">No findings match your filters.</div>
            )}
          </div>
        </>
      ) : (
        // empty-state — same copy + picker as the tab today
        <div className={CARD + ' flex flex-col items-center justify-center text-center px-5 py-12'}>
          <div className="w-14 h-14 rounded-[14px] bg-[#F4F6F7] border border-[#E8ECEE] flex items-center justify-center mb-4">
            <Bug className="h-7 w-7 text-[#AEB8C2]" strokeWidth={2} />
          </div>
          <div className="text-[15px] font-semibold text-[#0F1F2B]">No Vulnerabilities Linked</div>
          <div className="text-[13px] text-[#8A95A1] mt-1">Link vulnerabilities to track asset exposure</div>
          <div className="mt-4 flex items-center justify-center gap-2">{rescanButton}{picker('Link First Vulnerability')}</div>
        </div>
      )}
    </div>
  );
}
