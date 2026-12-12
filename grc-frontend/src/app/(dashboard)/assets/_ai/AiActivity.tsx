'use client';

/**
 * The AI item drawer's "Connections & evaluations" and "Gateway usage" sections (plan §8.26): what the item is
 * linked to beyond discovery. GET /ai-inventory/items/{id}/activity joins model connections made from the item
 * (or, for a gateway route, the route's connection), the latest completed LLM evaluation per model, and the
 * gateway routes on those connections with traffic (24 h / 7 d) and health. Metadata only, never prompt or reply text.
 * Shown only with assets:ai_governance:view (the API answers {governance: false} without it).
 */
import { useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { FlaskConical, Loader2, Network, PlugZap } from 'lucide-react';
import { usePermissions } from '@/hooks/usePermissions';
import { aiActivity, aiActivityKey, approvalApplies, fmtWhen, type AiItem, type AiTraffic, type AiRouteHealth } from './aiApi';

const CHIP = 'inline-flex items-center whitespace-nowrap rounded-full px-2 py-[1px] text-[10.5px] font-semibold';
const MUTED = 'text-[#94A3B8]';
const LINK = 'text-[#005B96] hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96]';
const BTN = 'inline-flex items-center gap-1 whitespace-nowrap rounded-[7px] border border-[#9cc0dd] bg-white px-2 py-[2px] text-[11.5px] font-semibold text-[#005B96] hover:bg-[#EFF5FA] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96]';
export const HEALTH: Record<AiRouteHealth['status'], { label: string; cls: string }> = {
  healthy: { label: 'Healthy', cls: 'bg-[#E7F5EE] text-[#1F7A54]' }, degraded: { label: 'Degraded', cls: 'bg-[#FBF2DF] text-[#9A6410]' },
  down: { label: 'Down', cls: 'bg-[#FBEAEA] text-[#B23A3A]' }, low_traffic: { label: 'Not enough traffic', cls: 'bg-[#F1F4F6] text-[#475569]' }, idle: { label: 'Idle', cls: 'bg-[#F1F4F6] text-[#64748B]' },
};
const HEALTH_HELP = 'From real gateway traffic: down at 25% errors once a route has 20 calls, or when its last 10 calls all failed; degraded at 5% errors or p95 latency over twice its 7-day median (20 calls or more); not enough traffic below 20 calls; idle with no calls.';

export const compact = (n?: number | null) => (n == null ? '—' : Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 }).format(n));
export const usd = (n?: number | null) => (n == null ? '—' : n < 0.01 && n > 0 ? '< $0.01' : `$${n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);
export const pct = (n?: number | null) => (n == null ? '—' : `${(n * 100).toFixed(n > 0 && n < 0.1 ? 1 : 0)}%`);
export const ms = (n?: number | null) => {
  if (n == null) return '—';
  if (n < 1000) return `${n} ms`;
  if (n < 120_000) return `${(n / 1000).toFixed(1)} s`;
  const m = Math.round(n / 60_000);
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
};

export function HealthChip({ s }: { s?: AiRouteHealth['status'] | null }) {
  const h = HEALTH[s ?? 'idle'] ?? HEALTH.idle;
  return <span className={`${CHIP} ${h.cls}`} title={HEALTH_HELP} data-ai-health={s ?? 'idle'}>{h.label}</span>;
}

export function Sec({ title, k, tip, children }: { title: string; k: string; tip?: string; children: ReactNode }) {
  return (
    <section className="border-t border-[#EEF1F4] py-2.5" data-ai-section-block={k} aria-label={title}>
      <h3 className="m-0 mb-1 text-[10.5px] font-bold uppercase tracking-[.06em] text-[#64748B]" title={tip}>{title}</h3>
      {children}
    </section>
  );
}

const Empty = ({ children }: { children: ReactNode }) => <p className={`m-0 text-[12px] ${MUTED}`}>{children}</p>;

export function Metric({ label, value, tip, bad }: { label: string; value: string; tip?: string; bad?: boolean }) {
  return (
    <div className="flex min-w-0 flex-col rounded-[8px] border border-[#EEF1F4] bg-[#FAFBFC] px-2 py-1" title={tip}>
      <span className="truncate text-[10px] font-semibold uppercase tracking-[.04em] text-[#64748B]">{label}</span>
      <span className={`truncate text-[13.5px] font-semibold tabular-nums ${bad ? 'text-[#B23A3A]' : 'text-[#0F172A]'}`}>{value}</span>
    </div>
  );
}

function TrafficStrip({ t }: { t: AiTraffic }) {
  return (
    <div className="grid gap-1.5" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(84px, 1fr))' }} data-ai-traffic>
      <Metric label="Requests" value={compact(t.requests)} tip={`${t.requests.toLocaleString()} calls through the gateway`} />
      <Metric label="Tokens in" value={compact(t.tokens_in)} tip="Prompt tokens" />
      <Metric label="Tokens out" value={compact(t.tokens_out)} tip="Reply tokens" />
      <Metric label="Cost" value={usd(t.cost_usd)} tip={t.unpriced_requests ? `${t.unpriced_requests} calls used a model without a known price and are not in this sum` : 'From the model price table'} />
      <Metric label="Error rate" value={pct(t.error_rate)} bad={t.error_rate >= 0.05} tip={`${t.errors} errors, ${t.blocked} blocked by guardrails`} />
      <Metric label="p95 latency" value={ms(t.p95_ms)} />
    </div>
  );
}

export function AiActivitySections({ r }: { r: AiItem }) {
  const { hasPermission } = usePermissions();
  const canView = hasPermission('assets:ai_governance:view');
  const canEvaluate = hasPermission('admin:settings:edit');
  const [win, setWin] = useState<'24h' | '7d'>('24h');
  const q = useQuery({ queryKey: aiActivityKey(r.id), queryFn: () => aiActivity(r.id), enabled: canView, staleTime: 60_000 });
  if (!canView) return null;
  if (q.isLoading) {
    return <Sec title="Connections & evaluations" k="connections"><Loader2 className="h-3.5 w-3.5 animate-spin text-[#94A3B8]" aria-label="Loading connections, evaluations and gateway use" /></Sec>;
  }
  if (q.isError || !q.data) {
    return (
      <Sec title="Connections & evaluations" k="connections">
        <p role="alert" className="m-0 text-[12px] text-[#B23A3A]">Connections, evaluations and gateway use could not be loaded.{' '}
          <button type="button" onClick={() => q.refetch()} className={`cursor-pointer border-0 bg-transparent p-0 font-semibold ${LINK}`}>Try again</button></p>
      </Sec>
    );
  }
  if (q.data.governance === false) return null;
  const a = q.data;
  const byConn = new Map(a.connections.map((c) => [c.id, c]));
  const t = a.traffic?.[win];
  // a cloud app or SDK with nothing linked: the empty connection/gateway panels would only read as missing data
  if (!a.connections.length && !a.evaluations.length && !a.routes.length && !r.model_connection && !r.models?.length) {
    return (
      <Sec title="AI gateway & guardrails" k="gateway"
        tip="The CAIVA AI gateway only sees calls that are sent through it. Administration → AI guardrails protects CAIVA's own AI features.">
        <p className="m-0 text-[12px] leading-relaxed text-[#475569]" data-ai-direct>
          Its traffic goes straight to {r.provider && r.provider !== 'various' ? r.provider : 'the vendor'}, not through the CAIVA AI gateway, so gateway
          guardrails (masking, blocked topics) and usage logs do not see it. Administration → AI guardrails covers CAIVA&apos;s own AI features only.
          {' '}{approvalApplies(r) ? 'To control this tool, approve or reject it above.' : 'A library is not approved or rejected itself: the program that uses it is what you govern and test.'}
        </p>
      </Sec>
    );
  }
  return (
    <>
      <Sec title={`Connections & evaluations (${a.connections.length})`} k="connections"
        tip="Model connections made from this item (Administration → AI model connections) and the latest completed LLM evaluation of each model.">
        {!a.connections.length ? (
          <Empty>{r.model_connection ? 'No model connection yet: create one above to evaluate its models or serve them through the AI gateway.'
            : 'No model connection is linked to this item.'}</Empty>
        ) : (
          <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
            {a.connections.map((c) => (
              <li key={c.id} className="rounded-[9px] border border-[#E2E5EC] px-2.5 py-1.5" data-ai-connection={c.id}>
                <div className="flex flex-wrap items-center justify-between gap-2 text-[12px]">
                  <span className="flex min-w-0 items-center gap-1.5">
                    <PlugZap className="h-3.5 w-3.5 shrink-0 text-[#64748B]" aria-hidden />
                    <Link href="/admin/ai-models" className={`font-semibold ${LINK}`} title="Open Administration → AI model connections">{c.name}</Link>
                    <span className="text-[#64748B]">{c.provider_label}</span>
                  </span>
                  {canEvaluate && (
                    <Link href={`/ai/evaluations/new?target=${c.id}`} className={BTN} data-ai-evaluate={c.id}
                      title="Start an LLM evaluation with this connection as the model under test">
                      <FlaskConical className="h-3.5 w-3.5" aria-hidden />Evaluate this model
                    </Link>
                  )}
                </div>
                {c.models.length > 0 && <p className="m-0 mt-0.5 font-mono text-[11px] text-[#475569]" style={{ overflowWrap: 'anywhere' }}>{c.models.join(', ')}</p>}
              </li>
            ))}
          </ul>
        )}
        {a.evaluations.length > 0 && (
          <ul className="m-0 mt-2 flex list-none flex-col p-0" data-ai-evaluations>
            {a.evaluations.map((e) => {
              const fail = e.gate === 'fail';
              return (
                <li key={e.experiment_id} className="border-b border-[#F4F6F8] py-1.5 text-[12px] last:border-b-0" data-ai-eval={e.gate ?? 'none'}>
                  <div className="flex flex-wrap items-baseline justify-between gap-2">
                    <span className="min-w-0 font-mono" style={{ overflowWrap: 'anywhere' }}>{e.model}
                      {e.connection && !byConn.has(e.connection_id ?? -1) && <span className={`ml-1.5 font-sans text-[11px] ${MUTED}`}>{e.connection}</span>}
                    </span>
                    <span className="flex shrink-0 items-baseline gap-2">
                      <span className={`${CHIP} ${fail ? 'bg-[#FBEAEA] text-[#B23A3A]' : e.gate === 'pass' ? 'bg-[#E7F5EE] text-[#1F7A54]' : 'bg-[#F1F4F6] text-[#64748B]'}`}>
                        {fail ? 'Gate failed' : e.gate === 'pass' ? 'Gate passed' : 'Incomplete'}
                      </span>
                      {e.pass_rate != null && <span className="tabular-nums text-[#64748B]" title="Share of prompts that passed every metric">{pct(e.pass_rate)}</span>}
                    </span>
                  </div>
                  <div className="mt-0.5 flex flex-wrap items-baseline justify-between gap-2 text-[11px] text-[#64748B]">
                    <span>
                      {fail ? <>Failed: <b className="font-semibold text-[#B23A3A]">{e.failed.join(', ') || 'its thresholds'}</b></> : `${e.metrics.length} metric${e.metrics.length === 1 ? '' : 's'} within threshold`}
                      {e.completed_at ? ` · ${fmtWhen(e.completed_at)}` : ''}
                    </span>
                    <Link href={`/ai/evaluations/${e.experiment_id}`} className={LINK}>Open the experiment</Link>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
        {!a.evaluations.length && a.connections.length > 0 && <p className={`m-0 mt-1.5 text-[11.5px] ${MUTED}`}>No completed evaluation of these models yet.</p>}
      </Sec>

      <Sec title={`Gateway usage (${a.routes.length} route${a.routes.length === 1 ? '' : 's'})`} k="gateway"
        tip="Calls your apps make through the CAIVA AI gateway to this item's models, from the request log (metadata only).">
        {!a.routes.length || !t ? (
          <Empty>No AI gateway route serves this item&apos;s models{a.connections.length ? '' : ' (a route needs a model connection)'}.</Empty>
        ) : (
          <div className="flex flex-col gap-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div role="group" aria-label="Time window" className="inline-flex rounded-[7px] border border-[#D5DBE3] p-[2px]">
                {(['24h', '7d'] as const).map((w) => (
                  <button key={w} type="button" aria-pressed={win === w} onClick={() => setWin(w)}
                    className={`cursor-pointer rounded-[5px] border-0 px-2 py-[1px] text-[11.5px] font-semibold ${win === w ? 'bg-[#005B96] text-white' : 'bg-transparent text-[#334155] hover:bg-[#F1F4F6]'}`}>
                    {w === '24h' ? 'Last 24 h' : 'Last 7 days'}
                  </button>
                ))}
              </div>
              <span className="flex items-center gap-3 text-[11.5px]">
                <Link href={`/ai/gateway?tab=requests&range=${win}`} className={LINK}>Request log</Link>
                <Link href="/ai/gateway?tab=health" className={LINK}>Route health</Link>
              </span>
            </div>
            <TrafficStrip t={t} />
            <ul className="m-0 flex list-none flex-col p-0">
              {a.routes.map((rt) => {
                const m = win === '24h' ? rt.last_24h : rt.last_7d;
                return (
                  <li key={rt.id} className="flex flex-wrap items-baseline justify-between gap-2 border-b border-[#F4F6F8] py-1 text-[12px] last:border-b-0" data-ai-route={rt.name}>
                    <span className="flex min-w-0 items-baseline gap-1.5">
                      <Network className="h-3.5 w-3.5 shrink-0 self-center text-[#64748B]" aria-hidden />
                      <span className="font-mono font-semibold text-[#0F172A]">{rt.name}</span>
                      <span className={`font-mono text-[11px] ${MUTED}`}>{rt.model}</span>
                      {!rt.enabled && <span className={`${CHIP} bg-[#F1F4F6] text-[#64748B]`}>Disabled</span>}
                    </span>
                    <span className="flex shrink-0 items-baseline gap-2 tabular-nums text-[#64748B]">
                      <span title="Requests in the window">{compact(m?.requests ?? 0)} req</span>
                      <span title="Error rate in the window">{pct(m?.error_rate ?? 0)} err</span>
                      <HealthChip s={rt.health?.status} />
                    </span>
                  </li>
                );
              })}
            </ul>
          </div>
        )}
      </Sec>
    </>
  );
}
