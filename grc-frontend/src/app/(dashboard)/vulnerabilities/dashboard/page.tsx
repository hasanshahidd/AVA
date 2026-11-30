'use client';


import { PageLoader } from '@/components/ui';
export const dynamic = 'force-dynamic';

import { useQuery } from '@tanstack/react-query';
import { findingsFlow, findingsSummary } from '@/lib/interactive/api';
import { vulnManagementApi } from '@/lib/api';
import { Abbr } from '@/components/common/Abbr';
import {
  Loader2,
  RefreshCw,
  Shield,
  Users,
  Building2,
  AlertTriangle,
  TrendingUp,
  Download,
  FileText,
  Server,
} from 'lucide-react';
import {
  PieChart,
  Pie,
  Cell,
  BarChart,
  Bar,
  XAxis,
  YAxis,
  Tooltip,
  ResponsiveContainer,
  RadarChart,
  Radar,
  PolarGrid,
  PolarAngleAxis,
  PolarRadiusAxis,
  Legend,
  LineChart,
  Line,
  CartesianGrid,
  Treemap,
} from 'recharts';
import { useState, useMemo, type ReactNode } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { Drill, merge, usePageFilters, useRechartsDrill } from '@/components/interactive';
import { FindingsNum, FindingsTotal } from '@/components/interactive/FindingsNum';
import { AssetsNum } from '@/components/interactive/AssetsNum';
import type { Filters } from '@/lib/interactive/filters';

/* Interactive wiring (docs/interactive/KIT.md). Every count on this page is a count of findings: N() opens the
   findings behind it and only becomes a control when that list holds exactly the number shown (FindingsNum).
   The dashboard endpoints count distinct findings in every state (ALL); the threat-intel and heat-map cards
   count open findings (no state filter). Chart marks carry their filters in `f` and open the same drawer. */
const ALL: Filters = { state: 'all' };
/** Under the page search / Filters (?pf.*) a number is re-read from the finding summary with them: it IS its drawer's total. */
const N = ({ n, f, label, children }: { n: number; f: Filters; label: string; children?: ReactNode }) => {
  const pf = usePageFilters();
  // a severity the number names and a severity the page picks: both apply (critical+high under "Critical" = critical)
  const sev = pf.filters.severity && f.severity ? f.severity.split(',').filter((s) => pf.filters.severity.split(',').includes(s)).join(',') || 'none' : f.severity;
  return pf.active ? <FindingsTotal filters={merge(pf.filters, { ...f, ...(sev ? { severity: sev } : {}) })} label={label} /> : <FindingsNum n={n} filters={f} label={label}>{children}</FindingsNum>;
};
/** A panel drawn from a server aggregate that takes no record filters: says so while the page is filtered. */
const NotFiltered = ({ why }: { why: string }) => {
  const pf = usePageFilters();
  return pf.active ? <span data-not-filtered title={`Not filtered by the page search and filters: ${why}`} className="ml-2 whitespace-nowrap rounded-full border border-dashed border-[#CBD5E1] px-2 py-[1px] text-[10.5px] font-medium text-[#64748B]">not filtered</span> : null;
};
const markF = (d: any): Filters | null => d?.f ?? null;
/** Cards the Vulnerabilities overview also shows: a link to that card (it cross-filters; this page does not). */
const SameOnOverview = ({ what }: { what: string }) => (
  <Link href="/vulnerabilities" data-overview-link title={`"${what}" on the Vulnerabilities overview: the same numbers, with page cross-filters`}
    className="text-[10.5px] font-medium text-[#005B96] hover:underline whitespace-nowrap">Overview card →</Link>
);
/** A trend bucket (its first day) -> the inclusive date window 'from..to' of the first / resolved filters. */
const bucketWindow = (day: string, bucket?: string) => {
  const e = new Date(`${day.slice(0, 10)}T00:00:00Z`);
  if (bucket === 'week') e.setUTCDate(e.getUTCDate() + 6);
  else if (bucket === 'month') { e.setUTCMonth(e.getUTCMonth() + 1); e.setUTCDate(0); }
  return `${day.slice(0, 10)}..${e.toISOString().slice(0, 10)}`;
};

// â”€â”€â”€ Types â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

interface DashboardData {
  total_vulnerabilities: number;
  by_severity: Record<string, number>;
  by_status: Record<string, number>;
  sla_compliance: Record<string, { total: number; resolved: number; on_time: number; compliance_rate: number }>;
  overdue_count: number;
  mttr_days: number | null;
  aging_buckets: Record<string, number>;
  top_affected_assets?: Array<{ asset_id: number; asset_name: string; vulnerability_count: number }>;
  recent_activities?: Array<{ id: number; vuln_id: string; title: string; status: string; updated_at: string }>;
  by_assignee?: Record<string, number>;
  mitigation_coverage?: { with_mitigations: number; without_mitigations: number };
  by_department?: Record<string, number>;
}

interface DiscoveryTrend {
  date: string;
  discovered: number;
  resolved: number;
}

// Shape returned by /vuln-management/dashboard/threat-intel. Powers the
// new "Threat Intelligence & Real-World Risk" section below — KEV donut,
// composite-priority bars, EPSS bands, asset-criticality × severity matrix,
// and the top-10 priority table.
interface ThreatIntelDashboard {
  kev_exposure: { kev: number; non_kev: number };
  priority_buckets: {
    critical: number; high: number; medium: number; low: number; unscored: number;
  };
  epss_bands: {
    very_high: number; high: number; moderate: number; low: number; negligible: number; unscored: number;
  };
  asset_criticality_matrix: Array<{
    asset_criticality: string;
    critical: number; high: number; medium: number; low: number; info: number;
  }>;
  top_priority_vulns: Array<{
    id: number;
    vuln_id: string;
    title: string;
    severity: string;
    cve_id?: string | null;
    cvss_score?: number | null;
    epss_score?: number | null;
    epss_percentile?: number | null;
    kev_flag: boolean;
    composite_priority?: number | null;
    linked_asset_count: number;
    linked_asset_ids?: number[];
    status: string;
  }>;
  enrichment_coverage: {
    total_open: number; enriched: number; kev_count: number; epss_count: number;
  };
}

// Asset risk heatmap response — one row per asset with at least one open
// vuln. The recharts Treemap reads `size` (rectangle area) and `value`
// (colour intensity) directly; we use criticality_score for size and the
// total open priority sum for colour.
interface AssetHeatmapRow {
  asset_id: number;
  asset_name: string;
  asset_type?: string | null;
  criticality?: string | null;
  criticality_score?: number | null;
  internet_facing?: boolean | null;
  data_classification?: string | null;
  business_function?: string | null;
  open_vuln_count: number;
  kev_count: number;
  total_priority_sum: number;
  max_priority: number;
  severity_breakdown: { critical: number; high: number; medium: number; low: number; info: number };
  size: number;
  value: number;
  top_vulns: Array<{
    id: number;
    title: string;
    cve_id?: string | null;
    severity?: string | null;
    kev_flag?: boolean | null;
    composite_priority?: number | null;
  }>;
}

interface AssetHeatmapResponse {
  assets: AssetHeatmapRow[];
  summary: { total_assets: number; total_open_vulns: number; assets_with_kev?: number };
}

// â”€â”€â”€ Color Palettes â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

const SEV_COLORS: Record<string, string> = {
  critical: '#ef4444',
  high:     '#f97316',
  medium:   '#eab308',
  low:      '#22c55e',
  info:     '#06b6d4',
};

const STATUS_COLORS: Record<string, string> = {
  open:        '#ef4444',
  in_progress: '#f97316',
  remediated:  '#22c55e',
  verified:    '#06b6d4',
  closed:      '#8b5cf6',
  accepted:    '#64748b',
};

const PALETTE = [
  '#3279A3', '#ec4899', '#f97316', '#eab308',
  '#22c55e', '#06b6d4', '#8b5cf6', '#f43f5e',
  '#14b8a6', '#a855f7', '#0ea5e9', '#84cc16',
];

const RESOLVED_STATUSES = ['remediated', 'verified', 'closed'];

// â”€â”€â”€ Mini Donut â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

function MiniDonut({
  label, value, total, color,
}: {
  label: string; value: number; total: number; color: string;
}) {
  const pct = total > 0 ? Math.round((value / total) * 100) : 0;
  const data = [{ value: pct }, { value: Math.max(0, 100 - pct) }];
  return (
    <div className="bg-white border border-gray-200 rounded-xl p-4 flex flex-col items-center gap-2 hover:shadow-md transition-all">
      <div className="relative w-[76px] h-[76px]">
        <ResponsiveContainer width="100%" height="100%">
          <PieChart>
            <Pie
              data={data} cx="50%" cy="50%"
              innerRadius={24} outerRadius={36}
              paddingAngle={2} dataKey="value"
              startAngle={90} endAngle={-270}
            >
              <Cell fill={color} />
              <Cell fill="#f1f5f9" />
            </Pie>
          </PieChart>
        </ResponsiveContainer>
        <div className="absolute inset-0 flex items-center justify-center">
          <span className="text-sm font-bold" style={{ color }}>{pct}%</span>
        </div>
      </div>
      <p className="text-[11px] font-semibold text-gray-600 text-center leading-tight">{label}</p>
      <p className="text-lg font-bold text-gray-900">{value}</p>
    </div>
  );
}

// â”€â”€â”€ Tooltips â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

const TrendTooltip = ({
  active, payload, label,
}: {
  active?: boolean;
  payload?: Array<{ name: string; value: number; color: string }>;
  label?: string;
}) => {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-lg border border-gray-200 bg-white px-3 py-2 shadow-lg text-xs">
      <p className="font-semibold text-gray-700 mb-1">{label}</p>
      {payload.map((p) => (
        <p key={p.name} style={{ color: p.color }}>{p.name}: <strong>{p.value}</strong></p>
      ))}
    </div>
  );
};

const PieTip = ({
  active, payload,
}: {
  active?: boolean;
  payload?: Array<{ name: string; value: number; payload: { pct: number } }>;
}) => {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-lg border border-gray-200 bg-white px-3 py-2 shadow-lg text-xs">
      <p className="font-semibold text-gray-700 capitalize">{payload[0].name}</p>
      <p className="text-gray-500">{payload[0].value} ({payload[0].payload.pct ?? 0}%)</p>
    </div>
  );
};

// â”€â”€â”€ Treemap cell renderer â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

const TreeBlock = (props: Record<string, unknown>) => {
  const x = (props.x as number) ?? 0;
  const y = (props.y as number) ?? 0;
  const w = (props.width as number) ?? 0;
  const h = (props.height as number) ?? 0;
  const name = (props.name as string) ?? '';
  const fill = (props.fill as string) ?? '#94a3b8';
  if (w < 8 || h < 8) return null;
  return (
    <g>
      <rect x={x} y={y} width={w} height={h} fill={fill} stroke="#fff" strokeWidth={2} rx={4} />
      {w > 45 && h > 20 && (
        <text
          x={x + w / 2} y={y + h / 2}
          textAnchor="middle" dominantBaseline="middle"
          fill="#fff" fontSize={10} fontWeight={600}
          style={{ pointerEvents: 'none', userSelect: 'none' }}
        >
          {name.length > 14 ? name.slice(0, 13) + '...' : name}
        </text>
      )}
    </g>
  );
};

// â”€â”€â”€ Page â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

// Period selector for the trend section. Sent as `period` query param to
// the backend; the server resolves the implied bucket size (day/week/month).
type TrendPeriod = '60d' | '90d' | 'quarter' | '180d' | '365d';
const PERIOD_LABEL: Record<TrendPeriod, string> = {
  '60d': '60 days',
  '90d': '90 days',
  'quarter': 'Quarter',
  '180d': '2 quarters',
  '365d': '1 year',
};

interface TrendBucket { date: string; count: number }
interface TrendsResponse {
  period: string;
  bucket: 'day' | 'week' | 'month';
  buckets: string[];
  discovered: TrendBucket[];
  resolved: TrendBucket[];
  net_open_delta: TrendBucket[];
  status_changes: TrendBucket[];
  summary: {
    period_days: number;
    bucket: string;
    start: string;
    end: string;
    total_discovered: number;
    total_resolved: number;
    net_change: number;
    total_status_changes: number;
    mttr_days_within_window: number | null;
    fixed_vs_new_ratio: number | null;
    task_progress: { total: number; by_status: Record<string, number> };
  };
}

// ─── Threat Intelligence Section ─────────────────────────────────────────
// Five charts driven by /dashboard/threat-intel:
//   1. KEV exposure donut       — "how many of our open vulns are actively exploited?"
//   2. Priority buckets pie     — composite CVSS+EPSS+KEV+asset urgency tiers
//   3. EPSS exploit-probability — bar of "how likely to be exploited" bands
//   4. Asset criticality matrix — stacked bar: which asset tiers hold the worst severities
//   5. Top-10 priority table    — the actual list of "fix these first"
// Empty-state: when the tenant has never enriched, charts render with a
// single explainer card so the section still teaches the user what would
// appear once enrichment runs.

const KEV_COLORS = { kev: '#dc2626', non_kev: '#94a3b8' };
const PRIORITY_COLORS = {
  critical: '#dc2626', high: '#f97316', medium: '#eab308', low: '#3b82f6', unscored: '#cbd5e1',
};
// No explicit type annotation — let TS infer literal-key shapes so
// `keyof typeof EPSS_BAND_LABEL` narrows to the exact band names and
// indexes into `data.epss_bands` (which has the same six keys) typecheck.
const EPSS_BAND_LABEL = {
  very_high: 'Very High (≥0.50)',
  high:      'High (0.10–0.50)',
  moderate:  'Moderate (0.01–0.10)',
  low:       'Low (<0.01)',
  negligible:'Negligible (0)',
  unscored:  'Not yet scored',
};
const EPSS_BAND_COLOR = {
  very_high: '#dc2626', high: '#f97316', moderate: '#eab308',
  low: '#3b82f6', negligible: '#94a3b8', unscored: '#cbd5e1',
};

function ThreatIntelligenceSection({ data, heat }: { data?: ThreatIntelDashboard; heat?: AssetHeatmapResponse }) {
  const rd = useRechartsDrill<any>('findings', markF);
  const router = useRouter();
  if (!data) {
    return (
      <div className="bg-white border border-gray-200 rounded-xl p-4">
        <p className="text-sm text-gray-500">Loading threat intelligence…</p>
      </div>
    );
  }

  const totalOpen = data.enrichment_coverage.total_open;
  const enriched  = data.enrichment_coverage.enriched;
  const enrichedPct = totalOpen > 0 ? Math.round((enriched / totalOpen) * 100) : 0;
  const kevExposure = data.kev_exposure.kev + data.kev_exposure.non_kev;

  // KEV donut data — only render the donut when we have at least one vuln,
  // otherwise the recharts donut renders as an empty grey blob.
  const kevData = kevExposure > 0
    ? [
        { name: 'Actively exploited (CISA KEV)', value: data.kev_exposure.kev,     fill: KEV_COLORS.kev,     f: { kev: '1' } },
        { name: 'Not currently exploited',        value: data.kev_exposure.non_kev, fill: KEV_COLORS.non_kev, f: { kev: '0' } },
      ]
    : [];

  // Priority bucket data — preserves "fix these first" → "fix later" order.
  const priorityOrder: Array<keyof typeof PRIORITY_COLORS> = ['critical', 'high', 'medium', 'low', 'unscored'];
  const priorityData = priorityOrder.map((k) => ({
    name: k.charAt(0).toUpperCase() + k.slice(1),
    value: data.priority_buckets[k],
    fill: PRIORITY_COLORS[k],
    f: { priority: k },
  }));
  const priorityTotal = priorityData.reduce((s, d) => s + d.value, 0);

  // EPSS bands.
  const epssOrder: Array<keyof typeof EPSS_BAND_LABEL> = ['very_high', 'high', 'moderate', 'low', 'negligible', 'unscored'];
  const epssData = epssOrder.map((k) => ({
    name: EPSS_BAND_LABEL[k],
    value: data.epss_bands[k],
    fill: EPSS_BAND_COLOR[k],
    f: { epss_band: k },
  }));

  // Asset matrix — pivot the rows into a recharts-friendly shape.
  // a matrix row = the assets of one criticality (from the heat-map payload); a click opens the open findings
  // of the clicked severity on those assets
  // The overview's "Severity x asset criticality" grid is counted on the finding basis and drills per cell.
  // This chart also counts findings on uncredentialed sweep hosts, which that basis leaves out, so a segment
  // cannot promise a list of its own size: a click goes to the overview's grid instead of a list that may differ.
  void heat;
  const matrixClick = (_sev: string) => () => router.push('/vulnerabilities');
  const matrixData = (data.asset_criticality_matrix || []).map((row) => ({
    key: row.asset_criticality,
    name: row.asset_criticality.charAt(0).toUpperCase() + row.asset_criticality.slice(1),
    critical: row.critical,
    high:     row.high,
    medium:   row.medium,
    low:      row.low,
    info:     row.info,
  }));

  const hasAnyEnrichment = (data.enrichment_coverage.kev_count + data.enrichment_coverage.epss_count) > 0;

  return (
    <div className="space-y-3">
      {/* Section heading + coverage strip */}
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-sm font-semibold text-gray-800 flex items-center gap-2">
          <Shield size={14} className="text-rose-600" />
          Threat Intelligence &amp; Real-World Risk<NotFiltered why="threat-intel enrichment is aggregated by the threat-intel service over every finding, without record filters." />
        </h3>
        <div className="text-xs text-gray-500">
          Enrichment coverage: <span className="font-semibold text-gray-700"><N n={enriched} f={{ enriched: '1' }} label="Open findings with threat-intel enrichment (NVD, EPSS, KEV or exploit feed)" /></span>/<N n={totalOpen} f={{}} label="Open findings" /> open findings (<N n={enriched} f={{ enriched: '1' }} label="Open findings with threat-intel enrichment (the coverage numerator)">{`${enrichedPct}%`}</N>) · <N n={totalOpen - enriched} f={{ enriched: '0' }} label="Open findings not enriched yet" /> not enriched
          {data.enrichment_coverage.kev_count > 0 && (
            <> · <span className="font-semibold text-red-700"><N n={data.enrichment_coverage.kev_count} f={{ kev: '1' }} label="Open findings in CISA KEV" /></span> actively exploited</>
          )}
        </div>
      </div>

      {!hasAnyEnrichment && totalOpen > 0 && (
        <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
          No vulnerabilities have been enriched yet. Click <strong>Enrich All</strong> on the
          Vulnerabilities page (or open any vuln with a CVE-ID — enrichment runs automatically
          on first view) to unlock these charts.
        </div>
      )}

      {/* Top row — KEV donut + Priority pie + EPSS bands. 3 columns on lg+. */}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
        {/* KEV exposure donut */}
        <div className="bg-white border border-gray-200 rounded-xl p-4">
          <div className="mb-2">
            <p className="text-xs font-semibold text-gray-700 inline-flex items-baseline gap-1">
              Actively Exploited (<Abbr code="CISA" /> <Abbr code="KEV" />)
            </p>
            <p className="text-[11px] text-gray-500">
              <Abbr code="CVE" showIcon={false}>CVEs</Abbr> <Abbr code="CISA" showIcon={false}>CISA</Abbr> has confirmed are being used in real attacks.
            </p>
          </div>
          {kevExposure === 0 ? (
            <div className="h-44 flex items-center justify-center text-xs text-gray-400">No data</div>
          ) : (
            <>
              <ResponsiveContainer width="100%" height={170}>
                <PieChart>
                  <Pie data={kevData} dataKey="value" innerRadius={45} outerRadius={70} paddingAngle={2} {...rd.pie}>
                    {kevData.map((d, i) => <Cell key={i} fill={d.fill} />)}
                  </Pie>
                  <Tooltip />
                </PieChart>
              </ResponsiveContainer>
              <div className="flex items-center justify-between text-xs mt-1">
                <span className="flex items-center gap-1.5 text-gray-700">
                  <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: KEV_COLORS.kev }} />
                  <Abbr code="KEV" showIcon={false} /> <span className="font-semibold text-red-700"><N n={data.kev_exposure.kev} f={{ kev: '1' }} label="Open findings in CISA KEV" /></span>
                </span>
                <span className="flex items-center gap-1.5 text-gray-500">
                  <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: KEV_COLORS.non_kev }} />
                  Other <span className="font-semibold"><N n={data.kev_exposure.non_kev} f={{ kev: '0' }} label="Open findings not in CISA KEV" /></span>
                </span>
              </div>
            </>
          )}
        </div>

        {/* Composite priority buckets */}
        <div className="bg-white border border-gray-200 rounded-xl p-4">
          <div className="mb-2">
            <p className="text-xs font-semibold text-gray-700 flex items-center justify-between gap-2">Composite Priority <SameOnOverview what="Contextual priority" /></p>
            <p className="text-[11px] text-gray-500">
              Blends <Abbr code="CVSS" showIcon={false} />, <Abbr code="EPSS" showIcon={false} />, <Abbr code="KEV" showIcon={false} />, and the criticality of the assets each vuln affects.
            </p>
          </div>
          {priorityTotal === 0 ? (
            <div className="h-44 flex items-center justify-center text-xs text-gray-400">No data</div>
          ) : (
            <ResponsiveContainer width="100%" height={170}>
              <BarChart data={priorityData} margin={{ top: 5, right: 5, left: -25, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" />
                <XAxis dataKey="name" tick={{ fontSize: 10 }} />
                <YAxis tick={{ fontSize: 10 }} allowDecimals={false} />
                <Tooltip />
                <Bar dataKey="value" radius={[4, 4, 0, 0]} {...rd.bar} label={{ position: 'top', fontSize: 10, fill: '#475569' }}>
                  {priorityData.map((d, i) => <Cell key={i} fill={d.fill} />)}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          )}
        </div>

        {/* EPSS bands */}
        <div className="bg-white border border-gray-200 rounded-xl p-4">
          <div className="mb-2">
            <p className="text-xs font-semibold text-gray-700 inline-flex items-baseline gap-1">
              Exploit Likelihood (<Abbr code="EPSS" />)
            </p>
            <p className="text-[11px] text-gray-500">
              <Abbr code="FIRST" showIcon={false}>FIRST.org</Abbr>&apos;s 30-day probability that a <Abbr code="CVE" showIcon={false} /> will be exploited in the wild.
            </p>
          </div>
          <ResponsiveContainer width="100%" height={170}>
            <BarChart data={epssData} layout="vertical" margin={{ top: 5, right: 8, left: 0, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" />
              <XAxis type="number" tick={{ fontSize: 10 }} allowDecimals={false} />
              <YAxis type="category" dataKey="name" tick={{ fontSize: 10 }} width={120} />
              <Tooltip />
              <Bar dataKey="value" radius={[0, 4, 4, 0]} {...rd.bar} label={{ position: 'right', fontSize: 10, fill: '#475569' }}>
                {epssData.map((d, i) => <Cell key={i} fill={d.fill} />)}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
      </div>

      {/* Bottom row — Asset matrix + Top-10 priority table. */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
        {/* Asset criticality × severity matrix — stacked bar */}
        <div className="bg-white border border-gray-200 rounded-xl p-4">
          <div className="mb-2">
            <p className="text-xs font-semibold text-gray-700 flex items-center justify-between gap-2">Asset Criticality vs Vulnerability Severity <SameOnOverview what="Severity × asset criticality" /></p>
            <p className="text-[11px] text-gray-500">A critical-severity flaw on a low-criticality asset is meaningfully different from the same flaw on a production database. Click a segment for the drillable grid on the overview.</p>
          </div>
          {matrixData.length === 0 ? (
            <div className="h-44 flex items-center justify-center text-xs text-gray-400">
              No linked assets yet — link assets on the vuln detail page to populate this view.
            </div>
          ) : (
            <ResponsiveContainer width="100%" height={220}>
              <BarChart data={matrixData} margin={{ top: 5, right: 5, left: -20, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" />
                <XAxis dataKey="name" tick={{ fontSize: 10 }} />
                <YAxis tick={{ fontSize: 10 }} allowDecimals={false} />
                <Tooltip />
                <Legend wrapperStyle={{ fontSize: '10px' }} />
                {(['critical', 'high', 'medium', 'low', 'info'] as const).map((sv) => (
                  <Bar key={sv} dataKey={sv} stackId="a" fill={SEV_COLORS[sv]} cursor="pointer" onClick={matrixClick(sv)} />
                ))}
              </BarChart>
            </ResponsiveContainer>
          )}
        </div>

        {/* Top-10 priority table */}
        <div className="bg-white border border-gray-200 rounded-xl p-4 overflow-hidden">
          <div className="mb-2">
            <p className="text-xs font-semibold text-gray-700">Top 10 — Fix These First</p>
            <p className="text-[11px] text-gray-500">
              Ranked by composite priority. <Abbr code="KEV" showIcon={false} /> = actively exploited in the wild.
            </p>
          </div>
          {data.top_priority_vulns.length === 0 ? (
            <div className="h-44 flex items-center justify-center text-xs text-gray-400">No open vulnerabilities</div>
          ) : (
            <div className="max-h-[280px] overflow-y-auto">
              <table className="w-full text-xs">
                <thead className="sticky top-0 bg-white border-b border-gray-200">
                  <tr className="text-left text-gray-500 uppercase tracking-wider">
                    <th className="py-1.5 pr-2">#</th>
                    <th className="py-1.5 pr-2">Vuln</th>
                    <th className="py-1.5 pr-2"><Abbr code="CVE" /></th>
                    <th className="py-1.5 pr-2 text-right">Priority</th>
                    <th className="py-1.5 pr-2 text-right"><Abbr code="CVSS" /></th>
                    <th className="py-1.5 pr-2 text-right"><Abbr code="EPSS" /></th>
                    <th className="py-1.5 pr-2 text-right">Assets</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-gray-100">
                  {data.top_priority_vulns.map((v, i) => (
                    <tr key={v.id} className="ix-hit hover:bg-gray-50">{/* the whole row opens the finding */}
                      <td className="py-1.5 pr-2 text-gray-400 font-mono">{i + 1}</td>
                      <td className="py-1.5 pr-2">
                        <a data-hit="" href={`/vulnerabilities/${v.id}`} className="text-blue-600 hover:underline truncate inline-block max-w-[160px]" title={v.title}>
                          {v.title}
                        </a>
                        {v.kev_flag && (
                          <span className="ml-1.5 inline-flex items-center rounded-full bg-red-50 px-1.5 py-0 text-[9px] font-bold text-red-700 border border-red-200">
                            KEV
                          </span>
                        )}
                      </td>
                      <td className="py-1.5 pr-2 font-mono text-[10px] text-gray-600">{v.cve_id || '—'}</td>
                      <td className="py-1.5 pr-2 text-right font-semibold text-gray-900">
                        {typeof v.composite_priority === 'number' ? v.composite_priority.toFixed(2) : '—'}
                      </td>
                      <td className="py-1.5 pr-2 text-right text-gray-700">
                        {typeof v.cvss_score === 'number' ? v.cvss_score.toFixed(1) : '—'}
                      </td>
                      <td className="py-1.5 pr-2 text-right text-gray-700">
                        {typeof v.epss_score === 'number' ? v.epss_score.toFixed(2) : '—'}
                      </td>
                      <td className="py-1.5 pr-2 text-right text-gray-700">{v.linked_asset_ids ? <AssetsNum ids={v.linked_asset_ids} label={`Assets carrying ${v.title}`} /> : v.linked_asset_count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}


// ─── Asset Risk Heatmap (treemap) ────────────────────────────────────────
// Rectangles sized by asset criticality, coloured by total open priority
// sum. KEV-affected assets get an outline ring for instant identification.
// Tooltip surfaces the top-3 vulns on hover so the operator can drill in
// without a click.

function _heatmapColor(value: number, max: number): string {
  // 0 → light slate, max → deep red. Gamma curve so mid-range still pops.
  if (max <= 0) return '#cbd5e1';
  const norm = Math.min(1, Math.max(0, value / max));
  const eased = Math.pow(norm, 0.7);
  // Slate-200 → red-600 interpolation.
  const r = Math.round(226 + (220 - 226) * eased);     // 226 → 220
  const g = Math.round(232 + (38  - 232) * eased);     // 232 → 38
  const b = Math.round(240 + (38  - 240) * eased);     // 240 → 38
  return `rgb(${r}, ${g}, ${b})`;
}

// WHITE text only reads on a genuinely deep tile. The old code decided this from a value
// RATIO (value/max > 0.45), which put white text on light/medium (pink) tiles → unreadable.
// Decide from the fill's actual luminance instead: white only when the tile is deep (lum < .2).
function _isDarkFill(color: string): boolean {
  const m = color.match(/\d+/g);
  if (!m || m.length < 3) return false;              // hex fallback (#cbd5e1, light) → dark text
  const [r, g, b] = m.slice(0, 3).map(Number);
  const lin = (v: number) => { const s = v / 255; return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4); };
  const L = 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
  return L < 0.2;
}

// Custom treemap content — gives us KEV ring, label, and value chip.
// recharts passes (x, y, width, height, name, value, ...) for each node.
interface TreemapContentProps {
  x?: number; y?: number; width?: number; height?: number;
  name?: string;
  payload?: AssetHeatmapRow;
  // recharts passes additional props; we ignore them.
  [key: string]: unknown;
}

function HeatmapNode(props: TreemapContentProps & { maxValue: number }) {
  const { x = 0, y = 0, width = 0, height = 0, maxValue } = props;
  // recharts passes the data row's fields on the node itself (the root node has none)
  const payload = (props.payload ?? props) as AssetHeatmapRow;
  if (payload?.asset_id == null) return null;
  const fill = _heatmapColor(payload.value, maxValue);
  const isKev = (payload.kev_count || 0) > 0;
  const labelFits = width > 60 && height > 30;
  const valueFits = width > 80 && height > 50;
  // Light text on dark cells, dark on light — decided from the fill's real luminance
  // (not a value ratio, which white-washed light/medium pink tiles).
  const dark = _isDarkFill(fill);
  return (
    <g style={{ cursor: 'pointer' }} role="button" aria-label={`Open ${payload.asset_name ?? 'this asset'}`}>
      <rect
        x={x} y={y} width={width} height={height}
        style={{ fill, stroke: isKev ? '#dc2626' : '#ffffff', strokeWidth: isKev ? 2 : 1 }}
      />
      {labelFits && (
        <text
          x={x + 6} y={y + 16}
          fontSize={11}
          fontWeight={600}
          fill={dark ? '#ffffff' : '#0f172a'}
        >
          {(payload.asset_name || '—').slice(0, Math.max(4, Math.floor(width / 7)))}
        </text>
      )}
      {valueFits && (
        <text
          x={x + 6} y={y + 30}
          fontSize={10}
          fill={dark ? '#fecaca' : '#475569'}
        >
          {payload.open_vuln_count} open · priority {payload.value.toFixed(0)}
        </text>
      )}
      {isKev && labelFits && (
        <text
          x={x + width - 6} y={y + 14}
          fontSize={9}
          fontWeight={700}
          textAnchor="end"
          fill={dark ? '#fecaca' : '#dc2626'}
        >
          KEV
        </text>
      )}
    </g>
  );
}

function HeatmapTooltip({ active, payload }: { active?: boolean; payload?: Array<{ payload?: AssetHeatmapRow }> }) {
  if (!active || !payload || !payload[0]?.payload) return null;
  const row = payload[0].payload;
  return (
    <div className="rounded-md border border-slate-200 bg-white shadow-lg p-2.5 text-xs max-w-xs">
      <div className="font-semibold text-slate-900 mb-1">{row.asset_name}</div>
      <div className="text-slate-500 mb-1.5 text-[10px] flex gap-2 flex-wrap">
        {row.asset_type && <span>{row.asset_type}</span>}
        {row.criticality && <span>· {row.criticality}</span>}
        {row.internet_facing && <span className="text-orange-600 font-semibold">· INTERNET-FACING</span>}
      </div>
      <div className="grid grid-cols-2 gap-x-3 gap-y-0.5 mb-1.5 text-[11px]">
        <span className="text-slate-500">Open vulns:</span>
        <span className="font-medium text-slate-900">{row.open_vuln_count}</span>
        <span className="text-slate-500">Total priority:</span>
        <span className="font-medium text-slate-900">{row.value.toFixed(2)}</span>
        <span className="text-slate-500">Max priority:</span>
        <span className="font-medium text-slate-900">{row.max_priority.toFixed(2)}</span>
        {row.kev_count > 0 && (
          <>
            <span className="text-red-600">KEV count:</span>
            <span className="font-bold text-red-700">{row.kev_count}</span>
          </>
        )}
      </div>
      {row.top_vulns.length > 0 && (
        <div className="border-t border-slate-100 pt-1.5">
          <div className="text-[10px] uppercase text-slate-500 mb-0.5">Top vulns</div>
          {row.top_vulns.map((v) => (
            <div key={v.id} className="text-[11px] text-slate-700 truncate">
              {v.kev_flag && <span className="text-red-600 font-bold mr-1">KEV</span>}
              {v.title}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/** "Assets with open findings" on the ONE basis every page uses: distinct inventory assets that carry an open
    finding of the register (the hosts the findings summary groups by) - the same number as the Vulnerabilities overview. */
function AssetsWithFindings() {
  const pf = usePageFilters();
  const q = useQuery({ queryKey: ['idash', 'assets-with-open-findings', pf.filters], queryFn: () => findingsSummary(pf.filters, 'asset'), staleTime: 60_000 });
  const ids = (q.data?.groups ?? []).filter((g) => g.key !== 'none').map((g) => Number(g.key));
  if (!q.data) return <span>…</span>;
  return <><AssetsNum ids={ids} label="Assets with open findings" /> asset{ids.length === 1 ? '' : 's'} with open findings</>;
}

function AssetRiskHeatmapSection({ data }: { data?: AssetHeatmapResponse }) {
  // a tile is an asset: it opens that asset (its open-finding count is counted on this card's own basis)
  const rd = useRechartsDrill<any>('assets', (d) => (d?.asset_id ? { id: String(d.asset_id) } : null), (d) => `Asset · ${d?.asset_name ?? ''}`);
  if (!data) {
    return null;
  }
  const rows = data.assets ?? [];
  const maxValue = rows.reduce((m, r) => Math.max(m, r.value), 0);
  const kevRows = rows.filter((r) => (r.kev_count || 0) > 0);
  const assetsDrill = (list: AssetHeatmapRow[], n: number, label: string) => (list.length === n
    ? <Drill as="span" variant="text" scope="none" entity="assets" filters={{ id: list.map((r) => r.asset_id).join(',') || '0' }} count={n} label={label} title={label}>{n}</Drill>
    : <span title="More assets than the heat map lists: the number does not open a list">{n}</span>);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-sm font-semibold text-gray-800 flex items-center gap-2">
          <Server size={14} className="text-rose-600" />
          Asset Risk Heatmap<NotFiltered why="the heat map is aggregated per asset by the server over every finding, without record filters." />
        </h3>
        <div className="text-xs text-gray-500">
          <SameOnOverview what="Where the risk concentrates" /> · <AssetsWithFindings /> · heat map: {assetsDrill(rows, data.summary.total_assets, 'Assets in the heat map: any stored vulnerability row, not de-duplicated')} asset{data.summary.total_assets === 1 ? '' : 's'} with any stored vulnerability row
          {data.summary.assets_with_kev && data.summary.assets_with_kev > 0 ? (
            <> · <span className="font-semibold text-red-700">{assetsDrill(kevRows, data.summary.assets_with_kev, 'Assets with a CISA KEV finding')}</span> with KEV exposure</>
          ) : null}
        </div>
      </div>

      <div className="bg-white border border-gray-200 rounded-xl p-4">
        <p className="text-[11px] text-gray-500 mb-2">
          Rectangles sized by asset criticality, coloured by total open priority sum.
          KEV-affected assets have a red outline. Hover for top vulns on each asset; click a rectangle to open the asset.
        </p>
        {rows.length === 0 ? (
          <div className="h-64 flex items-center justify-center text-xs text-gray-400">
            No assets have open vulnerabilities — or none have been linked yet.
          </div>
        ) : (
          <ResponsiveContainer width="100%" height={360}>
            <Treemap
              data={rows.map((r) => ({ ...r, name: r.asset_name }))}
              dataKey="size"
              stroke="#fff"
              isAnimationActive={false}
              content={<HeatmapNode maxValue={maxValue} /> as unknown as React.ReactElement}
              onClick={(node: any) => rd.act(node?.payload ?? node)}
            >
              <Tooltip content={<HeatmapTooltip /> as unknown as React.ReactElement} />
            </Treemap>
          </ResponsiveContainer>
        )}
      </div>
    </div>
  );
}


export default function VulnerabilityDashboardPage() {
  const rd = useRechartsDrill<any>('findings', markF);
  // The page search and Filters (?pf.*) narrow every finding-basis number and chart; the chart marks' drawers carry them.
  const pf = usePageFilters();
  const P = pf.filters, PA = { ...ALL, ...P };
  const byAssigneeQ = useQuery({ queryKey: ['idash', 'olddash-assignee', P], queryFn: () => findingsSummary(PA, 'assignee'), staleTime: 60_000 });
  const byDeptQ = useQuery({ queryKey: ['idash', 'olddash-dept', P], queryFn: () => findingsSummary(PA, 'department'), staleTime: 60_000 });
  const byMitQ = useQuery({ queryKey: ['idash', 'olddash-mit', P], queryFn: () => findingsSummary(PA, 'mitigated'), staleTime: 60_000 });
  // the server dashboard takes no filters: under a page filter its headline fields are re-read on the finding basis
  const pfDash = useQuery({
    queryKey: ['idash', 'olddash-pf', P], enabled: pf.active, staleTime: 60_000,
    queryFn: async () => {
      const rec = (r: Awaited<ReturnType<typeof findingsSummary>>) => Object.fromEntries((r.groups ?? []).map((g) => [String(g.key).toLowerCase(), g.count])) as Record<string, number>;
      const ages: [string, string][] = [['0-7 days', '..7'], ['8-30 days', '8..30'], ['31-90 days', '31..90'], ['90+ days', '91..']];
      const [sev, stat, od, flow, ...age] = await Promise.all([findingsSummary(PA, 'severity'), findingsSummary(PA, 'status'), findingsSummary({ ...P, overdue: '1' }), findingsFlow(P, 90),
        ...ages.map(([, r]) => findingsSummary({ ...P, age: r }))]);
      return { total: sev.total, bySev: rec(sev), byStat: rec(stat), overdue: od.total, mttr: flow.mttr_days, aging: Object.fromEntries(ages.map(([k], i) => [k, age[i].total])) as Record<string, number> };
    },
  });
  const F = pf.active ? pfDash.data : undefined;
  // Severity Exposure Radar: REAL counts per severity on the finding basis (open vs closed distinct findings).
  // It used to multiply each severity's total by the register-wide active / resolved ratio: an estimate.
  const radarOpen = useQuery({ queryKey: ['idash', 'radar-open', P], queryFn: () => findingsSummary(P), staleTime: 60_000 });
  const radarClosed = useQuery({ queryKey: ['idash', 'radar-closed', P], queryFn: () => findingsSummary({ ...P, state: 'closed' }), staleTime: 60_000 });
  const [trendPeriod, setTrendPeriod] = useState<TrendPeriod>('90d');
  const [reportDownloading, setReportDownloading] = useState(false);
  // Custom date-range state — when both are set and validates, the trend
  // queries + report download switch to `start_date`/`end_date` and ignore
  // the chip selection. Defaulted off so existing users see the same view.
  const [useCustomRange, setUseCustomRange] = useState(false);
  const [customStart, setCustomStart] = useState<string>('');
  const [customEnd, setCustomEnd] = useState<string>('');
  const [dateRangeError, setDateRangeError] = useState<string | null>(null);

  // Resolve the active window once so trends + report + UI stay in sync.
  const activeRange: { mode: 'preset' | 'custom'; period?: string; start?: string; end?: string } = (() => {
    if (useCustomRange && customStart && customEnd && customStart <= customEnd) {
      return { mode: 'custom', start: customStart, end: customEnd };
    }
    return { mode: 'preset', period: trendPeriod };
  })();

  const { data: dashboard, isLoading, refetch } = useQuery({
    queryKey: ['vuln-dashboard'],
    queryFn: async () => {
      const res = await vulnManagementApi.dashboard.get();
      return res.data as DashboardData;
    },
    refetchInterval: 60000,
  });

  const { data: trends } = useQuery({
    // Key includes the resolved range so a custom-date change refetches.
    queryKey: ['vuln-trends', activeRange.mode, activeRange.period ?? '', activeRange.start ?? '', activeRange.end ?? ''],
    queryFn: async () => {
      const res = await vulnManagementApi.dashboard.getTrends(
        activeRange.mode === 'custom'
          ? { start_date: activeRange.start, end_date: activeRange.end }
          : { period: activeRange.period },
      );
      return res.data as TrendsResponse;
    },
    refetchInterval: 120000,
  });

  const handleDownloadReport = async () => {
    // Validate the custom range before firing — saves a roundtrip and gives
    // the user an inline error rather than a silent no-op.
    if (useCustomRange) {
      if (!customStart || !customEnd) {
        setDateRangeError('Pick both a start and an end date.');
        return;
      }
      if (customStart > customEnd) {
        setDateRangeError('Start date must be on or before end date.');
        return;
      }
      setDateRangeError(null);
    }

    setReportDownloading(true);
    try {
      const params = activeRange.mode === 'custom'
        ? { start_date: activeRange.start, end_date: activeRange.end, fmt: 'pdf' as const }
        : { period: activeRange.period, fmt: 'pdf' as const };
      const res = await vulnManagementApi.dashboard.downloadReport(params);
      // Honour whatever media type the server actually sent (it falls back
      // to text/plain when reportlab isn't available on the deployment).
      const headers = res.headers as Record<string, string> | undefined;
      const contentType = (headers?.['content-type'] || 'application/pdf').toString();
      const isPdf = contentType.includes('pdf');
      const blob = new Blob([res.data as BlobPart], { type: isPdf ? 'application/pdf' : 'text/plain' });
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      const windowSlug = activeRange.mode === 'custom'
        ? `${activeRange.start}_to_${activeRange.end}`
        : (activeRange.period ?? 'report');
      a.href = url;
      a.download = `vulnerability-report-${windowSlug}.${isPdf ? 'pdf' : 'txt'}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    } catch (err) {
      console.error('Failed to download vulnerability report', err);
    } finally {
      setReportDownloading(false);
    }
  };

  const { data: trendData } = useQuery({
    queryKey: ['vuln-discovery-trend'],
    queryFn: async () => {
      const res = await vulnManagementApi.dashboard.getDiscoveryTrend(12);
      return res.data as DiscoveryTrend[];
    },
    refetchInterval: 60000,
  });

  // Threat-intelligence aggregations (KEV exposure, composite-priority
  // buckets, EPSS bands, asset-criticality × severity matrix, top-10).
  // Cheap query, refreshed on the same cadence as the main dashboard.
  const { data: threatIntel } = useQuery({
    queryKey: ['vuln-threat-intel'],
    queryFn: async () => {
      const res = await vulnManagementApi.dashboard.getThreatIntel();
      return res.data as ThreatIntelDashboard;
    },
    refetchInterval: 60000,
  });

  // Asset risk heatmap (treemap data). Limited to top-60 by KEV-then-priority
  // server-side so the JSON stays compact even on tenants with thousands of
  // assets.
  const { data: assetHeatmap } = useQuery({
    queryKey: ['vuln-asset-heatmap'],
    queryFn: async () => {
      const res = await vulnManagementApi.dashboard.getAssetRiskHeatmap();
      return res.data as AssetHeatmapResponse;
    },
    refetchInterval: 60000,
  });

  // â”€â”€ Derived values â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
  const total        = F ? F.total : dashboard?.total_vulnerabilities ?? 0;
  const bySev        = F ? F.bySev : dashboard?.by_severity ?? {};
  const byStat       = F ? F.byStat : dashboard?.by_status ?? {};
  const agingBuck    = F ? F.aging : dashboard?.aging_buckets ?? {};
  const byAssignee   = dashboard?.by_assignee ?? {};
  const mitCov       = dashboard?.mitigation_coverage ?? { with_mitigations: 0, without_mitigations: 0 };
  const byDept       = dashboard?.by_department ?? {};
  const overdueCount = F ? F.overdue : dashboard?.overdue_count ?? 0;
  const mttr         = F ? F.mttr : dashboard?.mttr_days;

  const resolvedCount = RESOLVED_STATUSES.reduce((s, k) => s + (byStat[k] ?? 0), 0);
  const openCount     = (byStat['open'] ?? 0) + (byStat['in_progress'] ?? 0);

  const slaPercent = useMemo(() => {
    const sla = dashboard?.sla_compliance;
    if (!sla) return 0;
    // compliance_rate is already 0-100 (null = nothing met or breached yet); average the judged buckets
    const vals = Object.values(sla).map((v) => v.compliance_rate).filter((x): x is number => x != null);
    if (!vals.length) return 0;
    const avg = vals.reduce((s, v) => s + v, 0) / vals.length;
    return Math.min(100, Math.max(0, Math.round(avg)));
  }, [dashboard]);

  const slaColor = slaPercent >= 80 ? '#22c55e' : slaPercent >= 60 ? '#eab308' : '#ef4444';

  // Severity donut data
  const severityData = Object.entries(bySev)
    .filter(([, v]) => v > 0)
    .sort((a, b) =>
      ['critical', 'high', 'medium', 'low', 'info'].indexOf(a[0]) -
      ['critical', 'high', 'medium', 'low', 'info'].indexOf(b[0])
    )
    .map(([k, v]) => ({
      name: k, value: v,
      pct: total > 0 ? Math.round((v / total) * 100) : 0,
      fill: SEV_COLORS[k] ?? '#94a3b8',
      f: { ...ALL, severity: k } as Filters,
    }));

  // Status donut data
  const statusData = Object.entries(byStat)
    .filter(([, v]) => v > 0)
    .map(([k, v]) => ({
      name: k.replace(/_/g, ' '), value: v,
      pct: total > 0 ? Math.round((v / total) * 100) : 0,
      fill: STATUS_COLORS[k] ?? '#94a3b8',
      f: { ...ALL, status: k } as Filters,
    }));

  // Aging bars
  const AGE_F: Record<string, string> = { '0-7 days': '..7', '8-30 days': '8..30', '31-90 days': '31..90', '90+ days': '91..' };
  const agingData = Object.entries(agingBuck).map(([k, v]) => ({
    name: k, value: v, f: (AGE_F[k] ? { age: AGE_F[k] } : null) as Filters | null,
    fill: k.startsWith('90') ? '#ef4444' : k.startsWith('31') ? '#f97316' : k.startsWith('8') ? '#eab308' : '#22c55e',
  }));

  // Assignee donut
  // By assignee / department / mitigation: counted on the finding basis (distinct findings, every state),
  // so each slice, bar and number is the total of the list it opens.
  void byAssignee; void byDept;
  const assigneeData = (byAssigneeQ.data?.groups ?? []).slice(0, 10)
    .map((g, i) => ({ name: g.label, value: g.count, fill: PALETTE[i % PALETTE.length], f: { ...ALL, assignee: g.key } as Filters }));
  const mitOf = (k: string) => (byMitQ.data?.groups ?? []).find((g) => g.key === k)?.count ?? (byMitQ.data ? 0 : (k === '1' ? mitCov.with_mitigations : mitCov.without_mitigations));

  // Mitigation donut
  const mitData = [
    { name: 'With mitigations',    value: mitOf('1'), pct: total > 0 ? Math.round((mitOf('1') / total) * 100) : 0, fill: '#22c55e', f: { ...ALL, mitigated: '1' } as Filters },
    { name: 'Without mitigations', value: mitOf('0'), pct: total > 0 ? Math.round((mitOf('0') / total) * 100) : 0, fill: '#ef4444', f: { ...ALL, mitigated: '0' } as Filters },
  ].filter((d) => d.value > 0);

  // Dept bar
  const deptData = (byDeptQ.data?.groups ?? []).filter((g) => g.key !== 'none').slice(0, 8)
    .map((g, i) => ({
      name: g.label.length > 16 ? g.label.slice(0, 15) + '...' : g.label,
      count: g.count, fill: PALETTE[i % PALETTE.length], f: { ...ALL, department: g.key } as Filters,
    }));

  // Gauge data
  const gaugeData = [{ name: 'SLA', value: slaPercent, fill: slaColor }];

  // Treemap: flat severity Ã— status breakdown
  const treemapData = useMemo(() => {
    const items: { name: string; size: number; fill: string }[] = [];
    for (const [sev, sevCount] of Object.entries(bySev)) {
      if (!sevCount) continue;
      for (const [stat, statCount] of Object.entries(byStat)) {
        if (!statCount) continue;
        const size = Math.max(1, Math.round((sevCount * statCount) / Math.max(1, total)));
        items.push({ name: `${sev} - ${stat.replace(/_/g, ' ')}`, size, fill: SEV_COLORS[sev] ?? '#94a3b8' });
      }
    }
    return items;
  }, [bySev, byStat, total]);

  // â”€â”€ Loading â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
  if (isLoading) {
    return (
      <div className="flex h-[70vh] items-center justify-center">
        <PageLoader size="md" />
      </div>
    );
  }

  // â”€â”€ Render â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
  return (
    <div data-olddash className="h-full overflow-y-auto space-y-4 sm:space-y-5 px-1 sm:px-2 pt-1">
      {/* Ctrl+click on any figure filters the page (?pf.*): the search bar shows the chips and every card recounts */}

      {/* -- Header -- */}
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div className="min-w-0">
          <h2 className="text-lg sm:text-xl font-bold text-gray-900">Security Overview</h2>
          <p className="text-xs text-gray-500">Real-time vulnerability posture across your organisation</p>
        </div>
        <button
          onClick={() => refetch()}
          className="p-1.5 rounded-md text-gray-400 hover:text-gray-600 hover:bg-gray-100 transition-colors flex-shrink-0"
          title="Refresh"
        >
          <RefreshCw size={14} />
        </button>
      </div>

      {/* KPI Cards */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3 sm:gap-4">
        <div className="bg-white border border-gray-200 rounded-xl p-3 border-l-4 border-l-blue-500">
          <p className="text-xs font-semibold text-gray-500 uppercase tracking-wide">Total</p>
          <p className="text-2xl font-bold text-gray-900 mt-1"><N n={total} f={ALL} label="All findings (distinct, every state)" /></p>
          <p className="text-xs text-gray-400 mt-1">distinct findings tracked, every state · <SameOnOverview what="Open findings" /></p>
        </div>
        <div className="bg-white border border-gray-200 rounded-xl p-3 border-l-4 border-l-red-500">
          <p className="text-xs font-semibold text-gray-500 uppercase tracking-wide">Critical / High</p>
          <p className="text-2xl font-bold text-red-600 mt-1">
            <N n={(bySev['critical'] ?? 0) + (bySev['high'] ?? 0)} f={{ ...ALL, severity: 'critical,high' }} label="Critical and High findings (every state)" />
          </p>
          <p className="text-xs text-gray-400 mt-1">immediate attention</p>
        </div>
        <div className="bg-white border border-gray-200 rounded-xl p-3 border-l-4 border-l-amber-500">
          <p className="text-xs font-semibold text-gray-500 uppercase tracking-wide"><Abbr code="MTTR" /></p>
          <p className="text-2xl font-bold text-amber-600 mt-1">
            <Drill as="span" variant="text" scope="none" entity="findings" filters={{ state: 'closed' }} label="Closed findings: the ones the mean time to remediate is measured on" title="Closed findings · behind mean time to remediate">{mttr != null ? `${mttr}d` : '-'}</Drill>
          </p>
          <p className="text-xs text-gray-400 mt-1">mean time to remediate · opens the closed findings</p>
        </div>
        <div className="bg-white border border-gray-200 rounded-xl p-3 border-l-4" style={{ borderLeftColor: slaColor }}>
          <p className="text-xs font-semibold text-gray-500 uppercase tracking-wide"><Abbr code="SLA" /> Compliance</p>
          <p className="text-2xl font-bold mt-1" style={{ color: slaColor }}><Link href="/vulnerabilities/sla" title="SLA compliance by severity - open the SLA breakdown" style={{ color: 'inherit' }}>{slaPercent}%</Link></p>
          <p className="text-xs text-gray-400 mt-1"><N n={overdueCount} f={{ overdue: '1' }} label="Open findings past their due date" /> overdue</p>
        </div>
      </div>

      {/* ── Threat Intelligence & Real-World Risk ────────────────────────
          New section powered by the enrichment columns (CVSS + EPSS + KEV +
          asset criticality). The point: severity alone tells you "how bad
          IF exploited" — these charts show "how likely to be exploited" and
          "where the blast radius actually lands". */}
      <ThreatIntelligenceSection data={threatIntel} heat={assetHeatmap} />

      {/* ── Asset Risk Heatmap (treemap) ──────────────────────────────
          One screen tells you which assets to send the next patching
          cycle at: rectangles sized by asset criticality, coloured by
          total open-priority sum. */}
      <AssetRiskHeatmapSection data={assetHeatmap} />

      {/* Trends & Reports — fixed-vs-new, status-change velocity, and a
          downloadable PDF/text report covering the same window. */}
      <div className="bg-white border border-gray-200 rounded-xl p-4">
        <div className="flex flex-wrap items-start justify-between gap-3 mb-3">
          <div>
            <h3 className="text-sm font-semibold text-gray-700 flex items-center gap-2">
              <TrendingUp size={14} className="text-blue-600" />
              Trends &amp; Historical Breakdown<NotFiltered why="the trend series come from the trends service (daily history), which takes no record filters." />
            </h3>
            <p className="text-xs text-gray-400 mt-0.5">
              Vulnerabilities discovered, resolved, and status changes over the selected window.
            </p>
          </div>
          <div className="flex items-start gap-2 flex-wrap">
            <div className="flex flex-col gap-1.5">
              <div className="flex rounded-lg border border-gray-200 overflow-hidden text-xs">
                {(['60d', '90d', 'quarter', '180d', '365d'] as TrendPeriod[]).map((p) => (
                  <button
                    key={p}
                    onClick={() => { setUseCustomRange(false); setDateRangeError(null); setTrendPeriod(p); }}
                    className={`px-3 py-1.5 transition-colors ${
                      !useCustomRange && trendPeriod === p
                        ? 'bg-blue-600 text-white'
                        : 'bg-white text-gray-700 hover:bg-gray-50'
                    }`}
                  >
                    {PERIOD_LABEL[p]}
                  </button>
                ))}
                <button
                  onClick={() => {
                    const next = !useCustomRange;
                    setUseCustomRange(next);
                    setDateRangeError(null);
                    // Pre-fill the dates with the last 90 days as a sensible
                    // starting point — the user can edit either bound.
                    if (next && (!customStart || !customEnd)) {
                      const end = new Date();
                      const start = new Date();
                      start.setDate(end.getDate() - 90);
                      setCustomEnd(end.toISOString().slice(0, 10));
                      setCustomStart(start.toISOString().slice(0, 10));
                    }
                  }}
                  className={`px-3 py-1.5 transition-colors border-l border-gray-200 ${
                    useCustomRange ? 'bg-blue-600 text-white' : 'bg-white text-gray-700 hover:bg-gray-50'
                  }`}
                  title="Pick a custom start and end date for the report"
                >
                  Custom…
                </button>
              </div>
              {useCustomRange && (
                <div className="flex items-center gap-2 flex-wrap">
                  <input
                    type="date"
                    value={customStart}
                    max={customEnd || undefined}
                    onChange={(e) => { setCustomStart(e.target.value); setDateRangeError(null); }}
                    className="rounded-md border border-gray-300 bg-white px-2 py-1 text-xs text-gray-800 focus:outline-none focus:ring-1 focus:ring-blue-500"
                  />
                  <span className="text-xs text-gray-500">to</span>
                  <input
                    type="date"
                    value={customEnd}
                    min={customStart || undefined}
                    max={new Date().toISOString().slice(0, 10)}
                    onChange={(e) => { setCustomEnd(e.target.value); setDateRangeError(null); }}
                    className="rounded-md border border-gray-300 bg-white px-2 py-1 text-xs text-gray-800 focus:outline-none focus:ring-1 focus:ring-blue-500"
                  />
                  {dateRangeError && (
                    <span className="text-xs text-red-600">{dateRangeError}</span>
                  )}
                </div>
              )}
            </div>
            <button
              onClick={handleDownloadReport}
              disabled={reportDownloading}
              className="flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700 disabled:bg-gray-400"
              title={useCustomRange
                ? `Download executive PDF for ${customStart || '—'} → ${customEnd || '—'}`
                : 'Download executive PDF covering the selected window'}
            >
              {reportDownloading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Download className="h-3.5 w-3.5" />}
              Download Executive Report
            </button>
          </div>
        </div>

        {/* Trend summary cards */}
        <div className="grid grid-cols-2 md:grid-cols-5 gap-2 mb-3">
          <div className="rounded-lg border border-gray-100 bg-gray-50 p-2">
            <p className="text-[10px] uppercase tracking-wide text-gray-500">New</p>
            <p className="text-lg font-bold text-rose-600">{trends?.summary?.start
              ? <N n={trends.summary.total_discovered ?? 0} f={{ ...ALL, first: `${trends.summary.start.slice(0, 10)}..${trends.summary.end.slice(0, 10)}` }} label="Findings first detected in the selected window" />
              : (trends?.summary?.total_discovered ?? 0)}</p>
          </div>
          <div className="rounded-lg border border-gray-100 bg-gray-50 p-2">
            <p className="text-[10px] uppercase tracking-wide text-gray-500">Fixed</p>
            <p className="text-lg font-bold text-emerald-600">{trends?.summary?.start
              ? <N n={trends.summary.total_resolved ?? 0} f={{ ...ALL, raw: '1', resolved: `${trends.summary.start.slice(0, 10)}..${trends.summary.end.slice(0, 10)}` }} label="Finding records resolved in the selected window" />
              : (trends?.summary?.total_resolved ?? 0)}</p>
          </div>
          <div className="rounded-lg border border-gray-100 bg-gray-50 p-2">
            <p className="text-[10px] uppercase tracking-wide text-gray-500">Net change</p>
            <p
              className={`text-lg font-bold ${
                (trends?.summary?.net_change ?? 0) > 0 ? 'text-rose-600' : 'text-emerald-600'
              }`}
            >
              {trends?.summary?.net_change != null
                ? `${trends.summary.net_change > 0 ? '+' : ''}${trends.summary.net_change}`
                : '0'}
            </p>
          </div>
          <div className="rounded-lg border border-gray-100 bg-gray-50 p-2">
            <p className="text-[10px] uppercase tracking-wide text-gray-500"><Abbr code="MTTR" /> (in window)</p>
            <p className="text-lg font-bold text-amber-600">
              {trends?.summary?.mttr_days_within_window != null
                ? `${trends.summary.mttr_days_within_window}d`
                : '-'}
            </p>
          </div>
          <div className="rounded-lg border border-gray-100 bg-gray-50 p-2">
            <p className="text-[10px] uppercase tracking-wide text-gray-500">Status changes · events</p>
            <p className="text-lg font-bold text-indigo-600"><span title="Workflow events in the window. One finding can change status several times, so this is an activity count; the findings they happened on are the number on the right.">{trends?.summary?.total_status_changes ?? 0}</span>
              {trends?.summary?.start && <span className="ml-1.5 text-[11px] font-medium text-gray-500">on <FindingsTotal filters={{ ...ALL, changed: `${trends.summary.start.slice(0, 10)}..${trends.summary.end.slice(0, 10)}` }} label="Findings whose status changed in the selected window" /> findings</span>}</p>
          </div>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {/* Discovered vs Resolved (grouped bars) */}
          <div className="rounded-lg border border-gray-100 p-2">
            <p className="text-xs font-medium text-gray-600 mb-1">Discovered vs Resolved</p>
            <ResponsiveContainer width="100%" height={220}>
              <BarChart
                data={(trends?.buckets ?? []).map((d, i) => ({
                  date: d,
                  Discovered: trends?.discovered?.[i]?.count ?? 0,
                  Resolved: trends?.resolved?.[i]?.count ?? 0,
                  win: bucketWindow(d, trends?.bucket),
                }))}
                margin={{ top: 4, right: 8, bottom: 0, left: -10 }}
              >
                <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" />
                <XAxis
                  dataKey="date"
                  tick={{ fontSize: 10 }}
                  tickFormatter={(v) => (typeof v === 'string' ? v.slice(5) : v)}
                  interval="preserveStartEnd"
                />
                <YAxis tick={{ fontSize: 10 }} allowDecimals={false} />
                <Tooltip />
                <Legend wrapperStyle={{ fontSize: 11 }} />
                <Bar dataKey="Discovered" fill="#ef4444" cursor="pointer" onClick={(en: any, _i: number, e: any) => rd.act({ f: { ...ALL, first: en?.payload?.win } }, e)} />
                <Bar dataKey="Resolved" fill="#22c55e" cursor="pointer" onClick={(en: any, _i: number, e: any) => rd.act({ f: { ...ALL, raw: '1', resolved: en?.payload?.win } }, e)} />
              </BarChart>
            </ResponsiveContainer>
          </div>

          {/* Status-change velocity (line) */}
          <div className="rounded-lg border border-gray-100 p-2">
            <p className="text-xs font-medium text-gray-600 mb-1">Status change activity</p>
            <ResponsiveContainer width="100%" height={220}>
              <LineChart
                data={(trends?.status_changes ?? []).map((p) => ({ date: p.date, count: p.count }))}
                margin={{ top: 4, right: 8, bottom: 0, left: -10 }}
              >
                <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" />
                <XAxis
                  dataKey="date"
                  tick={{ fontSize: 10 }}
                  tickFormatter={(v) => (typeof v === 'string' ? v.slice(5) : v)}
                  interval="preserveStartEnd"
                />
                <YAxis tick={{ fontSize: 10 }} allowDecimals={false} />
                <Tooltip />
                <Line type="monotone" dataKey="count" stroke="#3279A3" strokeWidth={2} dot={false} />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </div>

        {/* Task progress strip */}
        {trends?.summary?.task_progress?.total ? (
          <div className="mt-3 rounded-lg border border-gray-100 bg-gray-50 p-2 text-xs text-gray-600">
            <span className="font-semibold text-gray-700">Linked task progress:</span>{' '}
            {Object.entries(trends.summary.task_progress.by_status || {})
              .map(([k, v]) => `${k}: ${v}`)
              .join(' · ')}{' '}
            <span className="text-gray-500">(total {trends.summary.task_progress.total})</span>
          </div>
        ) : null}
      </div>

      {/* -- Severity Exposure Radar -- */}
      {(() => {
        const sevOrder = ['critical','high','medium','low','info'] as const;
        const openBy = radarOpen.data?.findings.by_severity ?? {};
        const closedBy = radarClosed.data?.findings.by_severity ?? {};
        const radarData = sevOrder
          .map((sev) => ({
            subject: sev.charAt(0).toUpperCase() + sev.slice(1),
            active: openBy[sev] ?? 0,          // counted, not estimated
            resolved: closedBy[sev] ?? 0,
            total: (openBy[sev] ?? 0) + (closedBy[sev] ?? 0),
          }))
          .filter((d) => d.total > 0);
        // each point opens that severity's open / closed findings; each polygon opens its whole side
        const radarDot = (closed: boolean, fill: string) => (p: any) => {
          const sev = String(p?.payload?.subject ?? '').toLowerCase();
          return <circle key={`${closed}-${sev}`} cx={p.cx} cy={p.cy} r={4} fill={fill} style={{ cursor: 'pointer' }}
            onClick={(e) => rd.act({ f: closed ? { state: 'closed', severity: sev } : { severity: sev } }, e)}><title>{`${closed ? 'Closed' : 'Open'} ${sev} findings`}</title></circle>;
        };
        const radarShape = (closed: boolean) => (p: any) => (
          <polygon points={(p.points ?? []).map((q: any) => `${q.x},${q.y}`).join(' ')} fill={p.fill} fillOpacity={p.fillOpacity} stroke={p.stroke} strokeWidth={p.strokeWidth}
            style={{ cursor: 'pointer' }} onClick={(e) => rd.act({ f: closed ? { state: 'closed' } : {} }, e)}><title>{closed ? 'Every closed finding' : 'Every open finding'}</title></polygon>
        );
        return (
          <div className="bg-white border border-gray-200 rounded-xl p-4">
            <div className="flex items-start justify-between mb-1">
              <div>
                <h3 className="text-sm font-semibold text-gray-700">Severity Exposure Radar</h3>
                <p className="text-xs text-gray-400 mt-0.5">Open vs resolved distinct findings per severity (counted)</p>
              </div>
              <div className="flex items-center gap-4 text-xs">
                <span className="flex items-center gap-1.5"><span className="w-3 h-3 rounded-full inline-block" style={{ backgroundColor: '#ef4444' }} />Active</span>
                <span className="flex items-center gap-1.5"><span className="w-3 h-3 rounded-full inline-block" style={{ backgroundColor: '#22c55e' }} />Resolved</span>
              </div>
            </div>
            {radarData.length < 2 ? (
              <div className="flex items-center justify-center h-64 text-gray-400 text-sm">Need data across at least 2 severity levels</div>
            ) : (
              <div className="flex items-center gap-6">
                <ResponsiveContainer width="60%" height={280}>
                  <RadarChart data={radarData} margin={{ top: 10, right: 24, bottom: 10, left: 24 }}>
                    <PolarGrid stroke="#d1d5db" strokeWidth={1.5} />
                    <PolarAngleAxis dataKey="subject" tick={false} />
                    <PolarRadiusAxis tick={false} axisLine={false} />
                    <Radar name="Active" dataKey="active"
                      stroke="#ef4444" fill="#ef4444" fillOpacity={0.65} strokeWidth={2.5} shape={radarShape(false)} dot={radarDot(false, '#ef4444')} />
                    <Radar name="Resolved" dataKey="resolved"
                      stroke="#22c55e" fill="#22c55e" fillOpacity={0.45} strokeWidth={2.5} shape={radarShape(true)} dot={radarDot(true, '#22c55e')} />
                    <Tooltip formatter={(v: number, name: string) => [v, name]} />
                  </RadarChart>
                </ResponsiveContainer>
                <div className="flex-1 space-y-2.5 min-w-0">
                  {radarData.map((d) => {
                    const sev = d.subject.toLowerCase();
                    const color = SEV_COLORS[sev] ?? '#94a3b8';
                    const actPct  = d.total > 0 ? Math.round((d.active  / d.total) * 100) : 0;
                    const resPct  = d.total > 0 ? Math.round((d.resolved / d.total) * 100) : 0;
                    return (
                      <div key={d.subject}>
                        <div className="flex items-center justify-between text-xs mb-0.5">
                          <span className="font-semibold capitalize flex items-center gap-1.5">
                            <span className="w-2.5 h-2.5 rounded-full flex-shrink-0" style={{ backgroundColor: color }} />
                            {d.subject}
                          </span>
                          <span className="text-gray-500"><N n={d.total} f={{ ...ALL, severity: sev }} label={`${d.subject} findings, every state`} /> total &nbsp;·&nbsp;
                            <span style={{ color }}><N n={d.active} f={{ severity: sev }} label={`Open ${d.subject} findings`} /> active</span> &nbsp;·&nbsp;
                            <span className="text-emerald-600"><N n={d.resolved} f={{ state: 'closed', severity: sev }} label={`Closed ${d.subject} findings`} /> resolved</span>
                          </span>
                        </div>
                        <div className="h-2.5 rounded-full bg-gray-100 overflow-hidden flex">
                          <div className="h-full" style={{ width: `${actPct}%`, backgroundColor: color }} />
                          <div className="h-full bg-emerald-400" style={{ width: `${resPct}%` }} />
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        );
      })()}

      {/* Metric Breakdown (stacked progress bars) */}
      <div className="bg-white border border-gray-200 rounded-xl p-4">
        <p className="text-xs font-semibold text-gray-400 uppercase tracking-wider mb-4">Metric Breakdown</p>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
          <div>
            <p className="text-xs font-medium text-gray-500 mb-3">By Severity</p>
            <div className="space-y-2.5">
              {(['critical','high','medium','low','info'] as const).map((sev) => {
                const val = bySev[sev] ?? 0;
                const pct = total > 0 ? Math.round((val / total) * 100) : 0;
                if (!val) return null;
                return (
                  <div key={sev}>
                    <div className="flex items-center justify-between text-xs mb-0.5">
                      <span className="capitalize font-medium text-gray-700 flex items-center gap-1.5">
                        <span className="w-2 h-2 rounded-full inline-block" style={{ backgroundColor: SEV_COLORS[sev] }} />
                        {sev}
                      </span>
                      <span className="text-gray-700 font-semibold"><N n={val} f={{ ...ALL, severity: sev }} label={`${sev[0].toUpperCase() + sev.slice(1)} findings, every state`} /> <span className="text-gray-400 font-normal">({pct}%)</span></span>
                    </div>
                    <div className="h-3 rounded-full bg-gray-100 overflow-hidden">
                      <div className="h-full rounded-full transition-all duration-700" style={{ width: `${pct}%`, backgroundColor: SEV_COLORS[sev] }} />
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
          <div>
            <p className="text-xs font-medium text-gray-500 mb-3">By Status &amp; Coverage</p>
            <div className="space-y-2.5">
              {([
                { label: 'Open',         color: '#ef4444', value: byStat['open'] ?? 0, f: { ...ALL, status: 'open' } },
                { label: 'In Progress',  color: '#f97316', value: byStat['in_progress'] ?? 0, f: { ...ALL, status: 'in_progress' } },
                { label: 'Remediated',   color: '#22c55e', value: resolvedCount, f: { state: 'closed' } },
                { label: 'Mitigated',    color: '#8b5cf6', value: mitOf('1'), f: { ...ALL, mitigated: '1' } },
              ] as { label: string; color: string; value: number; f: Filters }[]).map((item) => {
                const pct = total > 0 ? Math.round((item.value / total) * 100) : 0;
                return (
                  <div key={item.label}>
                    <div className="flex items-center justify-between text-xs mb-0.5">
                      <span className="font-medium text-gray-700 flex items-center gap-1.5">
                        <span className="w-2 h-2 rounded-full inline-block" style={{ backgroundColor: item.color }} />
                        {item.label}
                      </span>
                      <span className="text-gray-700 font-semibold"><N n={item.value} f={item.f} label={`${item.label} findings`} /> <span className="text-gray-400 font-normal">({pct}%)</span></span>
                    </div>
                    <div className="h-3 rounded-full bg-gray-100 overflow-hidden">
                      <div className="h-full rounded-full transition-all duration-700" style={{ width: `${pct}%`, backgroundColor: item.color }} />
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      </div>
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">

        {/* SLA Speedometer */}
        <div className="bg-white border border-gray-200 rounded-xl p-4 flex flex-col">
          <div className="flex items-center gap-2 mb-4">
            <Shield size={15} className="text-gray-500" />
            <h3 className="text-sm font-semibold text-gray-700">SLA Compliance Gauge<NotFiltered why="SLA compliance rates are computed per severity by the SLA service over every finding, without record filters." /></h3>
          </div>
          <div className="flex flex-col items-center justify-center flex-1">
            {(() => {
              const cx = 100, cy = 100, r = 76;
              const toXY = (deg: number, rad: number) => ({
                x: cx + rad * Math.cos((deg * Math.PI) / 180),
                y: cy - rad * Math.sin((deg * Math.PI) / 180),
              });
              const valDeg = 180 - slaPercent * 1.8;
              const trackStart = toXY(180, r);
              const trackEnd   = toXY(0, r);
              const progEnd    = toXY(valDeg, r);
              const needleTip  = toXY(valDeg, r - 14);
              const nb1        = toXY(valDeg + 90, 8);
              const nb2        = toXY(valDeg - 90, 8);
              const largeArc   = slaPercent > 50 ? 1 : 0;
              return (
                <svg viewBox="0 0 200 108" className="w-full max-w-[200px]">
                  <path d={`M ${trackStart.x.toFixed(1)} ${trackStart.y.toFixed(1)} A ${r} ${r} 0 0 1 ${trackEnd.x.toFixed(1)} ${trackEnd.y.toFixed(1)}`}
                    fill="none" stroke="#e2e8f0" strokeWidth="14" strokeLinecap="round" />
                  {slaPercent > 0 && (
                    <path d={`M ${trackStart.x.toFixed(1)} ${trackStart.y.toFixed(1)} A ${r} ${r} 0 ${largeArc} 1 ${progEnd.x.toFixed(1)} ${progEnd.y.toFixed(1)}`}
                      fill="none" stroke={slaColor} strokeWidth="14" strokeLinecap="round" />
                  )}
                  <polygon
                    points={`${needleTip.x.toFixed(1)},${needleTip.y.toFixed(1)} ${nb1.x.toFixed(1)},${nb1.y.toFixed(1)} ${nb2.x.toFixed(1)},${nb2.y.toFixed(1)}`}
                    fill="#374151" />
                  <circle cx={cx} cy={cy} r={6} fill="#374151" />
                  <circle cx={cx} cy={cy} r={3} fill="#ffffff" />
                  <text x="16" y="106" fontSize="10" fill="#94a3b8">0%</text>
                  <text x="164" y="106" fontSize="10" fill="#94a3b8">100%</text>
                </svg>
              );
            })()}
            <div className="flex flex-col items-center mt-2">
              <span className="text-3xl font-bold leading-tight" style={{ color: slaColor }}>{slaPercent}%</span>
              <span className="text-xs text-gray-500 font-medium mt-0.5">overall SLA rate</span>
              {overdueCount > 0 && (
                <span className="mt-1.5 inline-flex items-center gap-1 rounded-full bg-red-100 px-2.5 py-0.5 text-xs font-semibold text-red-600">
                  <N n={overdueCount} f={{ overdue: '1' }} label="Open findings past their due date" /> overdue
                </span>
              )}
            </div>
          </div>
          <div className="mt-4 space-y-2 border-t border-gray-100 pt-4">
            {Object.entries(dashboard?.sla_compliance ?? {}).slice(0, 4).map(([sev, data]) => (
              <div key={sev} className="flex items-center justify-between text-xs">
                <div className="flex items-center gap-2">
                  <span className="w-2 h-2 rounded-full" style={{ backgroundColor: SEV_COLORS[sev] ?? '#94a3b8' }} />
                  <span className="capitalize text-gray-600">{sev}</span>
                </div>
                <span className="font-semibold text-gray-700">{Math.min(100, Math.round(data.compliance_rate ?? 0))}%</span>
              </div>
            ))}
          </div>
        </div>

        {/* Severity Donut */}
        <div className="bg-white border border-gray-200 rounded-xl p-4">
          <div className="flex items-center gap-2 mb-4">
            <AlertTriangle size={15} className="text-gray-500" />
            <h3 className="text-sm font-semibold text-gray-700 flex-1">Severity Distribution</h3>
            <SameOnOverview what="Open by severity" />
          </div>
          {severityData.length === 0 ? (
            <div className="flex items-center justify-center h-40 text-gray-400 text-sm">No data yet</div>
          ) : (
            <div className="flex items-center gap-5">
              <div className="relative w-[130px] h-[130px] flex-shrink-0">
                <ResponsiveContainer width="100%" height="100%">
                  <PieChart>
                    <Pie
                      data={severityData} cx="50%" cy="50%"
                      innerRadius={36} outerRadius={60} paddingAngle={3} dataKey="value"
                      {...rd.pie}
                    >
                      {severityData.map((d, i) => (
                        <Cell key={i} fill={d.fill} className="cursor-pointer" />
                      ))}
                    </Pie>
                    <Tooltip content={<PieTip />} />
                  </PieChart>
                </ResponsiveContainer>
                <div className="absolute inset-0 flex flex-col items-center justify-center pointer-events-none">
                  <span className="text-xl font-bold text-gray-900 pointer-events-auto"><N n={total} f={ALL} label="All findings (distinct, every state)" /></span>
                  <span className="text-[10px] text-gray-400">total</span>
                </div>
              </div>
              <div className="flex flex-col gap-2 flex-1 min-w-0">
                {severityData.map((d) => (
                  <Drill key={d.name} entity="findings" scope="none" filters={d.f} count={d.value} label={`${d.name[0].toUpperCase() + d.name.slice(1)} findings, every state`}
                    className="flex items-center justify-between text-xs rounded px-2 py-1 transition-colors hover:bg-gray-50">
                    <div className="flex items-center gap-2">
                      <span className="w-2.5 h-2.5 rounded-full flex-shrink-0" style={{ backgroundColor: d.fill }} />
                      <span className="text-gray-700 capitalize">{d.name}</span>
                    </div>
                    <div className="flex items-center gap-1">
                      <span className="font-bold text-gray-800">{d.value}</span>
                      <span className="text-gray-400">({d.pct}%)</span>
                    </div>
                  </Drill>
                ))}
              </div>
            </div>
          )}
        </div>

        {/* Status Donut */}
        <div className="bg-white border border-gray-200 rounded-xl p-4">
          <div className="flex items-center gap-2 mb-4">
            <TrendingUp size={15} className="text-gray-500" />
            <h3 className="text-sm font-semibold text-gray-700 flex-1">Status Breakdown</h3>
            <SameOnOverview what="Remediation posture" />
          </div>
          {statusData.length === 0 ? (
            <div className="flex items-center justify-center h-40 text-gray-400 text-sm">No data yet</div>
          ) : (
            <div className="flex items-center gap-5">
              <div className="relative w-[130px] h-[130px] flex-shrink-0">
                <ResponsiveContainer width="100%" height="100%">
                  <PieChart>
                    <Pie data={statusData} cx="50%" cy="50%" innerRadius={36} outerRadius={60} paddingAngle={3} dataKey="value" {...rd.pie}>
                      {statusData.map((d, i) => (<Cell key={i} fill={d.fill} />))}
                    </Pie>
                    <Tooltip content={<PieTip />} />
                  </PieChart>
                </ResponsiveContainer>
                <div className="absolute inset-0 flex flex-col items-center justify-center pointer-events-none">
                  <span className="text-xl font-bold text-gray-900 pointer-events-auto" title="Findings in status open or in progress">{openCount}</span>
                  <span className="text-[10px] text-gray-400">open</span>
                </div>
              </div>
              <div className="flex flex-col gap-2 flex-1 min-w-0">
                {statusData.map((d) => (
                  <div key={d.name} className="flex items-center justify-between text-xs">
                    <div className="flex items-center gap-2">
                      <span className="w-2.5 h-2.5 rounded-full flex-shrink-0" style={{ backgroundColor: d.fill }} />
                      <span className="text-gray-700 capitalize">{d.name}</span>
                    </div>
                    <div className="flex items-center gap-1">
                      <span className="font-bold text-gray-800"><N n={d.value} f={d.f} label={`Findings in status ${d.name}`} /></span>
                      <span className="text-gray-400">({d.pct}%)</span>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Discovery Trend: hidden */}

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">

      {/* By Assignee */}
        <div className="bg-white border border-gray-200 rounded-xl p-4">
          <div className="flex items-center gap-2 mb-4">
            <Users size={15} className="text-gray-500" />
            <h3 className="text-sm font-semibold text-gray-700">By Assignee</h3>
          </div>
          {assigneeData.length === 0 ? (
            <div className="flex items-center justify-center h-40 text-gray-400 text-sm">No assignments yet</div>
          ) : (
            <div className="flex items-center gap-4">
              <div className="relative w-[110px] h-[110px] flex-shrink-0">
                <ResponsiveContainer width="100%" height="100%">
                  <PieChart>
                    <Pie data={assigneeData} cx="50%" cy="50%" innerRadius={28} outerRadius={50} paddingAngle={2} dataKey="value" {...rd.pie}>
                      {assigneeData.map((d, i) => (<Cell key={i} fill={d.fill} />))}
                    </Pie>
                    <Tooltip formatter={(v: number) => [v, 'vulns']} />
                  </PieChart>
                </ResponsiveContainer>
                <div className="absolute inset-0 flex flex-col items-center justify-center pointer-events-none">
                  <span className="text-sm font-bold text-gray-800 pointer-events-auto"><N n={assigneeData.filter((d) => d.f.assignee !== 'none').reduce((s, d) => s + d.value, 0)} f={{ ...ALL, assignee: '!none' }} label="Findings assigned to someone" /></span>
                  <span className="text-[9px] text-gray-400">assigned</span>
                </div>
              </div>
              <div className="flex flex-col gap-1.5 flex-1 min-w-0 max-h-[120px] overflow-y-auto">
                {assigneeData.map((d) => (
                  <div key={d.name} className="flex items-center justify-between text-xs">
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span className="w-2 h-2 rounded-full flex-shrink-0" style={{ backgroundColor: d.fill }} />
                      <span className="text-gray-600 truncate">{d.name}</span>
                    </div>
                    <span className="font-semibold text-gray-800 ml-2 flex-shrink-0"><N n={d.value} f={d.f} label={`Findings · ${d.name}`} /></span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>

        {/* Mitigation Coverage */}
        <div className="bg-white border border-gray-200 rounded-xl p-4">
          <div className="flex items-center gap-2 mb-4">
            <Shield size={15} className="text-gray-500" />
            <h3 className="text-sm font-semibold text-gray-700">Mitigation Coverage</h3>
          </div>
          {mitData.length === 0 ? (
            <div className="flex items-center justify-center h-40 text-gray-400 text-sm">No mitigation data</div>
          ) : (
            <div className="flex flex-col items-center gap-4">
              <div className="relative w-[130px] h-[130px]">
                <ResponsiveContainer width="100%" height="100%">
                  <PieChart>
                    <Pie data={mitData} cx="50%" cy="50%" innerRadius={36} outerRadius={60} paddingAngle={4} dataKey="value" {...rd.pie}>
                      {mitData.map((d, i) => (<Cell key={i} fill={d.fill} />))}
                    </Pie>
                    <Tooltip content={<PieTip />} />
                  </PieChart>
                </ResponsiveContainer>
                <div className="absolute inset-0 flex flex-col items-center justify-center pointer-events-none">
                  <span className="text-lg font-bold text-gray-900">
                    {total > 0 ? Math.round((mitOf('1') / total) * 100) : 0}%
                  </span>
                  <span className="text-[10px] text-gray-400">covered</span>
                </div>
              </div>
              <div className="w-full space-y-2">
                {mitData.map((d) => (
                  <div key={d.name} className="flex items-center justify-between text-xs">
                    <div className="flex items-center gap-2">
                      <span className="w-2.5 h-2.5 rounded-full" style={{ backgroundColor: d.fill }} />
                      <span className="text-gray-600">{d.name}</span>
                    </div>
                    <span className="font-semibold text-gray-800"><N n={d.value} f={d.f} label={`Findings ${d.name.toLowerCase()}`} /></span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>

        {/* By Department */}
        <div className="bg-white border border-gray-200 rounded-xl p-4">
          <div className="flex items-center gap-2 mb-4">
            <Building2 size={15} className="text-gray-500" />
            <h3 className="text-sm font-semibold text-gray-700">By Department</h3>
          </div>
          {deptData.length === 0 ? (
            <div className="flex items-center justify-center h-40 text-gray-400 text-sm">No department data</div>
          ) : (
            <ResponsiveContainer width="100%" height={Math.min(220, Math.max(100, deptData.length * 30))}>
              <BarChart data={deptData} layout="vertical" margin={{ left: 4, right: 28, top: 2, bottom: 2 }}>
                <XAxis type="number" hide tick={{ fontSize: 10 }} />
                <YAxis type="category" dataKey="name" width={104} tick={{ fontSize: 10, fill: '#6b7280' }} />
                <Tooltip formatter={(v: number) => [v, 'Vulnerabilities']} cursor={{ fill: 'rgba(0,0,0,0.03)' }} />
                <Bar dataKey="count" radius={[0, 4, 4, 0]} {...rd.bar} label={{ position: 'right', fontSize: 10, fill: '#475569' }}>
                  {deptData.map((d, i) => (<Cell key={i} fill={d.fill} />))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          )}
        </div>
      </div>

      {/* â”€â”€ Aging Analysis + Remediation Progress â”€â”€ */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">

        {/* Aging */}
        <div className="bg-white border border-gray-200 rounded-xl p-4">
          <h3 className="text-sm font-semibold text-gray-700 mb-4 flex items-center justify-between gap-2">Vulnerability Age Distribution <SameOnOverview what="Open backlog age" /></h3>
          {agingData.every((d) => d.value === 0) ? (
            <div className="flex items-center justify-center h-44 text-gray-400 text-sm">No aging data</div>
          ) : (
            <ResponsiveContainer width="100%" height={180}>
              <BarChart data={agingData} layout="vertical">
                <XAxis type="number" tick={{ fill: '#9ca3af', fontSize: 11 }} allowDecimals={false} />
                <YAxis type="category" dataKey="name" tick={{ fill: '#9ca3af', fontSize: 11 }} width={90} />
                <Tooltip formatter={(v: number) => [v, 'Vulnerabilities']} />
                <Bar dataKey="value" radius={[0, 6, 6, 0]} {...rd.bar} label={{ position: 'right', fontSize: 10, fill: '#475569' }}>
                  {agingData.map((d, i) => (<Cell key={i} fill={d.fill} />))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          )}
        </div>

        {/* Remediation Progress */}
        <div className="bg-white border border-gray-200 rounded-xl p-4">
          <h3 className="text-sm font-semibold text-gray-700 mb-4">Remediation Progress</h3>
          {statusData.length === 0 ? (
            <div className="flex items-center justify-center h-44 text-gray-400 text-sm">No status data</div>
          ) : (
            <div className="space-y-4">
              {statusData.map((s) => (
                <div key={s.name} className="space-y-1">
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-medium text-gray-700 capitalize">{s.name}</span>
                    <span className="font-bold text-gray-800">
                      <N n={s.value} f={s.f} label={`Findings in status ${s.name}`} /> <span className="font-normal text-gray-400">({s.pct}%)</span>
                    </span>
                  </div>
                  <div className="h-2 rounded-full bg-gray-100 overflow-hidden">
                    <div className="h-full rounded-full transition-all duration-700" style={{ width: `${s.pct}%`, backgroundColor: s.fill }} />
                  </div>
                </div>
              ))}
              <div className="pt-3 border-t border-gray-100 flex items-center justify-between text-sm">
                <span className="text-gray-500">Resolution rate</span>
                <span className="font-bold text-green-600">{total > 0 ? Math.round((resolvedCount / total) * 100) : 0}%</span>
              </div>
            </div>
          )}
        </div>
      </div>

    </div>
  );
}
