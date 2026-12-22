'use client';

/** "Health now" strip at the top of the Overview: each route and model connection judged from its real traffic over
 *  the last 15 minutes (no background test calls). A route opens the request log filtered to it; the rules are in
 *  the (i) help. */
import { useQuery } from '@tanstack/react-query';
import { T, focusRing } from '@/lib/interactive/tokens';
import { HowThisWorks } from '../../helpdesk/_how';
import { HealthChip, HealthRules, type HealthRow } from '@/components/ai/health';
import { QK, getHealth } from './_api';
import { ms, pct, when } from '@/components/ai/ui';

const tip = (r: HealthRow) => [
  `${r.requests.toLocaleString()} calls in 15 min`, r.counted ? `${pct(r.error_rate)} errors` : null,
  r.p95_ms != null ? `p95 ${ms(r.p95_ms)}` : null, r.failovers ? `${r.failovers.toLocaleString()} failed over to a backup` : null, r.last_error ? `last error ${when(r.last_error)}` : null,
].filter(Boolean).join(' · ');

export function HealthStrip({ openRequests }: { openRequests: (f: Record<string, string>) => void }) {
  const q = useQuery({ queryKey: QK.health, queryFn: getHealth, refetchInterval: 30_000 });
  const d = q.data;
  if (!d || (!d.routes.length && !d.connections.length)) return null;
  const t = d.thresholds;
  const item = (r: HealthRow, kind: 'route' | 'connection') => (
    <li key={`${kind}-${String(r.id ?? r.label)}`} className="inline-flex items-center gap-1.5" title={tip(r)} data-health-row={r.status}>
      {kind === 'route' && r.id != null ? (
        <button type="button" onClick={() => openRequests({ range: '24h', route: String(r.id) })} title={`Open the calls of ${r.label} · ${tip(r)}`}
          className={`max-w-[180px] truncate font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{r.label}</button>
      ) : <span className="max-w-[180px] truncate font-semibold" style={{ color: T.text }}>{r.label}</span>}
      <HealthChip status={r.status} />
    </li>
  );
  return (
    <section aria-label="Health now" className="flex flex-wrap items-center gap-x-4 gap-y-1.5 rounded-xl border bg-white px-3 py-2 text-[12px]"
      style={{ borderColor: T.border }} data-health-strip>
      <span className="text-[11px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>Health now</span>
      {d.routes.length > 0 && (
        <ul className="flex flex-wrap items-center gap-x-3 gap-y-1" aria-label="Models">{d.routes.map((r) => item(r, 'route'))}</ul>
      )}
      {d.connections.length > 0 && (
        <ul className="flex flex-wrap items-center gap-x-3 gap-y-1 border-l pl-3" style={{ borderColor: T.border }} aria-label="Model connections">
          <li className="text-[11px]" style={{ color: T.muted }}>Connections</li>
          {d.connections.map((r) => item(r, 'connection'))}
        </ul>
      )}
      <span className="flex-1" />
      <span className="text-[11px]" style={{ color: T.muted }}>Updated {when(d.as_of)}</span>
      <HowThisWorks compact>
        <p className="mb-2">
          Health comes from your apps&apos; real calls over the last {t.window_minutes} minutes; the gateway sends no test traffic of its own.
          Only successes and provider faults count toward the error rate: refused keys, budget or rate limits, guardrail blocks and requests
          the provider rejected as malformed do not. Use <b>Test connection</b> on a provider under Providers to try it by hand.
        </p>
        <HealthRules t={t} />
      </HowThisWorks>
    </section>
  );
}
