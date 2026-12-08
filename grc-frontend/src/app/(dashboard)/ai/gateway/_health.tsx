'use client';

/** Health tab: each route, model connection and model judged from its real traffic over the last 15 minutes
 *  (no background test calls). The thresholds the status uses are shown on the page. */
import { useQuery } from '@tanstack/react-query';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { HowThisWorks } from '../../helpdesk/_how';
import { QK, errText, errorLabel, getHealth, type HealthRow, type HealthStatus, type HealthThresholds } from './_api';
import { Empty, Failed, Loading, TD, TH, ms, pct, when } from './_ui';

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

function classes(r: HealthRow) {
  const e = Object.entries(r.errors_by_class);
  if (!e.length) return <span style={{ color: T.muted }}>none</span>;
  return (
    <span className="flex flex-wrap gap-1">
      {e.sort((a, b) => b[1] - a[1]).map(([k, n]) => (
        <span key={k} className="rounded px-1 py-px text-[10.5px] font-semibold" style={{ background: T.track, color: T.ink2 }} title={k}>
          {errorLabel(k)} · {n}
        </span>
      ))}
    </span>
  );
}

function HealthTable({ title, rows, what, filterKey, openRequests }: {
  title: string; rows: HealthRow[]; what: string; filterKey: 'route' | 'model' | null; openRequests: (f: Record<string, string>) => void;
}) {
  return (
    <Box title={title} data-health={what}>
      {rows.length ? (
        <div className="overflow-x-auto">
          <table className={`w-full min-w-[980px] table-fixed border-collapse ${DENSE}`}>
            <colgroup>
              <col style={{ width: '20%' }} /><col style={{ width: 96 }} /><col style={{ width: 82 }} /><col style={{ width: 70 }} />
              <col /><col style={{ width: 66 }} /><col style={{ width: 66 }} /><col style={{ width: 66 }} /><col style={{ width: 62 }} />
              <col style={{ width: 62 }} /><col style={{ width: 112 }} /><col style={{ width: 112 }} />
            </colgroup>
            <thead>
              <tr>
                <th className={TH}>{what}</th><th className={TH}>Status</th><th className={`${TH} text-right`}>Calls (15 min)</th>
                <th className={`${TH} text-right`}>Errors</th><th className={TH}>Errors by class</th>
                <th className={`${TH} text-right`}>p50</th><th className={`${TH} text-right`}>p95</th><th className={`${TH} text-right`}>p99</th>
                <th className={`${TH} text-right`}>TTFT</th><th className={`${TH} text-right`}>Tok/s</th>
                <th className={TH}>Last success</th><th className={TH}>Last error</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={String(r.id ?? r.label)} className="border-b border-[#EEF1F4] last:border-0" data-health-row={r.status}>
                  <td className={`${TD} truncate`}>
                    {filterKey && r.id != null ? (
                      <button type="button" onClick={() => openRequests({ range: '24h', [filterKey]: String(r.id) })} title={`Open the requests of ${r.label}`}
                        className={`max-w-full truncate text-left font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{r.label}</button>
                    ) : <span className="font-semibold" style={{ color: T.text }}>{r.label}</span>}
                    {r.provider && <span className="block truncate text-[10.5px]" style={{ color: T.muted }}>{r.provider}</span>}
                  </td>
                  <td className={TD}><HealthChip status={r.status} /></td>
                  <td className={`${TD} text-right tabular-nums`}>{r.requests.toLocaleString()}</td>
                  <td className={`${TD} text-right tabular-nums`} style={{ color: r.error_rate >= 0.05 ? T.danger : undefined }}>{r.counted ? pct(r.error_rate) : '—'}</td>
                  <td className={TD}>{classes(r)}</td>
                  <td className={`${TD} text-right tabular-nums`}>{ms(r.p50_ms)}</td>
                  <td className={`${TD} text-right tabular-nums`} title={r.baseline_p50_ms != null ? `7-day median ${ms(r.baseline_p50_ms)}` : undefined}>{ms(r.p95_ms)}</td>
                  <td className={`${TD} text-right tabular-nums`}>{ms(r.p99_ms)}</td>
                  <td className={`${TD} text-right tabular-nums`}>{ms(r.ttft_p50_ms)}</td>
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

function Rules({ t }: { t: HealthThresholds }) {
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

export function HealthTab({ goRoutes, openRequests }: { goRoutes: () => void; openRequests: (f: Record<string, string>) => void }) {
  const q = useQuery({ queryKey: QK.health, queryFn: getHealth, refetchInterval: 30_000 });
  if (q.isError) return <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />;
  const d = q.data;
  if (!d) return <Loading what="route health" />;
  const t = d.thresholds;
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-gateway-health>
      <HowThisWorks compact>
        Health comes from your apps&apos; real calls over the last {t.window_minutes} minutes; the gateway sends no test traffic of its own.
        Only successes and provider faults count toward the error rate: refused keys, budget or rate limits, guardrail blocks and requests the provider rejected as malformed do not.
        Use <b>Test</b> on the Routes tab to try a route by hand. Updated {when(d.as_of)}.
      </HowThisWorks>
      <Rules t={t} />
      {!d.routes.length ? (
        <Box title="Routes">
          <Empty title="No routes yet." action={<button type="button" onClick={goRoutes} className={`text-[12.5px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Add a route</button>}>
            A route maps the model name your app sends to one of your AI model connections.
          </Empty>
        </Box>
      ) : <HealthTable title="Routes" what="Route" rows={d.routes} filterKey="route" openRequests={openRequests} />}
      <HealthTable title="Model connections" what="Connection" rows={d.connections} filterKey={null} openRequests={openRequests} />
      <HealthTable title="Models" what="Model" rows={d.models} filterKey="model" openRequests={openRequests} />
    </div>
  );
}
