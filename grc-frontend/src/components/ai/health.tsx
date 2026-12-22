'use client';

/** Health status of AI traffic (customer gateway routes / models, CAIVA's own AI features / models): the chip and
 *  the rules it follows, with the thresholds the server judged by. */
import { Box, DENSE } from '@/app/(dashboard)/admin/ai-guardrails/_box';
import { T, focusRing } from '@/lib/interactive/tokens';
import { TD, TH, ms, pct, when } from './ui';

export type HealthThresholds = {
  window_minutes: number; degraded_error_rate: number; down_error_rate: number; p95_vs_7d_median: number;
  last_calls: number; baseline_days: number; min_calls: number;
};
export type HealthStatus = 'healthy' | 'degraded' | 'down' | 'low_traffic' | 'idle';
export type HealthRow = {
  id: string | number | null; label: string; provider?: string | null; status: HealthStatus; requests: number;
  counted: number; successes: number; errors: number; error_rate: number; errors_by_class: Record<string, number>;
  p50_ms: number | null; p95_ms: number | null; p99_ms: number | null; ttft_p50_ms: number | null;
  tokens_per_s: number | null; baseline_p50_ms: number | null; last_success: string | null; last_error: string | null;
  blocked?: number;
  /** AI gateway: calls a backup answered or tried (route), or failed tries a backup took over (account, model) */
  failovers?: number;
};

const STATUS: Record<HealthStatus, { label: string; c: string; bg: string; dot: string }> = {
  healthy: { label: 'Healthy', c: '#047857', bg: '#ECFDF5', dot: '#10B981' },
  degraded: { label: 'Degraded', c: '#92400E', bg: '#FEF4E4', dot: '#F59E0B' },
  down: { label: 'Down', c: '#B91C1C', bg: '#FEF2F2', dot: '#DC2626' },
  low_traffic: { label: 'Not enough traffic', c: '#475569', bg: '#F1F5F9', dot: '#CBD5E1' },
  idle: { label: 'No traffic', c: '#475569', bg: '#F1F5F9', dot: '#94A3B8' },
};

export function HealthChip({ status }: { status: HealthStatus }) {
  const s = STATUS[status];
  return (
    <span className="inline-flex items-center gap-1.5 rounded px-1.5 py-0.5 text-[11px] font-semibold" style={{ color: s.c, background: s.bg }}>
      <span className="h-1.5 w-1.5 rounded-full" style={{ background: s.dot }} aria-hidden />{s.label}
    </span>
  );
}

export function HealthRules({ t }: { t: HealthThresholds }) {
  return (
    <ul className="flex flex-wrap gap-x-5 gap-y-1 text-[12px]" style={{ color: T.ink2 }} data-health-rules>
      <li><HealthChip status="down" /> none of the last {t.last_calls} calls succeeded, or {pct(t.down_error_rate, 0)}+ errors once {t.min_calls}+ calls counted</li>
      <li><HealthChip status="degraded" /> {pct(t.degraded_error_rate, 0)}+ errors, or p95 latency above {t.p95_vs_7d_median}× its {t.baseline_days}-day median, once {t.min_calls}+ calls counted</li>
      <li><HealthChip status="low_traffic" /> fewer than {t.min_calls} calls counted: too few to judge (the counts are still shown)</li>
      <li><HealthChip status="healthy" /> otherwise</li>
      <li><HealthChip status="idle" /> no calls in the last {t.window_minutes} minutes</li>
    </ul>
  );
}

function classes(r: HealthRow, errLabel: (c: string) => string) {
  const e = Object.entries(r.errors_by_class);
  if (!e.length) return <span style={{ color: T.muted }}>none</span>;
  return (
    <span className="flex flex-wrap gap-1">
      {e.sort((a, b) => b[1] - a[1]).map(([k, n]) => (
        <span key={k} className="rounded px-1 py-px text-[10.5px] font-semibold" style={{ background: T.track, color: T.ink2 }} title={k}>
          {errLabel(k)} · {n}
        </span>
      ))}
    </span>
  );
}

/** One health table. onOpen: the name opens the log filtered to that row. ttft: show time to first token (streams). */
export function HealthTable({ title, rows, what, onOpen, errLabel = (c) => c, ttft = false }: {
  title: string; rows: HealthRow[]; what: string; onOpen?: (r: HealthRow) => void; errLabel?: (c: string) => string; ttft?: boolean;
}) {
  return (
    <Box title={title} data-health={what}>
      {rows.length ? (
        <div className="overflow-x-auto">
          <table className={`w-full min-w-[980px] table-fixed border-collapse ${DENSE}`}>
            <colgroup>
              <col style={{ width: '20%' }} /><col style={{ width: 96 }} /><col style={{ width: 82 }} /><col style={{ width: 70 }} />
              <col /><col style={{ width: 66 }} /><col style={{ width: 66 }} /><col style={{ width: 66 }} />{ttft && <col style={{ width: 62 }} />}
              <col style={{ width: 62 }} /><col style={{ width: 112 }} /><col style={{ width: 112 }} />
            </colgroup>
            <thead>
              <tr>
                <th className={TH}>{what}</th><th className={TH}>Status</th><th className={`${TH} text-right`}>Calls (15 min)</th>
                <th className={`${TH} text-right`}>Errors</th><th className={TH}>Errors by class</th>
                <th className={`${TH} text-right`}>p50</th><th className={`${TH} text-right`}>p95</th><th className={`${TH} text-right`}>p99</th>
                {ttft && <th className={`${TH} text-right`}>TTFT</th>}<th className={`${TH} text-right`}>Tok/s</th>
                <th className={TH}>Last success</th><th className={TH}>Last error</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={String(r.id ?? r.label)} className="border-b border-[#EEF1F4] last:border-0" data-health-row={r.status}>
                  <td className={`${TD} truncate`}>
                    {onOpen && r.id != null ? (
                      <button type="button" onClick={() => onOpen(r)} title={`Open the calls of ${r.label}`}
                        className={`max-w-full truncate text-left font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{r.label}</button>
                    ) : <span className="font-semibold" style={{ color: T.text }}>{r.label}</span>}
                    {r.provider && <span className="block truncate text-[10.5px]" style={{ color: T.muted }}>{r.provider}</span>}
                  </td>
                  <td className={TD}><HealthChip status={r.status} /></td>
                  <td className={`${TD} text-right tabular-nums`} title={r.blocked ? `${r.blocked} more stopped by a guardrail (not counted)` : undefined}>{r.requests.toLocaleString()}</td>
                  <td className={`${TD} text-right tabular-nums`} style={{ color: r.error_rate >= 0.05 ? T.danger : undefined }}>{r.counted ? pct(r.error_rate) : '—'}</td>
                  <td className={TD}>{classes(r, errLabel)}</td>
                  <td className={`${TD} text-right tabular-nums`}>{ms(r.p50_ms)}</td>
                  <td className={`${TD} text-right tabular-nums`} title={r.baseline_p50_ms != null ? `7-day median ${ms(r.baseline_p50_ms)}` : undefined}>{ms(r.p95_ms)}</td>
                  <td className={`${TD} text-right tabular-nums`}>{ms(r.p99_ms)}</td>
                  {ttft && <td className={`${TD} text-right tabular-nums`}>{ms(r.ttft_p50_ms)}</td>}
                  <td className={`${TD} text-right tabular-nums`}>{r.tokens_per_s != null ? r.tokens_per_s.toFixed(0) : '—'}</td>
                  <td className={`${TD} tabular-nums`}>{when(r.last_success)}</td>
                  <td className={`${TD} tabular-nums`} style={{ color: r.last_error ? T.danger : undefined }}>{when(r.last_error)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <p className="px-4 py-5 text-[12px]" style={{ color: T.muted }}>No traffic in the last 7 days.</p>}
    </Box>
  );
}
