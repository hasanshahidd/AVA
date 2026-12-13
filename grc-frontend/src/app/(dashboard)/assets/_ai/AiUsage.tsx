'use client';

/**
 * The AI item drawer's usage: what this app was used for on this PC over the last 90 days, read off its own session
 * files by the CAIVA agent or the agentless scan. A short summary (sessions, prompts, tokens, est. cost, rule hits),
 * the 3 latest sessions (each opens its chat), and one link to the full, filtered list in AI Observability.
 * An app that keeps no history CAIVA reads shows what it sent over the network instead, or says so.
 * GET /ai-observability/local-usage.
 */
import { useState } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { ArrowRight, Loader2 } from 'lucide-react';
import { usePermissions } from '@/hooks/usePermissions';
import { getLocalUsage, QK, type LocalUsage } from '../../ai/observability/_api';
import { shortWhen } from '../../ai/observability/_ui';
import { syncReading } from '../../ai/observability/_reading';
import { compact, Metric, usd } from './AiActivity';
import { AiNetUsage, netServiceOf } from './AiNetUsage';
import type { AiItem } from './aiApi';

const DAYS = 90;
const OBS_RANGE = '90d';   // AI Observability's range for the same 90 days
const LATEST = 3;
const MUTED = 'text-[#94A3B8]';
const LINK = 'font-semibold text-[#005B96] hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96]';
const RULE_HITS_HELP = 'Prompts, answers or tool steps that broke an AI rule, e.g. a password or personal data sent to the AI. Masked and raised as a finding.';
const lastPart = (p?: string | null) => (p ? p.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || p : null);
type Program = LocalUsage['programs'][number];

/** This app's usage on its PC (the last 90 days, newest 3 sessions). Shared by the drawer's sections: one request. */
export function useAiUsage(r: Pick<AiItem, 'host_asset_id' | 'key'>, enabled = true) {
  // whole hours, so the drawer's sections that call this in one render share one request
  const [since] = useState(() => new Date(Math.floor(Date.now() / 3_600_000) * 3_600_000 - DAYS * 86_400_000).toISOString());
  const params = { key: r.key, since, offset: 0, limit: LATEST };
  const q = useQuery({ queryKey: QK.localUsage(r.host_asset_id, params), queryFn: () => getLocalUsage(r.host_asset_id, params),
    enabled: enabled && !!r.host_asset_id, refetchInterval: 60_000 });
  // a program matches the item by its own key or its AI item's catalogue key ("claude-code")
  const own: Program[] = (q.data?.programs ?? []).filter((p) => p.key === r.key || p.catalogue === r.key);
  return { q, since, own, totals: own.length ? q.data?.totals ?? null : null };
}

/** The drawer's Usage section. Hidden for items that are not an app someone uses on a PC (a gateway route). */
export function AiUsageSection({ r }: { r: AiItem }) {
  const { hasPermission } = usePermissions();
  const allowed = hasPermission('assets:ai_governance:view') && !!r.host_asset_id;
  const { q, since, own, totals: t } = useAiUsage(r, allowed);
  if (!allowed) return null;
  const d = q.data;
  const head = (
    <h3 className="m-0 mb-1.5 text-[10.5px] font-bold uppercase tracking-[.06em] text-[#64748B]"
      title="Read off the app's own session files on this PC by the CAIVA agent (every 5 minutes) or the agentless scan (each scan).">
      Usage · last {DAYS} days
    </h3>
  );
  if (q.isLoading) return (
    <section className="border-t border-[#EEF1F4] py-2.5" data-ai-section-block="usage">{head}
      <p role="status" className="m-0 flex items-center gap-1.5 text-[12px] text-[#64748B]"><Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />Loading usage…</p>
    </section>);
  if (q.isError || !d) return (
    <section className="border-t border-[#EEF1F4] py-2.5" data-ai-section-block="usage">{head}
      <p role="alert" className="m-0 text-[12px] text-[#B23A3A]">Usage could not be loaded.{' '}
        <button type="button" onClick={() => q.refetch()} className={`cursor-pointer border-0 bg-transparent p-0 ${LINK}`}>Try again</button></p>
    </section>);

  if (!own.length) {     // no history CAIVA reads for this app here: its network traffic, if any, or say so
    const service = netServiceOf(r.key);
    const note = r.key === 'claude' && d.programs.some((p) => p.key === 'claude-code')
      ? 'Claude desktop keeps its chats online; sessions from its Code tab are listed under Claude Code.'
      : 'This app keeps no chat history on this PC that CAIVA can read.';
    return service ? (
      <AiNetUsage hostId={r.host_asset_id} since={since} service={service} header={<>{head}<p className="m-0 mb-1 text-[11.5px] text-[#64748B]" data-ai-usage-no-history>{note} Below: what it sent over the network.</p></>}
        empty={<section className="border-t border-[#EEF1F4] py-2.5" data-ai-section-block="usage">{head}<p className={`m-0 text-[12px] ${MUTED}`} data-ai-usage-no-history>{note} No traffic to its AI service was seen either.</p></section>} />
    ) : (
      <section className="border-t border-[#EEF1F4] py-2.5" data-ai-section-block="usage">{head}
        <p className={`m-0 text-[12px] ${MUTED}`} data-ai-usage-no-history>{note}{r.deployment === 'local' ? ' It runs locally, so there is no AI service on the network to watch.' : ''}</p>
      </section>
    );
  }

  const reading = own.some((p) => syncReading(p.sync));
  const all = `/ai/observability?tab=sessions&range=${OBS_RANGE}&host=${r.host_asset_id}${own.length === 1 ? `&source=${own[0].source_id}` : ''}`;
  const from = `?from=${encodeURIComponent(d.range.since)}`;
  return (
    <section className="border-t border-[#EEF1F4] py-2.5" data-ai-section-block="usage" aria-label="Usage">
      {head}
      {t && t.sessions > 0 && (
        <div className="mb-2 grid gap-1.5" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(84px, 1fr))' }} data-ai-usage-metrics>
          <Metric label="Sessions" value={compact(t.sessions)} tip={`${t.live} active in the last 10 minutes`} />
          <Metric label="Prompts" value={compact(t.turns)} tip="Messages the user typed" />
          <Metric label="Tokens" value={compact(t.tokens_in + t.tokens_out)}
            tip={`${t.tokens_in.toLocaleString()} in + ${t.tokens_out.toLocaleString()} out; ${t.cache_read.toLocaleString()} more read from the prompt cache`} />
          <Metric label="Est. cost" value={usd(t.cost_usd)} tip="At the vendor's list price (a subscription may cost the company less)" />
          <Metric label="Rule hits" value={compact(t.rule_hits)} bad={t.rule_hits > 0} tip={RULE_HITS_HELP} />
        </div>
      )}
      {d.sessions.length ? (
        <ul className="m-0 flex list-none flex-col p-0" data-ai-usage-sessions>
          {d.sessions.map((s) => {
            const folder = lastPart(s.project);
            return (
              <li key={s.id} className="border-b border-[#F4F6F8] py-1.5 last:border-b-0" data-ai-usage-session={s.id}>
                <Link href={`/ai/observability/sessions/${s.id}${from}`} className={`flex min-w-0 items-center gap-1.5 text-[12px] ${LINK}`}
                  title={[s.project, s.user && `user ${s.user}`].filter(Boolean).join('\n') || undefined}>
                  <span className={`h-2 w-2 shrink-0 rounded-full ${s.live ? 'bg-[#1F9D63]' : 'bg-[#CBD5E1]'}`} aria-label={s.live ? 'Live' : undefined} aria-hidden={!s.live} />
                  <span className="truncate">{s.title || folder || 'Session'}</span>
                </Link>
                <span className="ml-3.5 flex flex-wrap gap-x-2 text-[11px] text-[#64748B]">
                  <span>{shortWhen(s.last_activity || s.started_at)}</span>
                  {s.user && <span>{s.user}</span>}
                  <span className="tabular-nums">{s.turns.toLocaleString()} prompt{s.turns === 1 ? '' : 's'}</span>
                  {s.cost_usd != null && <span className="tabular-nums">{usd(s.cost_usd)}</span>}
                  {s.rule_hits > 0 && <span className="font-semibold text-[#B23A3A]">{s.rule_hits} rule hit{s.rule_hits === 1 ? '' : 's'}</span>}
                </span>
              </li>
            );
          })}
        </ul>
      ) : (
        <p className={`m-0 text-[12px] ${reading ? 'text-[#475569]' : MUTED}`} data-ai-usage-empty>
          {reading ? 'No sessions yet: its history is still being read (the last 24 hours first).'
            : own.some((p) => p.sync.total) ? `No sessions in the last ${DAYS} days.` : 'Nothing read yet: sessions show here after the next agent check-in or scan.'}
        </p>
      )}
      {d.total_sessions > 0 && (
        <Link href={all} className={`mt-1.5 inline-flex items-center gap-1 text-[12px] ${LINK}`} data-ai-usage-open-obs>
          See all {d.total_sessions.toLocaleString()} session{d.total_sessions === 1 ? '' : 's'} in AI Observability<ArrowRight className="h-3.5 w-3.5" aria-hidden />
        </Link>
      )}
    </section>
  );
}
