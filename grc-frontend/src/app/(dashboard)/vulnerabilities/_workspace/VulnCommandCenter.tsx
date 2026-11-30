'use client';

/**
 * VulnCommandCenter — the Vulnerabilities "Overview" surface.
 *
 * Executive-grade, insight-led. This tenant's findings carry strong, POPULATED
 * signal in a few dimensions (severity, linked assets, finding type/domain,
 * contextual priority, internet exposure, discovery age, status/lifecycle) and
 * almost NO signal in others (KEV, EPSS, public-exploit, SLA on-time, MTTR —
 * threat-intel enrichment hasn't run). Every panel leads with a populated number
 * turned into a business "so what" (exposure, blast radius, what to fix first and
 * why), then renders it with a premium CAIVA-themed chart — a recharts donut for
 * severity, gradient tracked bars for priority & finding-type, a heat grid for
 * severity×criticality, a treemap for host blast-radius, a segmented pipeline for
 * the remediation lifecycle. The empty-now-but-real-later signals fold into ONE
 * honest, minimized "not scored yet" strip — never a big blank card.
 *
 * Data (all real, all frontend-only — no new backend):
 *   • `dashboard`  — server rollup over the WHOLE register.
 *   • `vulns`      — the register; the open subset drives the composition panels.
 *   • getThreatIntel / getAssetRiskHeatmap / getDomains — cached server aggregates
 *     the client can't cheaply derive (criticality×severity matrix, per-asset
 *     summed priority, de-branded finding-type families).
 *
 * INTERACTIVE (docs/interactive/KIT.md): every finding number, bar, slice, tile and status segment is a
 * <Drill>. Those numbers are counted on the ONE finding basis (/vulnerabilities/summary, the same rows the
 * drawer lists) and recounted under the page cross-filter, each with its own dimension lifted. Figures the
 * basis cannot filter (criticality matrix, hosts affected, patch / mitigation / SLA / MTTR) stay as they
 * were and say "not filtered" while a page filter is on. Charts are the kit's HTML/SVG marks, not
 * recharts: this pane sits inside zoom:0.8.
 *
 * CAIVA tokens only: #005B96 accent, light theme, grey canvas + white cards,
 * Poppins (inherited), soft shadows. Recharts marks are themed to the CAIVA
 * palette (severity semantics / accent), never a default multicolour ramp.
 * Distinct from the Performance dashboard (risk gauge + lenses) and the Asset
 * Inventory Overview. The shell <main> is the scroller — the root stays
 * natural-height + overflowX:hidden (no inner scroll container).
 */

import { createContext, useContext, useMemo, useState, type ReactNode } from 'react';
import { keepPreviousData, useQueries, useQuery } from '@tanstack/react-query';
import {
  Activity, Flame, Globe, Server, Clock3, GitBranch,
  ShieldAlert, ShieldCheck, ArrowRight, FileWarning, Crosshair, Layers,
} from 'lucide-react';
import { vulnManagementApi } from '@/lib/api';
import { BarList, Donut, Drill, FilterChips, HeatGrid, TileMenu, usePageFilters, type Datum, type GridCol, type GridRow } from '@/components/interactive';
import { findingsFlow, findingsSummary } from '@/lib/interactive/api';
import { AGE_OPTIONS } from '@/lib/interactive/entities/findings';
import { without, type Filters } from '@/lib/interactive/filters';
import { NotFiltered } from '../../dashboard/_components/ix';
import WhatChanged from './WhatChanged';
import { shortenVulnTitle, deBrandDomain, type Vulnerability } from './lib';

// ── CAIVA palette (literal, matching the workspace) ──
const AC = '#005B96', ACS = '#014A81', ACSOFT = '#EFF5FA';
// MUTED/FAINT darkened from #8A95A1/#AEB8C2 → legible on white (≈5.3:1 / ≈3.7:1,
// was ≈3.1:1 / ≈2.0:1) while keeping the hierarchy INK > SEC > MUTED > FAINT.
const INK = '#0F1F2B', SEC = '#3A4653', MUTED = '#616C7A', FAINT = '#7B8795';
const BORDER = '#E8ECEE', BORDER2 = '#F0F3F5';
const MONO = 'ui-monospace,Consolas,monospace';
const TNUM: React.CSSProperties = { fontVariantNumeric: 'tabular-nums' };

// Severity tones — Info stays a calm grey so the real heat (crit/high) reads
// against a quiet majority instead of a wall of colour.
const SEV = {
  critical: { c: '#C2453F', label: 'Critical' },
  high: { c: '#C0682F', label: 'High' },
  medium: { c: '#E0AF33', label: 'Medium' },
  low: { c: '#1F7A54', label: 'Low' },
  info: { c: '#AEB8C2', label: 'Info' },
} as const;
type SevKey = keyof typeof SEV;
const SEV_ORDER: SevKey[] = ['critical', 'high', 'medium', 'low', 'info'];
const SEV_RANK: Record<SevKey, number> = { critical: 5, high: 4, medium: 3, low: 2, info: 1 };
const EXPOSED_TONE = '#7A5AC9';

// Status — CAIVA-mapped (not a stock multicolour ramp).
const STATUS: Record<string, { c: string; label: string }> = {
  open: { c: '#C2453F', label: 'Open' },
  in_progress: { c: '#E0AF33', label: 'In progress' },
  remediated: { c: '#4C7A9C', label: 'Remediated' },
  verified: { c: '#1F7A54', label: 'Verified' },
  closed: { c: '#AEB8C2', label: 'Closed' },
  accepted: { c: '#7A5AC9', label: 'Risk accepted' },
  false_positive: { c: '#CBD3DA', label: 'False positive' },
  auto_closed_fixed: { c: '#2E8B6B', label: 'Closed · verified' },
  auto_closed_decommissioned: { c: '#AEB8C2', label: 'Closed · retired' },
};
const RESOLVED = new Set(['resolved', 'remediated', 'verified', 'closed', 'accepted', 'false_positive', 'auto_closed_decommissioned', 'auto_closed_fixed']);
// "Resolved" = real remediations only: a false positive is not a finding (the server drops it from by_status /
// totals) and a retired-asset closure ('Closed · retired') is shown in the bar but is not a fix.
const CLOSED_LIKE = new Set(['remediated', 'verified', 'closed', 'accepted', 'auto_closed_fixed']);

// Contextual-priority tiers (composite_priority is 0–10; shown ×10 → 0–100).
const PRIO: { k: 'critical' | 'high' | 'medium' | 'low' | 'unscored'; label: string; c: string; hint: string }[] = [
  { k: 'critical', label: 'Critical', c: '#C2453F', hint: '≥90' },
  { k: 'high', label: 'High', c: '#C0682F', hint: '70–89' },
  { k: 'medium', label: 'Medium', c: '#E0AF33', hint: '40–69' },
  { k: 'low', label: 'Low', c: '#1F7A54', hint: '<40' },
  { k: 'unscored', label: 'Unscored', c: '#CBD3DA', hint: 'not yet' },
];

const AGING_ORDER = ['0-7 days', '8-30 days', '31-90 days', '90+ days'];
const AGING_LABEL: Record<string, string> = { '0-7 days': '0–7d', '8-30 days': '8–30d', '31-90 days': '31–90d', '90+ days': '90d+' };
const AGING_COLOR = ['#1F7A54', '#E0AF33', '#C0682F', '#C2453F'];

const normSev = (s?: string): SevKey => { const k = (s || '').toLowerCase(); return (k in SEV ? k : k === 'informational' ? 'info' : 'info') as SevKey; };
const worseSev = (a: string | undefined, b: string | undefined): SevKey => (SEV_RANK[normSev(a)] >= SEV_RANK[normSev(b)] ? normSev(a) : normSev(b));
const hasExploit = (v: Vulnerability) => (v.public_exploit_count ?? 0) > 0 || (v.exploitdb_count ?? 0) > 0 || !!v.kev_flag;
const isExposed = (v: Vulnerability) => !!v.internet_facing || !!v.internet_exposed;
const ctx = (v: Vulnerability) => (v.composite_priority == null ? null : Math.round(v.composite_priority * 10));
const prioTier = (v: Vulnerability): typeof PRIO[number]['k'] => {
  const s = ctx(v);
  if (s == null) return 'unscored';
  return s >= 90 ? 'critical' : s >= 70 ? 'high' : s >= 40 ? 'medium' : 'low';
};
const ageDays = (v: Vulnerability) => { const b = v.discovered_at || v.created_at; return b ? Math.floor((Date.now() - new Date(b).getTime()) / 864e5) : null; };
const pct = (n: number, d: number) => (d > 0 ? Math.round((n / d) * 100) : 0);
// Why-fix-this drivers — turns the action queue from a list into "fix BECAUSE".
const drivers = (v: Vulnerability): { t: string; c: string }[] => {
  const out: { t: string; c: string }[] = [];
  if (v.kev_flag) out.push({ t: 'KEV', c: '#C2453F' });
  if ((v.public_exploit_count ?? 0) > 0 || (v.exploitdb_count ?? 0) > 0) out.push({ t: 'Public exploit', c: '#C0682F' });
  if (isExposed(v)) out.push({ t: 'Internet-facing', c: EXPOSED_TONE });
  if ((v.cvss_score ?? 0) >= 9) out.push({ t: `CVSS ${(v.cvss_score as number).toFixed(1)}`, c: '#9A6410' });
  return out;
};

// ── server aggregate shapes (reused from the standalone dashboard) ──
interface ThreatIntel {
  kev_exposure?: { kev: number; non_kev: number };
  priority_buckets?: { critical: number; high: number; medium: number; low: number; unscored: number };
  epss_bands?: { very_high: number; high: number; moderate: number; low: number; negligible: number; unscored: number };
  asset_criticality_matrix?: Array<{ asset_criticality: string; critical: number; high: number; medium: number; low: number; info: number }>;
  enrichment_coverage?: { total_open: number; enriched: number; kev_count: number; epss_count: number };
}
interface HeatmapRow { asset_id: number; asset_name: string; criticality?: string | null; open_vuln_count: number; kev_count: number; total_priority_sum: number; }
interface Heatmap { assets?: HeatmapRow[]; summary?: { total_assets: number; total_open_vulns: number }; }
interface DomainRow { family: string; total: number; worst_severity: string; }

// Richer than the component strictly needs; every field optional so the
// narrower `dashboard` passed by the workspace stays structurally assignable.
interface OverviewDashboard {
  total_vulnerabilities?: number;
  open_vulnerabilities?: number;              // deduped-distinct OPEN count (shared metric)
  by_severity?: Record<string, number>;
  open_by_severity?: Record<string, number>;   // OPEN distinct findings only — sums to open_vulnerabilities
  by_status?: Record<string, number>;
  contextual_priority?: { urgent?: number; moderate?: number; low?: number };
  aging_buckets?: Record<string, number>;
  internet_exposed_count?: number;
  with_cve_count?: number;
  no_exploit_count?: number;
  patch_count?: number;
  mitigation_coverage?: { with_mitigations?: number; without_mitigations?: number };
  top_affected_assets?: Array<{ asset_id: number; asset_name: string; vulnerability_count: number }>;
  kev_count?: number;
  exploit_count?: number;
  high_epss_count?: number;
  overdue_count?: number;
  mttr_days?: number | null;
  sla_compliance?: Record<string, { compliance_rate?: number }>;
}

// ── shared style atoms ──
// Cards are flex columns so, inside the stretch-equal rows, their main content block can grow
// with flex:1 to fill the shared height — no big blank bottoms, both cards in a row aligned.
const card: React.CSSProperties = { background: '#fff', border: `1px solid ${BORDER}`, borderRadius: 16, boxShadow: '0 1px 2px rgba(16,24,40,.05), 0 8px 22px -14px rgba(16,24,40,.16)', display: 'flex', flexDirection: 'column' };
const cap: React.CSSProperties = { fontSize: 10, fontWeight: 700, letterSpacing: '.07em', textTransform: 'uppercase', color: FAINT };
// Flex rows with flex-grow children → a wrapped card always fills its row.
const row: React.CSSProperties = { display: 'flex', flexWrap: 'wrap', gap: 12 };

// An inline number that drills. Until the basis has answered (Ready) it is plain text: never a number
// that disagrees with its own drawer.
const Ready = createContext(false);
function N({ f, n, label, tone, children }: { f: Filters; n: number; label: string; tone?: string; children?: ReactNode }) {
  const ready = useContext(Ready);
  return <Drill as="span" variant="text" entity="findings" filters={f} count={n} label={label} disabled={!ready} style={{ fontWeight: 700, color: tone ?? INK, ...TNUM }}>{children ?? n}</Drill>;
}

export default function VulnCommandCenter({
  vulns, dashboard, onView,
}: {
  vulns: Vulnerability[];
  dashboard?: OverviewDashboard;
  onView: (v: Vulnerability) => void;
}) {
  // Server aggregates the client can't cheaply derive (cached shared keys).
  const { data: threat } = useQuery({ queryKey: ['vuln-threat-intel'], queryFn: async () => (await vulnManagementApi.dashboard.getThreatIntel()).data as ThreatIntel, staleTime: 60_000 });
  const { data: heatmap } = useQuery({ queryKey: ['vuln-asset-heatmap'], queryFn: async () => (await vulnManagementApi.dashboard.getAssetRiskHeatmap()).data as Heatmap, staleTime: 60_000 });
  // Reuses the page's existing ['vuln-domains'] query key → shared cache, no extra request.
  const { data: domainsResp } = useQuery({ queryKey: ['vuln-domains'], queryFn: async () => (await vulnManagementApi.vulnerabilities.getDomains()).data as { domains?: DomainRow[] }, staleTime: 60_000 });

  // The finding basis under the page cross-filter. Each breakdown lifts the filter on its own dimension,
  // so a number always equals the drawer total of (page filters + that mark).
  const pf = usePageFilters();
  const P = pf.filters;
  const sumQ = (key: string, f: Filters, by?: string) => ({
    queryKey: ['idash', 'vuln-overview', key, f], queryFn: () => findingsSummary(f, by), staleTime: 60_000, placeholderData: keepPreviousData, retry: 1,
  });
  const sum = useQuery(sumQ('open', P, 'asset'));   // groups = the hosts that carry a matching finding
  const ch = useQuery(sumQ('crit-high', { ...P, severity: P.severity ? P.severity.split(',').filter((v) => v === 'critical' || v === 'high').join(',') || 'none' : 'critical,high' }));   // within a severity page filter, never wider than it
  const fam = useQuery(sumQ('family', without(P, ['family']), 'family'));
  const pri = useQuery(sumQ('priority', without(P, ['priority']), 'priority'));
  const life = useQuery(sumQ('status', { ...without(P, ['status']), state: 'all' }, 'status'));
  const done = useQuery(sumQ('closed', { ...without(P, ['status']), state: 'closed' }));
  const od = useQuery(sumQ('overdue', { ...P, overdue: '1' }));
  const B = sum.data?.findings;
  const ready = !!B && !!ch.data && !!fam.data && !!pri.data && !!life.data && !!done.data && !!od.data;   // drills wait for the basis
  const busy = [sum, ch, fam, pri, life, done, od].some((q) => q.isFetching && !q.isLoading);

  const m = useMemo(() => {
    const all = vulns || [];
    const open = all.filter((v) => !RESOLVED.has((v.status || '').toLowerCase()));
    // The headline "Open" count is the DEDUPED-distinct open number (shared distinct_vuln_count),
    // so it reconciles with the IT Asset Inventory and AI Pentest surfaces — not the raw register list.
    // `open` (the raw-list array) still drives the severity composition breakdown below.
    const totalOpen = sum.data?.total ?? dashboard?.open_vulnerabilities ?? open.length;

    // ── Severity composition of open findings (the lead story) ──
    // Severity counts come from the server dashboard's deduped by_severity (whole register), NOT the
    // newest-500 list sample — a recent info-heavy scan can flood that window and zero out the donut.
    const sevDist = SEV_ORDER.map((k) => ({ k, label: SEV[k].label, c: SEV[k].c, n: B?.by_severity?.[k] ?? (dashboard?.open_by_severity ?? dashboard?.by_severity)?.[k] ?? open.filter((v) => normSev(v.severity) === k).length }));
    const critHigh = sevDist[0].n + sevDist[1].n;
    const sevMax = Math.max(1, ...sevDist.map((x) => x.n));

    // ── Populated headline stats (all server/real, never dashes) ──
    const exposed = B?.internet_exposed ?? dashboard?.internet_exposed_count ?? open.filter(isExposed).length;
    const withCve = B?.with_cve ?? dashboard?.with_cve_count ?? open.filter((v) => !!v.cve_id).length;
    // Hosts on the basis (inventory assets linked to a matching open finding) — the same hosts the tiles below drill into.
    const hostIds = sum.data?.groups?.filter((g) => g.key !== 'none').map((g) => g.key) ?? null;
    const distinctAssets = hostIds?.length ?? heatmap?.summary?.total_assets ?? new Set(open.flatMap((v) => v.linked_assets ?? [])).size;
    // The "wow" exposure stat — what an adversary reaches first.
    const exposedCritHigh = ch.data?.findings.internet_exposed ?? open.filter((v) => isExposed(v) && (normSev(v.severity) === 'critical' || normSev(v.severity) === 'high')).length;

    // ── Contextual priority tiers ──
    const pbServer = threat?.priority_buckets;
    const pbBasis = pri.data?.groups && Object.fromEntries(pri.data.groups.map((g) => [g.key, g.count]));
    const prio = PRIO.map((p) => ({
      ...p,
      n: pbBasis ? pbBasis[p.k] ?? 0 : pbServer?.[p.k] ?? open.filter((v) => prioTier(v) === p.k).length,
    }));
    const prioMax = Math.max(1, ...prio.map((p) => p.n));
    const prioActionable = prio[0].n + prio[1].n; // critical + high (contextual)

    // ── Finding type / domain (server-accurate, de-branded) ──
    const rawDomains = domainsResp?.domains ?? [];
    const domMap = new Map<string, { n: number; sev: SevKey; keys?: string[] }>();
    if (fam.data?.groups) {
      // Basis groups (one per raw family), folded under their de-branded label; `keys` = the drill filter.
      const worst = new Map(rawDomains.map((d) => [(d.family || 'uncategorized').trim().toLowerCase(), normSev(d.worst_severity)]));
      for (const g of fam.data.groups) {
        const label = deBrandDomain(g.label);
        const cur = domMap.get(label);
        const sev = worst.get(g.key) ?? 'info';
        domMap.set(label, { n: (cur?.n ?? 0) + g.count, sev: cur ? worseSev(cur.sev, sev) : sev, keys: [...(cur?.keys ?? []), g.key] });
      }
    } else if (rawDomains.length) {
      for (const d of rawDomains) {
        const label = deBrandDomain(d.family);
        const cur = domMap.get(label);
        domMap.set(label, { n: (cur?.n ?? 0) + (d.total ?? 0), sev: cur ? worseSev(cur.sev, d.worst_severity) : normSev(d.worst_severity) });
      }
    } else {
      // Fallback: group the open set by de-branded plugin family.
      for (const v of open) {
        const label = deBrandDomain(v.plugin_family);
        const cur = domMap.get(label);
        domMap.set(label, { n: (cur?.n ?? 0) + 1, sev: cur ? worseSev(cur.sev, v.severity) : normSev(v.severity) });
      }
    }
    const domains = Array.from(domMap.entries()).map(([label, x]) => ({ label, n: x.n, sev: x.sev, c: SEV[x.sev].c, keys: x.keys })).sort((a, b) => b.n - a.n).slice(0, 7);
    const domainMax = Math.max(1, ...domains.map((d) => d.n));
    const domainTotal = domains.reduce((s, d) => s + d.n, 0);

    // ── Asset blast radius / choke-points (server heatmap, else dashboard) ──
    let assetRows: HeatmapRow[] = heatmap?.assets ?? [];
    // On the basis: per-asset open findings under the page filter (top 8, worst first) — each tile drills.
    if (B?.top_assets) assetRows = B.top_assets.map((a) => ({ asset_id: a.asset_id, asset_name: a.name, criticality: null, open_vuln_count: a.open, kev_count: 0, total_priority_sum: 0 }));
    else if (!assetRows.length && dashboard?.top_affected_assets?.length) {
      assetRows = dashboard.top_affected_assets.map((a) => ({ asset_id: a.asset_id, asset_name: a.asset_name, criticality: null, open_vuln_count: a.vulnerability_count, kev_count: 0, total_priority_sum: 0 }));
    }
    const topAssets = [...assetRows].sort((a, b) => (b.open_vuln_count - a.open_vuln_count) || (b.total_priority_sum - a.total_priority_sum)).slice(0, 10);
    // No heatmap → the fallback is only the top 5 hosts, so a share would always read 100%; 0 shows the neutral line.
    const assetOpenTotal = B ? totalOpen : heatmap?.summary?.total_open_vulns ?? 0;
    // a finding on two hosts counts under both, so the share is capped
    const topShare = Math.min(100, pct(topAssets.reduce((s, a) => s + a.open_vuln_count, 0), assetOpenTotal));
    const assetMax = Math.max(1, ...topAssets.map((a) => a.open_vuln_count));
    const top1 = topAssets[0];


    // ── Discovery-age backlog (server aging_buckets, else client) ──
    const agingSrc = B?.by_age ?? (dashboard?.aging_buckets && Object.keys(dashboard.aging_buckets).length ? dashboard.aging_buckets : null);
    const aging = AGING_ORDER.map((key, i) => {
      let n: number;
      if (agingSrc) n = agingSrc[key] ?? 0;
      else n = open.filter((v) => { const d = ageDays(v); if (d == null) return false; return key === '0-7 days' ? d <= 7 : key === '8-30 days' ? d > 7 && d <= 30 : key === '31-90 days' ? d > 30 && d <= 90 : d > 90; }).length;
      return { label: AGING_LABEL[key], n, c: AGING_COLOR[i] };
    });
    const stubborn = aging[3].n; // 90d+
    const fresh = aging[0].n; // 0–7d

    // ── Remediation posture — full lifecycle (server by_status over ALL) ──
    const byStatusRaw = (life.data?.groups && Object.fromEntries(life.data.groups.map((g) => [g.key, g.count]))) ?? dashboard?.by_status ?? all.reduce<Record<string, number>>((a, v) => { const s = (v.status || 'open').toLowerCase(); a[s] = (a[s] || 0) + 1; return a; }, {});
    const statusDist = Object.entries(byStatusRaw).filter(([k, n]) => n > 0 && k !== 'false_positive').map(([k, n]) => ({ k, n, c: STATUS[k]?.c || '#CBD3DA', label: STATUS[k]?.label || k.replace(/_/g, ' ') })).sort((a, b) => b.n - a.n);
    const statusTotal = statusDist.reduce((s, x) => s + x.n, 0);
    const registerTotal = life.data?.total ?? dashboard?.total_vulnerabilities ?? (statusTotal || all.length);
    const closedCount = done.data?.total ?? Object.entries(byStatusRaw).reduce((s, [k, n]) => s + (CLOSED_LIKE.has(k) ? n : 0), 0);
    const fixAvailable = dashboard?.patch_count ?? open.filter((v) => Array.isArray(v.patch_references) && v.patch_references.length > 0).length;
    const mitigated = dashboard?.mitigation_coverage?.with_mitigations ?? 0;

    // ── Fix-first — top open by contextual priority ──
    const fixFirst = [...open].sort((a, b) => (ctx(b) ?? -1) - (ctx(a) ?? -1)).slice(0, 8);

    // ── Honest "not scored yet" threat-intel signals ──
    const ec = threat?.enrichment_coverage;
    const kev = B?.kev ?? dashboard?.kev_count ?? threat?.kev_exposure?.kev ?? open.filter((v) => !!v.kev_flag).length;
    const publicExploit = B?.public_exploit ?? dashboard?.exploit_count ?? open.filter(hasExploit).length;
    const epssScored = ec?.epss_count ?? dashboard?.high_epss_count ?? 0;
    const overdue = od.data?.total ?? dashboard?.overdue_count ?? 0;
    const mttr = dashboard?.mttr_days ?? null;
    const slaRates = dashboard?.sla_compliance ? Object.values(dashboard.sla_compliance).map((x) => x.compliance_rate ?? 0).filter((r) => r > 0) : [];
    const slaPct = slaRates.length ? Math.round(slaRates.reduce((s, r) => s + r, 0) / slaRates.length) : null;
    const enriched = ec?.enriched ?? 0;
    const enrichBase = ec?.total_open ?? totalOpen;

    return {
      totalOpen, registerTotal, sevDist, critHigh, exposed, withCve, distinctAssets, hostIds, exposedCritHigh,
      prio, prioMax, prioActionable, domains, domainTotal,
      topAssets, topShare, assetMax, top1,
      aging, stubborn, fresh, statusDist, statusTotal, closedCount, fixAvailable, mitigated,
      fixFirst, kev, publicExploit, epssScored, overdue, mttr, slaPct, enriched, enrichBase,
    };
  }, [vulns, dashboard, threat, heatmap, domainsResp, sum.data, ch.data, fam.data, pri.data, life.data, done.data, od.data]);

  const closedPct = pct(m.closedCount, m.registerTotal);

  /* Severity × asset criticality, on the basis: one row per criticality of the hosts that carry a matching
     finding (criticality from the asset heat-map payload) plus "No linked asset"; each row is one summary
     call filtered to those hosts, so every cell, row total and column header equals its drill total. */
  const critOf = new Map((heatmap?.assets ?? []).map((a) => [String(a.asset_id), (a.criticality || 'unrated').toLowerCase()]));
  const hostsBy = new Map<string, string[]>();
  for (const id of m.hostIds ?? []) { const c = critOf.get(id) ?? 'unrated'; hostsBy.set(c, [...(hostsBy.get(c) ?? []), id]); }
  const CRIT_ORDER = ['critical', 'high', 'medium', 'low'];
  const critKeys = [...CRIT_ORDER.filter((c) => hostsBy.has(c)), ...Array.from(hostsBy.keys()).filter((c) => !CRIT_ORDER.includes(c))];
  const critSpec = [
    ...critKeys.map((c) => ({ key: c, label: c === 'unrated' ? 'Unrated asset' : `${c[0].toUpperCase()}${c.slice(1)} asset`, asset: hostsBy.get(c)!.join(',') })),
    { key: 'none', label: 'No linked asset', asset: 'none' },
  ];
  const crit = useQueries({ queries: critSpec.map((r) => sumQ(`crit-${r.key}`, { ...P, asset: r.asset })) });
  const critReady = ready && !!m.hostIds && crit.every((q) => !!q.data);
  const critRows: GridRow[] = critSpec.map((r, i) => ({ key: r.key, label: r.label, c: AC, filters: { asset: r.asset }, total: crit[i]?.data?.total ?? 0 }));
  const critCols: GridCol[] = m.sevDist.map((d) => ({ key: d.k, label: d.label, filters: { severity: d.k }, total: d.n }));
  const critCell = (rowKey: string, sev: string) => crit[critSpec.findIndex((r) => r.key === rowKey)]?.data?.findings.by_severity?.[sev] ?? 0;
  // The danger corner: Critical/High findings on business-critical (critical / high) assets.
  const dangerCorner = ['critical', 'high'].filter((c) => hostsBy.has(c)).reduce((s, c) => s + critCell(c, 'critical') + critCell(c, 'high'), 0);

  // "Why did this number change?": what entered and what left the open backlog in the last 7 days.
  const week = useQuery({ queryKey: ['idash', 'vuln-overview', 'week', P], queryFn: () => findingsFlow(P, 7), staleTime: 60_000, placeholderData: keepPreviousData, retry: 1 });
  const [whyOpen, setWhyOpen] = useState(false);
  const weekSpan = week.data ? `${week.data.start_at.slice(0, 10)}..${week.data.end_at.slice(0, 10)}` : '';

  /* What each mark stands for (KIT §1: the datum's keys override the page filter on the same key). */
  const CH: Filters = { severity: 'critical,high' };
  const WEB: Filters = { internet_facing: '1' };
  const LIFE: Filters = { state: 'all', status: '' };           // every lifecycle state: lifts a status page filter
  const sevData: Datum[] = m.sevDist.map((d) => ({ key: d.k, label: d.label, n: d.n, c: d.c, filters: { severity: d.k } }));
  const prioData: Datum[] = m.prio.map((p) => ({ key: p.k, label: p.label, n: p.n, c: p.c, hint: p.hint, filters: { priority: p.k } }));
  // title in the card's own words: the raw families behind "Penetration test" are engine names the product never shows
  const typeData: Datum[] = m.domains.map((d) => ({ key: d.label, label: d.label, n: d.n, c: d.c, filters: { family: (d.keys ?? []).join(';') }, title: `Open findings · Type: ${d.label}` }));
  const ageData: Datum[] = m.aging.map((a, i) => ({ key: AGE_OPTIONS[i].value, label: a.label, n: a.n, c: a.c, filters: { age: AGE_OPTIONS[i].value } }));
  const menu = (title: string, filters: Filters = {}) => <TileMenu entity="findings" filters={filters} title={title} />;

  // Hosts are assets, not findings: the number drills into the asset list (no page cross-filter on it).
  const hosts = (
    <Drill as="span" variant="text" entity="assets" scope="none" filters={{ id: m.hostIds?.length ? m.hostIds.join(',') : '0' }} count={m.distinctAssets} label="Assets with open findings"
      title="Assets with open findings" disabled={!ready || !m.hostIds} style={{ fontWeight: 700, color: INK, ...TNUM }}>{m.distinctAssets}</Drill>
  );
  // Headline chips — every one is a populated, high-signal number.
  const chips: { label: string; value: number; sub: ReactNode; Icon: typeof Flame; tone: string; f?: Filters }[] = [
    { label: 'Critical + High', value: m.critHigh, sub: <><N f={CH} n={m.critHigh} label="Critical and high findings (the share's numerator)" tone="inherit">{pct(m.critHigh, m.totalOpen)}%</N> of what's open</>, Icon: Flame, tone: m.critHigh ? '#C0682F' : INK, f: CH },
    { label: 'Internet-reachable', value: m.exposed, sub: <><N f={{ ...CH, ...WEB }} n={m.exposedCritHigh} label="Critical and high findings on internet-facing assets" tone="inherit" /> of them Critical/High</>, Icon: Globe, tone: m.exposed ? EXPOSED_TONE : INK, f: WEB },
    { label: 'Hosts affected', value: m.distinctAssets, sub: 'carrying ≥1 open finding', Icon: Server, tone: INK },
    { label: 'Carry a CVE', value: m.withCve, sub: 'externally catalogued', Icon: FileWarning, tone: INK, f: { has_cve: '1' } },
  ];

  // Threat-intel / SLA coverage figures — populated or honest, for the signal-coverage card.
  const covStats: { label: string; value: number | string; tone: string; f?: Filters }[] = [
    { label: 'KEV CVEs', value: m.kev, tone: m.kev ? '#C2453F' : FAINT, f: { kev: '1' } },
    { label: 'Public exploit', value: m.publicExploit, tone: m.publicExploit ? '#C0682F' : FAINT, f: { has_exploit: '1' } },
    { label: 'Probability-scored', value: m.epssScored, tone: m.epssScored ? AC : FAINT },
    { label: 'Overdue', value: m.overdue, tone: m.overdue ? '#C2453F' : FAINT, f: { overdue: '1' } },
    { label: 'SLA on-time', value: m.slaPct == null ? '—' : `${m.slaPct}%`, tone: FAINT },
    { label: 'MTTR', value: m.mttr == null ? '—' : `${m.mttr}d`, tone: FAINT },
  ];

  return (
    <Ready.Provider value={ready}>
    <div data-vuln-overview aria-busy={busy || undefined} style={{ overflowX: 'hidden', display: 'flex', flexDirection: 'column', gap: 12, color: INK, fontSize: 13.5, paddingBottom: 18 }}>
      {/* the page cross-filter: floats, takes no height */}
      <FilterChips entity="findings" label="Page filtered by" floating />

      {/* ══ TOP STRIP — thin executive summary (the ONE allowed full-width element) ══ */}
      <section style={{ ...card, padding: '11px 16px', background: 'linear-gradient(180deg,#FFFFFF 0%, #FBFDFE 100%)', borderLeft: `3px solid ${AC}` }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 14, flexWrap: 'wrap' }}>
          <span style={{ width: 30, height: 30, borderRadius: 9, background: `${AC}14`, color: ACS, display: 'grid', placeItems: 'center', flex: 'none' }}><Activity size={16} /></span>
          <div style={{ flex: '1 1 300px', minWidth: 0 }}>
            <span style={cap}>Open security posture</span>
            <p style={{ fontSize: 12.5, color: SEC, lineHeight: 1.5, margin: '2px 0 0' }}>
              {m.totalOpen === 0 ? 'No open findings in the register — the backlog is clear.' : <>
                <N f={CH} n={m.critHigh} label="Critical and high findings" /> of <N f={{}} n={m.totalOpen} label="Open findings" tone="inherit" /> open findings are <b style={{ color: '#C0682F' }}>Critical or High</b>, concentrated on {hosts} asset{m.distinctAssets === 1 ? '' : 's'} with open findings.{m.exposedCritHigh > 0 ? <> <N f={{ ...CH, ...WEB }} n={m.exposedCritHigh} label="Critical and high findings on internet-facing assets" tone={EXPOSED_TONE} /> of them are reachable from the internet — the surface an adversary reaches first.</> : m.exposed > 0 ? <> <b style={{ color: EXPOSED_TONE }}>{m.exposed}</b> sit on internet-facing hosts.</> : ''}
              </>}
            </p>
          </div>
          <div style={{ display: 'flex', gap: 20, flexWrap: 'wrap', alignItems: 'center' }}>
            <MiniStat label="In register" value={<N f={LIFE} n={m.registerTotal} label="Findings in the register, every state" />} tone={INK} />
            <MiniStat label="Open" value={<N f={{}} n={m.totalOpen} label="Open findings" tone={m.totalOpen ? '#C0682F' : INK} />} tone={INK} />
            {week.data && (
              <MiniStat label="Last 7 days" tone={INK} value={<span data-why-changed style={{ fontSize: 13 }} title="What entered and what left the backlog in the last 7 days">
                <N f={{ first: weekSpan, state: 'all' }} n={week.data.added} label="Findings first detected in the last 7 days" tone="#C0682F">+{week.data.added}</N>{' new · '}
                <N f={{ resolved: weekSpan, state: 'all', raw: '1' }} n={week.data.resolved} label="Findings resolved in the last 7 days" tone="#1F7A54">−{week.data.resolved}</N>{' resolved'}
              </span>} />
            )}
            <button type="button" data-why-button onClick={() => setWhyOpen(true)} title="What entered and what left the open backlog, as two dated lists (7 / 30 / 90 days)"
              style={{ all: 'unset', cursor: 'pointer', fontSize: 11.5, fontWeight: 600, color: AC, border: `1px solid ${AC}40`, borderRadius: 8, padding: '4px 9px', whiteSpace: 'nowrap' }}>What changed?</button>
            <MiniStat label="Resolved" value={<N f={{ state: 'closed', status: '' }} n={m.closedCount} label="Resolved findings" tone="#1F7A54">{closedPct}%</N>} tone="#1F7A54" />
          </div>
        </div>
      </section>

      {/* ══ ROW 1 — open by severity · exposure & reach ══ */}
      <div style={row}>
        <section data-tile aria-label="Open by severity" style={{ ...card, padding: '15px 17px', flex: '1 1 340px', minWidth: 0 }}>
          <CardHead title="Open by severity" sub="the register's severity mix" Icon={Activity} menu={menu('Open findings by severity')} />
          <Insight>{m.critHigh > 0
            ? <><N f={{ severity: 'critical,high' }} n={m.critHigh} label="Open Critical and High findings" tone="#C0682F">{m.critHigh}</N> of <N f={{}} n={m.totalOpen} label="Open findings" /> open (<N f={{ severity: 'critical,high' }} n={m.critHigh} label="Open Critical and High findings">{pct(m.critHigh, m.totalOpen)}%</N>) are Critical/High; the remainder is lower-severity noise that can wait.</>
            : <>No Critical or High findings are open — the mix is entirely lower-severity.</>}</Insight>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 18, alignItems: 'center', justifyContent: 'center', marginTop: 12, flex: 1 }}>
            {/* premium recharts donut + centred total */}
            <Donut entity="findings" parts={sevData} size={176} thickness={22} label="Open findings by severity"
              center={<div style={{ pointerEvents: 'auto' }}><div style={{ fontSize: 42, fontWeight: 700, lineHeight: 1, color: INK, ...TNUM }}><N f={{}} n={m.totalOpen} label="Open findings" /></div><div style={{ fontSize: 9.5, letterSpacing: '.13em', color: FAINT, marginTop: 4, fontWeight: 600 }}>OPEN FINDINGS</div></div>} />
            {/* severity composition — the distribution, spelled out; every row drills */}
            <div style={{ flex: '1 1 190px', minWidth: 0 }}>
              <span style={cap}>Severity composition</span>
              <div style={{ marginTop: 6 }}><BarList entity="findings" rows={sevData} labelWidth={62} /></div>
            </div>
          </div>
        </section>

        <section data-tile aria-label="Exposure and reach" style={{ ...card, padding: '15px 17px', flex: '1 1 340px', minWidth: 0 }}>
          <CardHead title="Exposure & reach" sub="what an adversary can touch first" Icon={Globe} menu={menu('Open findings on internet-facing assets', WEB)} />
          <Insight>{m.exposed > 0
            ? <><N f={WEB} n={m.exposed} label="Open findings on internet-facing hosts" tone={EXPOSED_TONE} /> open finding{m.exposed === 1 ? '' : 's'} sit on internet-facing hosts{m.exposedCritHigh > 0 ? <>, <N f={{ ...WEB, severity: 'critical,high' }} n={m.exposedCritHigh} label="Critical and High findings on internet-facing hosts" tone="#C0682F" /> of them Critical/High — the first surface an attacker reaches</> : ''}.</>
            : <>Nothing open is internet-facing — exposure is contained to internal hosts.</>}</Insight>
          <div style={{ marginTop: 12, display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0,1fr))', gap: 10, flex: 1, gridAutoRows: 'minmax(0, 1fr)' }}>
            {chips.map((c) => {
              const tone = c.tone === INK ? AC : c.tone;
              return (
                <div key={c.label} style={{ display: 'flex', alignItems: 'center', gap: 10, border: `1px solid ${BORDER2}`, borderRadius: 12, padding: '9px 11px', background: '#fff', minWidth: 0, boxShadow: '0 1px 2px rgba(16,24,40,.03)' }}>
                  <span style={{ width: 34, height: 34, borderRadius: 9, background: `${tone}14`, color: tone, display: 'grid', placeItems: 'center', flex: 'none' }}><c.Icon size={16} /></span>
                  <div style={{ minWidth: 0 }}>
                    <div style={{ fontSize: 10.5, color: MUTED, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{c.label}</div>
                    <div style={{ fontSize: 22, fontWeight: 700, color: c.tone, lineHeight: 1.12, ...TNUM }}>{c.f ? <N f={c.f} n={c.value} label={c.label} tone={c.tone} /> : hosts}</div>
                    <div style={{ fontSize: 10, color: FAINT, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{c.sub}</div>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      </div>

      {/* ══ contextual priority triage + finding types ══ */}
      <div style={row}>
        <section data-tile aria-label="Contextual priority" style={{ ...card, padding: '15px 17px', flex: '1 1 340px', minWidth: 0 }}>
          <CardHead title="Contextual priority" sub="CVSS re-weighted by exploit, exposure & asset value" Icon={Crosshair} menu={menu('Open findings by contextual priority')} />
          <Insight>{m.prioActionable > 0
            ? <>Raw severity flags <N f={{ severity: 'critical,high' }} n={m.critHigh} label="Open Critical and High findings" /> findings urgent; once exploitability, exposure and asset value are folded in, the real work queue is <N f={{ priority: `${m.prio[0].k},${m.prio[1].k}` }} n={m.prioActionable} label="Critical and High by contextual priority" tone="#C0682F" /> Critical/High — chase these, not the raw count.</>
            : <>Context pulls almost everything to the lower tiers once exposure and asset value are weighed — little is genuinely urgent.</>}</Insight>
          {m.prioMax <= 0 ? <Empty>No findings to prioritise.</Empty> : <div style={{ marginTop: 10, flex: 1, display: 'flex', flexDirection: 'column' }}><BarList entity="findings" rows={prioData} labelWidth={78} fill /></div>}
          <p style={{ fontSize: 10, color: FAINT, marginTop: 9 }}>Tiers (score /100): Critical ≥90 · High 70–89 · Medium 40–69 · Low &lt;40 · Unscored — enrichment pending.</p>
        </section>

        <section data-tile aria-label="Finding types" style={{ ...card, padding: '15px 17px', flex: '1 1 340px', minWidth: 0 }}>
          <CardHead title="Finding types" sub="what kind of weakness, by domain" Icon={Layers} menu={menu('Open findings by type')} />
          {m.domains.length === 0 ? <Empty>No open findings to categorise.</Empty> : (
            <>
              <Insight>{m.domains[0] && <><b>{m.domains[0].label}</b> is the dominant class (<N f={typeData[0].filters} n={m.domains[0].n} label={`Open findings of type ${m.domains[0].label}`}>{m.domains[0].n}{m.domainTotal ? `, ${pct(m.domains[0].n, m.domainTotal)}%` : ''}</N>){m.domains[1] ? <>, then {m.domains[1].label} (<N f={typeData[1].filters} n={m.domains[1].n} label={`Open findings of type ${m.domains[1].label}`} />)</> : ''} — a concentrated class means one patch wave or control clears many findings at once.</>}</Insight>
              <div style={{ marginTop: 10, flex: 1, display: 'flex', flexDirection: 'column' }}><BarList entity="findings" rows={typeData} labelWidth={128} fill /></div>
              <p style={{ fontSize: 10, color: FAINT, marginTop: 9 }}>Bar colour = the worst severity seen in that class.</p>
            </>
          )}
        </section>
      </div>

      {/* ══ ROW 3 — where the risk concentrates · severity × criticality ══ */}
      <div style={row}>
        <section data-tile aria-label="Where the risk concentrates" style={{ ...card, padding: '15px 17px', flex: '1 1 360px', minWidth: 0 }}>
          <CardHead title="Where the risk concentrates" sub="open findings by host — the blast radius" Icon={Server} menu={menu('Open findings linked to an asset', { asset: '!none' })} />
          {m.topAssets.length === 0 ? <Empty>No findings are linked to an asset yet — link assets to map blast radius.</Empty> : (
            <>
              <Insight>{m.topShare >= 50
                ? <>The top <Drill as="span" variant="text" scope="none" entity="assets" filters={{ scope: 'all', id: m.topAssets.map((a) => String(a.asset_id)).join(',') }} count={m.topAssets.length} label="The hosts carrying the most open findings" style={{ fontWeight: 700 }}>{m.topAssets.length}</Drill> host{m.topAssets.length === 1 ? '' : 's'} carry <b><Drill as="span" variant="text" entity="findings" filters={{ asset: m.topAssets.map((a) => String(a.asset_id)).join(',') }} label={`Open findings on the top ${m.topAssets.length} hosts (the ${m.topShare}% share)`} style={{ fontWeight: 700 }}>{`${m.topShare}%`}</Drill></b> of every open finding{m.top1 ? <>, and <b>{m.top1.asset_name}</b> alone holds <N f={{ asset: String(m.top1.asset_id) }} n={m.top1.open_vuln_count} label={`Open findings on ${m.top1.asset_name}`} /></> : ''} — remediating this short list clears most of the backlog in a handful of actions.</>
                : <>These hosts carry the most open findings{m.top1 ? <>; <b>{m.top1.asset_name}</b> leads with <N f={{ asset: String(m.top1.asset_id) }} n={m.top1.open_vuln_count} label={`Open findings on ${m.top1.asset_name}`} /></> : ''} — the fastest place to cut exposure.</>}</Insight>
              <AssetTreemap data={m.topAssets} max={m.assetMax} ready={ready} />
              <p style={{ fontSize: 10, color: FAINT, marginTop: 9 }}>Each tile is a host, sized by open findings; darker = heavier load. Click a host for its findings; Ctrl+click filters the page by it.</p>
            </>
          )}
        </section>

        <section data-tile aria-label="Severity by asset criticality" style={{ ...card, padding: '15px 17px', flex: '1 1 360px', minWidth: 0 }}>
          <CardHead title="Severity × asset criticality" sub="open findings, by the criticality of the asset they sit on" Icon={Crosshair} menu={menu('Open findings linked to an asset', { asset: '!none' })} />
          {!critReady ? <Empty>Counting open findings by asset criticality…</Empty> : m.totalOpen === 0 ? <Empty>No open findings.</Empty> : (
            <>
              <Insight>{dangerCorner > 0
                ? <><Drill as="span" variant="text" entity="findings" filters={{ severity: 'critical,high', asset: ['critical', 'high'].flatMap((c) => hostsBy.get(c) ?? []).join(',') }} label="Critical and High findings on business-critical assets" style={{ fontWeight: 700, color: '#C2453F' }}>{dangerCorner}</Drill> Critical/High findings sit on business-critical assets — the danger corner, and where the next remediation cycle should go first.</>
                : <>No Critical/High findings currently land on business-critical assets — the heaviest load sits on lower-value hosts.</>}</Insight>
              <div style={{ marginTop: 12, flex: 1, display: 'flex', flexDirection: 'column', justifyContent: 'center' }}>
                <HeatGrid entity="findings" rows={critRows} cols={critCols} corner="Asset criticality" caption="Open findings by severity and by the criticality of the asset they sit on"
                  value={(r, c) => critCell(r.key, c.key)} />
                <p style={{ fontSize: 10, color: FAINT, marginTop: 10 }}>Every cell, row total and severity header opens those findings. A finding on two assets counts in both rows.</p>
              </div>
            </>
          )}
        </section>
      </div>

      {/* ══ ROW 4 — remediation posture · fix these first ══ */}
      <div style={row}>
        <section data-tile aria-label="Remediation posture" style={{ ...card, padding: '15px 17px', flex: '1 1 360px', minWidth: 0 }}>
          <CardHead title="Remediation posture" sub="where findings sit in the lifecycle" Icon={GitBranch} menu={menu('Findings in every lifecycle state', LIFE)} />
          {/* Prominent headline — resolved vs open at a glance (leads the card). */}
          <div style={{ display: 'flex', alignItems: 'flex-end', gap: 14, flexWrap: 'wrap', marginTop: 12 }}>
            <span style={{ display: 'inline-flex', alignItems: 'baseline', gap: 8 }}>
              <span style={{ fontSize: 34, fontWeight: 800, lineHeight: 1, ...TNUM }}><N f={{ state: 'closed', status: '' }} n={m.closedCount} label="Resolved findings" tone={m.closedCount ? '#1F7A54' : INK} /></span>
              <span style={{ fontSize: 12.5, color: SEC }}>resolved</span>
            </span>
            <span style={{ fontSize: 22, color: FAINT, lineHeight: 1 }}>/</span>
            <span style={{ display: 'inline-flex', alignItems: 'baseline', gap: 8 }}>
              <span style={{ fontSize: 34, fontWeight: 800, lineHeight: 1, ...TNUM }}><N f={{}} n={m.totalOpen} label="Open findings" tone={m.totalOpen ? '#C0682F' : INK} /></span>
              <span style={{ fontSize: 12.5, color: SEC }}>open</span>
            </span>
            <span style={{ marginLeft: 'auto', textAlign: 'right' }}>
              <span style={{ display: 'block', fontSize: 20, fontWeight: 700, lineHeight: 1, ...TNUM }}><N f={{ state: 'closed', status: '' }} n={m.closedCount} label="Resolved findings (the closed share's numerator)" tone="#1F7A54">{closedPct}%</N></span>
              <span style={{ display: 'block', fontSize: 10.5, color: MUTED, marginTop: 3 }}>of <N f={{ state: 'all' }} n={m.registerTotal} label="Findings in every state" tone={MUTED}>{m.registerTotal}</N> closed</span>
            </span>
          </div>
          <p style={{ fontSize: 12, color: SEC, lineHeight: 1.5, margin: '9px 0 0' }}>
            {m.registerTotal === 0 ? <>No findings recorded yet.</>
              : m.fixAvailable > 0 ? <>A vendor fix is <b style={{ color: '#1F7A54' }}>already published</b> for <N f={{ has_patch: '1', state: 'all' }} n={m.fixAvailable} label="Findings with a vendor patch on file">{m.fixAvailable}</N> open finding{m.fixAvailable === 1 ? '' : 's'} — patch-ready wins sitting on the table.</>
              : <><b>{m.totalOpen}</b> finding{m.totalOpen === 1 ? '' : 's'} still open and awaiting remediation.</>}
          </p>
          {m.statusTotal > 0 && (
            <div style={{ marginTop: 14 }}>
              <div style={{ display: 'flex', height: 28, borderRadius: 999, overflow: 'hidden', background: '#EEF1F3', gap: 2, boxShadow: 'inset 0 1px 2px rgba(16,24,40,.07)' }}>
                {m.statusDist.map((s) => <Drill key={s.k} as="span" variant="mark" entity="findings" filters={{ status: s.k }} count={s.n} label={s.label} disabled={!ready} style={{ width: `${(s.n / m.statusTotal) * 100}%`, background: `linear-gradient(180deg, ${s.c}D8, ${s.c})`, boxShadow: 'inset 0 1px 0 rgba(255,255,255,.3)', minWidth: s.n > 0 ? 3 : 0 }} />)}
              </div>
              <div style={{ marginTop: 10, display: 'flex', flexWrap: 'wrap', gap: '6px 16px' }}>
                {m.statusDist.map((s) => (
                  <Drill key={s.k} as="span" variant="text" entity="findings" filters={{ status: s.k }} count={s.n} label={s.label} disabled={!ready} style={{ display: 'inline-flex', alignItems: 'center', gap: 7, fontSize: 11.5 }}>
                    <span style={{ width: 9, height: 9, borderRadius: 3, background: s.c, flex: 'none' }} />
                    <span style={{ color: SEC }}>{s.label}</span>
                    <b style={{ color: INK, ...TNUM }}>{s.n}</b>
                    <span style={{ color: FAINT, fontSize: 10.5, ...TNUM }}>{pct(s.n, m.statusTotal)}%</span>
                  </Drill>
                ))}
              </div>
            </div>
          )}
          {/* The 4 posture tiles fill the lower half as an even 2×2 that stretches
             to the card's (tall, equal-to-neighbour) height — no dead bottom gap. */}
          <div style={{ flex: 1, minHeight: 0, marginTop: 14, display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0,1fr))', gridAutoRows: 'minmax(64px, 1fr)', gap: 11 }}>
            <PostureStat Icon={ShieldCheck} label="Closed / verified / accepted" n={<N f={{ state: 'closed', status: '' }} n={m.closedCount} label="Resolved findings" tone="#1F7A54" />} tone="#1F7A54" />
            <PostureStat Icon={ShieldCheck} label="Vendor patch available" n={<N f={{ has_patch: '1', state: 'all' }} n={m.fixAvailable} label="Findings with a vendor patch on file" tone={m.fixAvailable ? '#1F7A54' : MUTED} />} tone={m.fixAvailable ? '#1F7A54' : MUTED} unfiltered />
            <PostureStat Icon={ShieldCheck} label="Has a mitigation on file" n={<N f={{ mitigated: '1', state: 'all' }} n={m.mitigated} label="Findings with a mitigation on file" tone={m.mitigated ? AC : MUTED} />} tone={m.mitigated ? AC : MUTED} unfiltered />
            <PostureStat Icon={FileWarning} label="Carries a CVE" n={<N f={{ has_cve: '1' }} n={m.withCve} label="Open findings that carry a CVE" />} tone={INK} />
          </div>
        </section>

        <section style={{ ...card, flex: '1 1 360px', minWidth: 0, display: 'flex', flexDirection: 'column' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '13px 17px', borderBottom: `1px solid ${BORDER2}` }}>
            <span style={{ width: 28, height: 28, borderRadius: 8, background: '#FBEAEA', color: '#C2453F', display: 'grid', placeItems: 'center', flex: 'none' }}><Flame size={15} /></span>
            <b style={{ fontSize: 14 }}>Fix these first</b>
            <span style={{ fontSize: 11, color: MUTED, marginLeft: 'auto' }}>top {m.fixFirst.length} · ranked · click to open</span>
            <NotFiltered />
          </div>
          {m.fixFirst.length === 0 ? <Empty pad>Nothing open right now — the queue is clear.</Empty> : (
            /* fixed layout: the title column gets the room left after score / CVE / asset (was crushed to one letter) */
            <table style={{ width: '100%', borderCollapse: 'collapse', tableLayout: 'fixed' }}>
              <colgroup><col style={{ width: 70 }} /><col /><col style={{ width: 128 }} /><col style={{ width: 132 }} /><col style={{ width: 34 }} /></colgroup>
              <tbody>
                {m.fixFirst.map((v) => {
                  const score = ctx(v); const sc = normSev(v.severity); const assets = v.linked_assets || [];
                  const tone = score == null ? FAINT : score >= 70 ? '#C2453F' : score >= 40 ? '#9A6410' : '#1F7A54';
                  const dr = drivers(v);
                  return (
                    <tr key={v.id} onClick={() => onView(v)} style={{ cursor: 'pointer' }} className="ccrow">
                      <td style={{ padding: '10px 14px', borderBottom: `1px solid ${BORDER2}`, width: 56 }}>
                        <span style={{ display: 'inline-block', minWidth: 40, textAlign: 'center', background: `${tone}16`, color: tone, borderRadius: 8, padding: '4px 6px', fontFamily: MONO, fontWeight: 700, fontSize: 12.5, ...TNUM }}>{score ?? '—'}</span>
                      </td>
                      <td style={{ padding: '8px 10px', borderBottom: `1px solid ${BORDER2}` }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0 }}>
                          <span style={{ width: 8, height: 8, borderRadius: 2, background: SEV[sc].c, flex: 'none' }} />
                          <span style={{ fontSize: 12.5, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={v.title}>{shortenVulnTitle(v.title)}</span>
                        </div>
                        {dr.length > 0 && (
                          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: 3, paddingLeft: 16 }}>
                            {dr.slice(0, 2).map((d) => <span key={d.t} style={{ fontSize: 9, fontWeight: 700, color: d.c, background: `${d.c}16`, borderRadius: 999, padding: '1px 7px', whiteSpace: 'nowrap' }}>{d.t}</span>)}
                            {dr.length > 2 && <span style={{ fontSize: 9.5, color: FAINT }} title={dr.slice(2).map((d) => d.t).join(', ')}>+{dr.length - 2}</span>}
                          </div>
                        )}
                      </td>
                      <td style={{ padding: '10px 14px', borderBottom: `1px solid ${BORDER2}`, fontFamily: MONO, fontSize: 10.5, color: FAINT, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }} title={v.cve_id || `VULN-${v.id}`}>{v.cve_id || `VULN-${v.id}`}</td>
                      <td style={{ padding: '10px 14px', borderBottom: `1px solid ${BORDER2}`, fontSize: 12, color: assets.length ? SEC : FAINT, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={assets.join(', ')}>{assets.length ? `${assets[0]}${assets.length > 1 ? ` +${assets.length - 1}` : ''}` : '—'}</td>
                      <td style={{ padding: '10px 14px', borderBottom: `1px solid ${BORDER2}`, textAlign: 'right', width: 20 }}><ArrowRight size={13} color={FAINT} /></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </section>
      </div>

      {/* ══ ROW 5 — open backlog age · threat-intel & signal coverage ══ */}
      <div style={row}>
        <section data-tile aria-label="Open backlog age" style={{ ...card, padding: '15px 17px', flex: '1 1 300px', minWidth: 0 }}>
          <CardHead title="Open backlog age" sub="time since discovery" Icon={Clock3} menu={menu('Open findings by age')} />
          <Insight>{m.stubborn > 0
            ? <><N f={{ age: AGE_OPTIONS[3].value }} n={m.stubborn} label="Open findings older than 90 days" tone="#C2453F" /> finding{m.stubborn === 1 ? '' : 's'} {m.stubborn === 1 ? 'has' : 'have'} aged past 90 days — stale risk that signals a remediation bottleneck, not fresh discovery.</>
            : m.aging.some((a) => a.n > 0) ? <>Nothing has aged past 90 days{m.fresh > 0 ? ' — the backlog is fresh and moving' : ''}.</> : <>No datable findings in the open backlog yet.</>}</Insight>
          <div style={{ marginTop: 14, flex: 1, display: 'flex', flexDirection: 'column' }}><BarList entity="findings" rows={ageData} labelWidth={62} fill /></div>
        </section>

        <section style={{ ...card, padding: '15px 17px', flex: '1 1 300px', minWidth: 0, background: ACSOFT, borderColor: '#D7E6F2' }}>
          <CardHead title="Threat intel & signal coverage" sub="live exploit / probability enrichment" Icon={ShieldAlert} menu={<span title="KEV, public exploit and overdue follow the page filter; the enrichment, SLA and MTTR figures do not."><NotFiltered /></span>} />
          <Insight>
            {m.enrichBase === 0
              ? <>No open findings to enrich.</>
              : m.enriched === 0
                ? <>Live exploit &amp; probability feeds haven&apos;t run for these <b>{m.enrichBase}</b> findings. Blank means <b>unscored</b>, not <b>zero risk</b> — the panels above rank on CVSS, exposure and asset context.</>
                : <>Enriched <b>{m.enriched} of {m.enrichBase}</b> open findings. The rest are unscored, not risk-free.</>}
          </Insight>
          <div style={{ marginTop: 14, display: 'grid', gridTemplateColumns: 'repeat(3, minmax(0,1fr))', gap: '13px 10px', flex: 1, alignContent: 'space-between' }}>
            {covStats.map((s) => (
              <div key={s.label} style={{ minWidth: 0 }}>
                <div style={{ fontSize: 10, color: MUTED, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{s.label}</div>
                <b style={{ fontSize: 18, fontWeight: 700, color: s.tone, ...TNUM }}>{s.f && typeof s.value === 'number' ? <N f={s.f} n={s.value} label={s.label} tone={s.tone} /> : s.value}</b>
              </div>
            ))}
          </div>
        </section>
      </div>

      {whyOpen && <WhatChanged pageFilters={P} onClose={() => setWhyOpen(false)} />}
      <style>{`.ccrow:hover{background:#F6FAFD}.ccrow:hover td:first-child{box-shadow:inset 3px 0 0 ${AC}}`}</style>
    </div>
    </Ready.Provider>
  );
}

// Relative luminance (WCAG) → pick dark-vs-white text that actually contrasts with the fill.
const lum = (hex: string) => {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
    .map((v) => { const s = v / 255; return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4); })
    .reduce((a, c, i) => a + c * [0.2126, 0.7152, 0.0722][i], 0);
};
// Deeper ramp: the light end isn't washed out and the mid stops skip the murky zone where
// neither dark nor white text reads — so every tile is legible (dark text ≤ idx2, white ≥ idx3).
// No murky-middle stop: every tile is clearly LIGHT (dark text, lum ≥ .27) or clearly DEEP
// (white text, lum ≤ .11). The old #2E77AB sat at lum .167 — under the .22 white threshold yet
// visually a grey-blue, so white text read as "white on light grey". Replaced with #4F93CB (lum
// .27 → dark text) so no stop lands in the zone where white-on-light can happen.
const TREE_RAMP = ['#DCEAF4', '#B9D6EA', '#7FB0D6', '#4F93CB', '#0A5E97', '#064A78'];
function AssetTreemap({ data, max, ready }: { data: HeatmapRow[]; max: number; ready: boolean }) {
  // Plain HTML/CSS tiles — NOT a recharts SVG. The workspace's zoom:0.8 density wrapper makes an SVG
  // rasterize-then-downscale → blurry text + a bare-"12" fallback on tiny tiles (nested CSS zoom can't
  // be reliably cancelled in Chrome). HTML lays out + rasterizes at the effective zoom, so text is
  // crisp, and a flex min-width guarantees the host NAME always shows (CSS ellipsis, never dropped).
  // Width ∝ open findings (heaviest host widest); colour = load (TREE_RAMP); wraps when many hosts.
  const rampIdx = (n: number) => Math.max(0, Math.min(TREE_RAMP.length - 1, Math.round(Math.min(1, n / Math.max(1, max)) * (TREE_RAMP.length - 1))));
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, flex: 1, minHeight: 264, marginTop: 12, alignContent: 'stretch' }}>
      {data.map((a) => {
        const bg = TREE_RAMP[rampIdx(a.open_vuln_count)];
        const fg = lum(bg) < 0.22 ? '#fff' : '#012A4A';
        return (
          /* click = this host's open findings in the drawer · Ctrl+click = filter the page by the host */
          <Drill key={a.asset_id} entity="findings" filters={{ asset: String(a.asset_id) }} count={a.open_vuln_count} label={a.asset_name} title={`Open findings on ${a.asset_name}`} variant="none" disabled={!ready}
            style={{ flex: `${Math.max(a.open_vuln_count, 1)} 1 120px`, minWidth: 120, minHeight: 84, background: bg, color: fg,
                     border: '2px solid #fff', borderRadius: 8, padding: '10px 12px', textAlign: 'left',
                     display: 'flex', flexDirection: 'column', justifyContent: 'flex-end', gap: 2, overflow: 'hidden' }}>
            <span style={{ fontSize: 26, fontWeight: 800, lineHeight: 1, ...TNUM }}>{a.open_vuln_count}</span>
            <span style={{ fontSize: 12, fontWeight: 600, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', maxWidth: '100%' }}>{a.asset_name}</span>
          </Drill>
        );
      })}
      {!data.length && <div style={{ flex: 1, display: 'grid', placeItems: 'center', minHeight: 264, color: FAINT, fontSize: 12 }}>No assets with open findings.</div>}
    </div>
  );
}

// ── small primitives ──
function CardHead({ title, sub, Icon, tone = ACS, menu }: { title: string; sub?: string; Icon?: typeof Flame; tone?: string; menu?: ReactNode }) {
  return (
    <div className="ix-head" style={{ margin: '-15px -17px 0', padding: '10px 17px', borderRadius: '15px 15px 0 0', display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
      <span style={{ width: 28, height: 28, borderRadius: 8, background: `${tone}14`, color: tone, display: 'grid', placeItems: 'center', flex: 'none' }}>
        {Icon ? <Icon size={15} /> : <span style={{ width: 4, height: 13, borderRadius: 2, background: tone }} />}
      </span>
      <b style={{ fontSize: 14, fontWeight: 700 }}>{title}</b>
      {sub && <span style={{ fontSize: 11, color: MUTED }}>{sub}</span>}
      {menu && <span style={{ marginLeft: 'auto', flex: 'none' }}>{menu}</span>}
    </div>
  );
}
function Insight({ children }: { children: React.ReactNode }) {
  return <p style={{ fontSize: 12.5, color: SEC, lineHeight: 1.55, margin: '9px 0 0' }}>{children}</p>;
}
function Empty({ children, pad }: { children: React.ReactNode; pad?: boolean }) {
  return <div style={{ fontSize: 11.5, color: FAINT, marginTop: pad ? 0 : 12, padding: pad ? '22px 16px' : 0, lineHeight: 1.5 }}>{children}</div>;
}
function PostureStat({ Icon, label, n, tone, unfiltered }: { Icon: typeof Flame; label: string; n: ReactNode; tone: string; unfiltered?: boolean }) {
  return (
    <div style={{ flex: '1 1 160px', minWidth: 0, border: `1px solid ${BORDER2}`, borderRadius: 12, padding: '11px 13px', display: 'flex', alignItems: 'center', gap: 11, background: 'linear-gradient(180deg,#fff,#FCFDFE)' }}>
      <span style={{ width: 34, height: 34, borderRadius: 9, background: `${tone}14`, color: tone, display: 'grid', placeItems: 'center', flex: 'none' }}><Icon size={16} /></span>
      <div style={{ minWidth: 0 }}>
        <div style={{ fontSize: 20, fontWeight: 700, lineHeight: 1, color: tone, ...TNUM }}>{n}</div>
        <div style={{ fontSize: 10.5, color: MUTED, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{label}</div>
      </div>
      {unfiltered && <span style={{ marginLeft: 'auto' }}><NotFiltered /></span>}
    </div>
  );
}
function MiniStat({ label, value, tone }: { label: string; value: ReactNode; tone: string }) {
  return (
    <div style={{ textAlign: 'right' }}>
      <div style={{ fontSize: 10.5, color: MUTED, whiteSpace: 'nowrap' }}>{label}</div>
      <b style={{ fontSize: 17, fontWeight: 700, color: tone, ...TNUM }}>{value}</b>
    </div>
  );
}
