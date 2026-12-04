'use client';

/** Shared bits for Database Health: status tones and the per-check results table
 * (used by the fleet drawer and the asset page card). */
import { useState, type ReactNode } from 'react';
import { CheckCircle2, ChevronDown, Info, Wrench, XCircle } from 'lucide-react';
import type { HealthCheck, HealthConnection, HealthStatus } from '@/lib/dbHealthApi';
import { Pill, nfmt, type Tone } from '../dashboard/_components/kit';
import { Sparkline } from '../dashboard/_components/charts';

export type FleetStatus = HealthStatus | 'never' | 'unsupported' | 'offline';

export const STATUS: Record<FleetStatus, Tone> = {
  crit:        { label: 'Critical',      c: '#B91C1C', ink: '#991B1B', bg: '#FDECEC' },
  warn:        { label: 'Warning',       c: '#F59E0B', ink: '#92400E', bg: '#FEF4E4' },
  error:       { label: 'Check error',   c: '#7C3AED', ink: '#5B21B6', bg: '#F3EEFE' },
  ok:          { label: 'Healthy',       c: '#16A34A', ink: '#166534', bg: '#EAF7EE' },
  n_a:         { label: 'Not applicable', c: '#94A3B8', ink: '#475569', bg: '#F1F5F9' },
  offline:     { label: 'Offline',       c: '#DC2626', ink: '#991B1B', bg: '#FDECEC' },
  never:       { label: 'Not checked yet', c: '#94A3B8', ink: '#475569', bg: '#F1F5F9' },
  unsupported: { label: 'Engine not supported yet', c: '#CBD5E1', ink: '#64748B', bg: '#F8FAFC' },
};

export const fleetStatus = (c: HealthConnection): FleetStatus =>
  !c.supported ? 'unsupported' : !c.last_run ? 'never'
    // same rule as the fleet view: a run that could not connect is Offline, not Critical
    : c.last_run.error?.startsWith('could not connect') ? 'offline' : c.last_run.status;

const daysLeft = (n: number) => (n < 0 ? `ended ${nfmt(-n)} days ago` : `${nfmt(n)} days left`);

export const fmtValue = (c: Pick<HealthCheck, 'value' | 'unit'>) =>
  c.value == null ? '—' : typeof c.value === 'boolean' ? (c.value ? 'yes' : 'no')
    : typeof c.value === 'number' && c.unit === 'days left' ? daysLeft(c.value)
    : `${typeof c.value === 'number' ? nfmt(c.value) : String(c.value)} ${c.unit}`;

export const fmtThresholds = (th: Record<string, number>) =>
  Object.entries(th).map(([k, v]) => `${k.replace('_', ' ')} ${v}`).join(' · ') || '—';

const cell = (x: unknown) => x == null ? '—' : Array.isArray(x) ? x.map(String).join(', ') : typeof x === 'object' ? JSON.stringify(x) : String(x);
const human = (k: string) => k.replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase());

// Keys starting with "_" are internal (settings snapshot); deadlocks get their own graph; rules / notes get their own view.
const HIDDEN = (k: string) => k.startsWith('_') || k === 'deadlocks' || k === 'rules' || k === 'note' || k === 'not_checked';

type Rule = { id: string; title: string; severity: string; passed: boolean; evidence: unknown; fix: string };
const SEVERITY: Record<string, { label: string; ink: string; bg: string }> = {
  high: { label: 'High', ink: '#991B1B', bg: '#FDECEC' }, medium: { label: 'Medium', ink: '#92400E', bg: '#FEF4E4' },
  low: { label: 'Low', ink: '#475569', bg: '#F1F5F9' },
};
const SEV_RANK: Record<string, number> = { high: 0, medium: 1, low: 2 };

/** Advisor rules (security / configuration): failed rules as cards with what was found and how to fix it,
 * passed rules folded away. */
function RulesView({ rules, notChecked }: { rules: Rule[]; notChecked?: string[] }) {
  const [showPassed, setShowPassed] = useState(false);
  const failed = rules.filter((r) => !r.passed).sort((a, b) => (SEV_RANK[a.severity] ?? 3) - (SEV_RANK[b.severity] ?? 3));
  const passed = rules.filter((r) => r.passed);
  return (
    <div className="flex flex-col gap-2.5">
      <div className="flex flex-wrap items-center gap-2 text-[11.5px]">
        <span className="font-semibold text-[#0F172A]">{rules.length} rules checked</span>
        {failed.length > 0 && <span className="rounded-full bg-[#FDECEC] px-2 py-0.5 font-semibold text-[#991B1B]">{failed.length} to fix</span>}
        <span className="rounded-full bg-[#EAF7EE] px-2 py-0.5 font-semibold text-[#166534]">{passed.length} passed</span>
      </div>
      {failed.map((r) => {
        const sev = SEVERITY[r.severity] ?? SEVERITY.low;
        return (
          <article key={r.id} className="overflow-hidden rounded-[10px] border border-[#ECEFF4] bg-white">
            <header className="flex items-start gap-2.5 px-3.5 pt-3">
              <XCircle size={16} aria-hidden className="mt-0.5 shrink-0" style={{ color: sev.ink }} />
              <div className="min-w-0 flex-1">
                <p className="m-0 text-[13px] font-semibold text-[#0F172A]">{r.title}</p>
                <p className="m-0 mt-1 flex flex-wrap items-center gap-1.5 text-[11.5px] text-[#64748B]">
                  <span className="rounded-full px-2 py-[1px] text-[10.5px] font-semibold" style={{ color: sev.ink, background: sev.bg }}>{sev.label} risk</span>
                  <span>Found:</span><code className="rounded-[5px] bg-[#F1F5F9] px-1.5 py-[1px] text-[11px] text-[#334155]">{cell(r.evidence)}</code>
                </p>
              </div>
            </header>
            <div className="mx-3.5 mb-3 mt-2.5 flex gap-2 rounded-[8px] bg-[#F5F9FD] px-3 py-2 text-[12px] leading-5 text-[#1E3A5F]">
              <Wrench size={13} aria-hidden className="mt-[3px] shrink-0 text-[#28578F]" />
              <span><b className="font-semibold">How to fix: </b>{r.fix}</span>
            </div>
          </article>);
      })}
      {passed.length > 0 && (
        <div className="rounded-[10px] border border-[#ECEFF4] bg-white">
          <button type="button" onClick={() => setShowPassed((v) => !v)} aria-expanded={showPassed}
            className="flex w-full items-center gap-2 px-3.5 py-2.5 text-left text-[12px] font-medium text-[#166534]">
            <CheckCircle2 size={15} aria-hidden /> {passed.length} rule{passed.length === 1 ? '' : 's'} passed
            <ChevronDown size={14} aria-hidden className={`ml-auto text-[#94A3B8] transition-transform ${showPassed ? 'rotate-180' : ''}`} />
          </button>
          {showPassed && (
            <ul className="m-0 list-none border-t border-[#F1F3F7] px-3.5 py-2">
              {passed.map((r) => (
                <li key={r.id} className="flex items-center gap-2 py-1 text-[12px] text-[#334155]">
                  <CheckCircle2 size={13} aria-hidden className="shrink-0 text-[#16A34A]" />
                  <span className="min-w-0 flex-1 truncate">{r.title}</span>
                  <code className="max-w-[45%] truncate text-[11px] text-[#64748B]">{cell(r.evidence)}</code>
                </li>))}
            </ul>)}
        </div>)}
      {!!notChecked?.length && (
        <p className="m-0 flex gap-2 rounded-[8px] border border-[#FDE7C4] bg-[#FFFBF2] px-3 py-2 text-[11.5px] leading-5 text-[#92400E]">
          <Info size={13} aria-hidden className="mt-[3px] shrink-0" />
          <span><b className="font-semibold">Not checked: </b>{notChecked.join('; ')}</span>
        </p>)}
    </div>
  );
}

function DetailView({ detail, onPlan }: { detail: Record<string, unknown>; onPlan?: (queryId: string) => void }) {
  const d = detail || {};
  const entries = Object.entries(d).filter(([k, v]) => !HIDDEN(k) && v !== '' && v != null);
  const rules = Array.isArray(d.rules) ? (d.rules as Rule[]) : null;
  const facts = entries.filter(([, v]) => !Array.isArray(v) || (v.length > 0 && typeof v[0] !== 'object'));
  const tables = entries.filter(([, v]) => Array.isArray(v) && v.length > 0 && typeof v[0] === 'object') as [string, Record<string, unknown>[]][];
  if (!rules && !facts.length && !tables.length) return null;
  return (
    <div className="flex flex-col gap-3">
      {rules && <RulesView rules={rules} notChecked={d.not_checked as string[] | undefined} />}
      {facts.length > 0 && (
        <dl className="m-0 grid grid-cols-[repeat(auto-fill,minmax(150px,1fr))] gap-2">
          {facts.map(([k, v]) => (
            <div key={k} className="min-w-0 rounded-[8px] bg-[#F8FAFC] px-2.5 py-1.5">
              <dt className="truncate text-[10.5px] font-medium uppercase tracking-[0.04em] text-[#94A3B8]">{human(k)}</dt>
              <dd className="m-0 break-words text-[12px] font-medium text-[#0F172A]">
                {k === 'days_left' && typeof v === 'number' ? daysLeft(v)
                  : v && typeof v === 'object' && !Array.isArray(v) ? Object.entries(v as Record<string, unknown>).map(([a, b]) => `${a} ${String(b)}`).join(', ') : cell(v)}</dd>
            </div>))}
        </dl>)}
      {tables.map(([k, v]) => {
        const cols = Object.keys(v[0]);
        return (
          <div key={k} className="overflow-hidden rounded-[10px] border border-[#ECEFF4]">
            <p className="m-0 border-b border-[#ECEFF4] bg-[#F8FAFC] px-3 py-1.5 text-[11.5px] font-semibold text-[#334155]">{human(k)} <span className="font-normal text-[#94A3B8]">({v.length})</span></p>
            <div className="max-h-[240px] overflow-auto">
              <table className="w-full text-[11.5px]">
                <thead className="sticky top-0 bg-white text-left text-[10.5px] uppercase tracking-[0.04em] text-[#94A3B8]">
                  <tr>{cols.map((c) => <th key={c} className="px-3 py-1.5 font-medium">{human(c)}</th>)}{k === 'queries' && onPlan && <th />}</tr></thead>
                <tbody>{v.map((row, i) => {
                  const qid = (row.query_id ?? row.queryid) as string | undefined;
                  return (
                    <tr key={i} className="border-t border-[#F1F3F7]">{cols.map((c) => <td key={c} className="max-w-[320px] px-3 py-1.5 align-top text-[#334155] [overflow-wrap:anywhere]">{cell(row[c])}</td>)}
                      {k === 'queries' && onPlan && <td className="px-3 align-top">{qid && <button type="button" onClick={() => onPlan(String(qid))}
                        className="whitespace-nowrap font-medium text-[#28578F] hover:underline">View plan</button>}</td>}
                    </tr>);
                })}</tbody>
              </table>
            </div>
          </div>);
      })}
    </div>
  );
}

const ORDER: Record<string, number> = { crit: 0, error: 1, warn: 2, ok: 3, n_a: 4 };
const BAR: Record<string, string> = { crit: '#DC2626', error: '#7C3AED', warn: '#D97706', ok: '#16A34A', n_a: '#CBD5E1' };
type Filter = 'all' | 'problems' | 'ok' | 'n_a';

export function ChecksTable({ checks, series, renderExtra, onPlan }: {
  checks: HealthCheck[];
  series?: Record<string, { value: number | null }[]>;
  /** Extra content under a check (deadlock graph, investigation, actions). */
  renderExtra?: (c: HealthCheck) => ReactNode;
  onPlan?: (queryId: string) => void;
}) {
  const isProblem = (c: HealthCheck) => ['crit', 'warn', 'error'].includes(c.status);
  const counts = { all: checks.length, problems: checks.filter(isProblem).length, ok: checks.filter((c) => c.status === 'ok').length, n_a: checks.filter((c) => c.status === 'n_a').length };
  const [filter, setFilter] = useState<Filter>('all');
  const shown = checks.filter((c) => filter === 'all' || (filter === 'problems' ? isProblem(c) : c.status === filter))
    .sort((a, b) => (ORDER[a.status] ?? 5) - (ORDER[b.status] ?? 5));
  const chips: [Filter, string][] = [['all', 'All'], ['problems', 'Needs attention'], ['ok', 'Healthy'], ['n_a', 'Not applicable']];
  return (
    <div className="flex flex-col gap-2.5">
      <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter checks">
        {chips.filter(([k]) => k === 'all' || counts[k] > 0).map(([k, l]) => (
          <button key={k} type="button" aria-pressed={filter === k} onClick={() => setFilter(k)}
            className={`inline-flex h-7 items-center gap-1.5 rounded-full border px-3 text-[12px] font-medium ${filter === k ? 'border-[#28578F] bg-[#28578F] text-white' : 'border-[#E2E5EC] bg-white text-[#475569] hover:border-[#BFD3EA]'}`}>
            {l}<span className={`tabular-nums ${filter === k ? 'text-white/80' : k === 'problems' ? 'text-[#B91C1C]' : 'text-[#94A3B8]'}`}>{counts[k]}</span></button>))}
      </div>
      <ul className="m-0 flex list-none flex-col gap-2 p-0">
        {shown.map((c) => <CheckRow key={c.key} c={c} pts={(series?.[c.key] ?? []).map((p) => p.value).filter((v): v is number => typeof v === 'number')}
          showTrend={!!series} open={isProblem(c)} renderExtra={renderExtra} onPlan={onPlan} />)}
      </ul>
    </div>
  );
}

function CheckRow({ c, pts, showTrend, open: openDefault, renderExtra, onPlan }: {
  c: HealthCheck; pts: number[]; showTrend: boolean; open: boolean; renderExtra?: (c: HealthCheck) => ReactNode; onPlan?: (queryId: string) => void;
}) {
  const [open, setOpen] = useState(openDefault);
  const note = typeof c.detail?.note === 'string' ? c.detail.note : '';
  const th = Object.entries(c.thresholds || {});
  const hasMore = Object.entries(c.detail || {}).some(([k, v]) => !HIDDEN(k) && v !== '' && v != null) || Array.isArray(c.detail?.rules) || !!renderExtra;
  return (
    <li className="overflow-hidden rounded-[12px] border border-[#E6E9EF] bg-white" style={{ boxShadow: `inset 3px 0 0 ${BAR[c.status] ?? '#CBD5E1'}` }}>
      <button type="button" onClick={() => hasMore && setOpen((o) => !o)} aria-expanded={hasMore ? open : undefined}
        className={`grid w-full grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 py-3 pl-4 pr-3 text-left sm:grid-cols-[minmax(0,1fr)_110px_120px_120px_20px] ${hasMore ? 'hover:bg-[#FAFBFC]' : 'cursor-default'}`}>
        <span className="min-w-0">
          <span className="flex flex-wrap items-center gap-2">
            <span className="text-[13px] font-semibold text-[#0F172A]">{c.label}</span>
            <Pill tone={STATUS[c.status]} />
          </span>
          {note && <span className="mt-0.5 block truncate text-[11.5px] text-[#64748B]" title={note}>{note}</span>}
        </span>
        <span className="text-right text-[14px] font-semibold tabular-nums text-[#0F172A]">{fmtValue(c)}</span>
        <span className="hidden sm:block">{showTrend && (pts.length > 1 ? <Sparkline points={pts} label={`${c.label} trend`} width={110} height={26} /> : <span className="text-[11px] text-[#CBD5E1]">no trend yet</span>)}</span>
        <span className="hidden text-[11px] leading-4 text-[#64748B] sm:block">{th.length ? th.map(([k, v]) => <span key={k} className="block"><span className="text-[#94A3B8]">{human(k)}</span> {v}</span>) : <span className="text-[#CBD5E1]">no limits</span>}</span>
        <span className="hidden sm:block">{hasMore && <ChevronDown size={15} aria-hidden className={`text-[#94A3B8] transition-transform ${open ? 'rotate-180' : ''}`} />}</span>
      </button>
      {open && hasMore && (
        <div className="flex flex-col gap-2 border-t border-[#F1F3F7] bg-[#FCFCFD] px-4 py-3">
          <DetailView detail={c.detail} onPlan={onPlan} />
          {renderExtra && <div className="flex flex-wrap items-center gap-x-3 gap-y-1">{renderExtra(c)}</div>}
        </div>)}
    </li>
  );
}
